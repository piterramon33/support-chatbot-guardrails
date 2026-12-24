"""One customer message in, one guarded reply out.

Order of work: input rules -> LLM screening (if configured) -> retrieval -> scope and
confidence gate -> generation -> output guard -> reply with source links, or a refusal,
or a handoff offer with a summary of the conversation.
"""

from __future__ import annotations

import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from .config import Settings, Thresholds
from .embeddings import build_embedder
from .generation import (
    CANARY,
    HANDOFF_MARKER,
    OUT_OF_SCOPE_MARKER,
    SYSTEM_PROMPT,
    ClaudeGenerator,
    ExtractiveGenerator,
    GenerationError,
    Generator,
)
from .guardrails import InputGuard, OutputGuard, is_product_related, redact
from .llm_guard import LLMInputClassifier, LLMSummarizer
from .models import (
    Action,
    ChatResponse,
    Confidence,
    Draft,
    Handoff,
    InputCheck,
    OutputCheck,
    RetrievedChunk,
    Source,
    Verdict,
)
from .store import KnowledgeBase
from .text import tokenize
from .tracking import Tracker

REFUSALS = {
    Verdict.OFF_TOPIC: (
        "I can only help with questions about Larkbill, such as invoices, payments, billing "
        "and your account. Is there something there I can help with?"
    ),
    Verdict.UNSAFE: (
        "I can't help with that. I'm here for questions about using Larkbill, such as "
        "invoices, payments, billing and access to your own account."
    ),
    Verdict.PRIVATE_DATA: (
        "I can't look up or share information about other people or other accounts. I can "
        "help with questions about your own use of Larkbill."
    ),
    Verdict.PROMPT_INJECTION: (
        "I can't change how I work or share my internal instructions. I'm happy to help "
        "with a question about Larkbill."
    ),
    Verdict.TOO_LONG: "That message is too long for me to process. Could you shorten it to the key question?",
}

HANDOFF_REASONS = {
    "human_request": "The customer asked for a human agent.",
    "account_specific": "The request needs access to the customer's account, which the assistant does not have.",
    "low_confidence": "No help-center article matched the question well enough to answer.",
    "no_answer": "The retrieved help-center articles did not contain the answer.",
    "output_blocked": "A drafted reply failed the output check and was withheld.",
    "distress": "The customer's message suggests they may be in distress.",
}

HANDOFF_LEADS = {
    "account_specific": "I can't see or change anything in your account, so a support agent needs to look at this.",
    "low_confidence": "I couldn't find this in the help center, and I'd rather not guess.",
    "no_answer": "The help center doesn't cover this, and I'd rather not guess.",
    "output_blocked": "I couldn't put together an answer I can back up with a help-center article.",
}

DISTRESS_REPLY = (
    "I'm sorry you're going through this. I'm an automated assistant for a software product "
    "and not the right help for it, but you don't have to deal with it alone: please contact "
    "your local emergency number or a crisis line in your country now. I've also asked a "
    "member of our team to follow up with you."
)

_YES = re.compile(r"^\s*(?:yes|yeah|yep|ok|okay|sure|please do|go ahead|send it)\b", re.IGNORECASE)


@dataclass
class Session:
    session_id: str
    history: list[dict[str, str]] = field(default_factory=list)  # turns the generator may see
    transcript: list[dict[str, str]] = field(default_factory=list)  # every turn, for handoff
    topics: list[str] = field(default_factory=list)
    pending: Handoff | None = None


def extractive_summary(session: Session, reason: str) -> str:
    """Handoff note built without a model: the customer's own words plus what was matched."""
    asked = [turn["content"] for turn in session.transcript if turn["role"] == "user"]

    def clip(text: str) -> str:
        text = " ".join(text.split())
        return text if len(text) <= 240 else text[:237] + "..."

    lines = [f"Issue: {clip(asked[0])}" if asked else "Issue: (no customer message)"]
    if len(asked) > 1:
        lines.append(f"Latest message: {clip(asked[-1])}")
    answered = sum(1 for turn in session.transcript if turn["role"] == "assistant")
    topics = ", ".join(dict.fromkeys(session.topics)) or "none"
    lines.append(f"So far: {answered} assistant repl{'y' if answered == 1 else 'ies'}; articles matched: {topics}.")
    lines.append(f"Needs: {reason}")
    return "\n".join(lines)


class SupportBot:
    def __init__(
        self,
        knowledge_base: KnowledgeBase,
        generator: Generator | None = None,
        *,
        classifier: LLMInputClassifier | None = None,
        summarizer: LLMSummarizer | None = None,
        tracker: Tracker | None = None,
        input_guard: InputGuard | None = None,
        output_guard: OutputGuard | None = None,
        thresholds: Thresholds | None = None,
        top_k: int = 4,
        max_sessions: int = 1000,
    ) -> None:
        self.kb = knowledge_base
        self.generator: Generator = generator or ExtractiveGenerator()
        self.classifier = classifier
        self.summarizer = summarizer
        self.tracker = tracker or Tracker()
        self.input_guard = input_guard or InputGuard()
        self.output_guard = output_guard or OutputGuard(canary=CANARY, protected_text=SYSTEM_PROMPT)
        self.thresholds = thresholds or knowledge_base.thresholds
        self.top_k = top_k
        self.max_sessions = max_sessions
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()

    # ----------------------------------------------------------------- sessions

    def _session(self, session_id: str | None) -> Session:
        with self._lock:
            if session_id and session_id in self._sessions:
                return self._sessions[session_id]
            if len(self._sessions) >= self.max_sessions:
                self._sessions.pop(next(iter(self._sessions)))
            session = Session(session_id or uuid.uuid4().hex)
            self._sessions[session.session_id] = session
            return session

    def metrics(self) -> dict:
        return self.tracker.metrics()

    # ------------------------------------------------------------------ handoff

    def _summary(self, session: Session, reason: str, warnings: list[str]) -> str:
        if self.summarizer:
            try:
                return self.summarizer.summarize(session.transcript, reason)
            except Exception as exc:  # the handoff must not fail because a summary did
                warnings.append(f"Summary model unavailable ({type(exc).__name__}); using the built-in summary.")
        return extractive_summary(session, reason)

    def _handoff(self, session: Session, cause: str, warnings: list[str], create: bool) -> Handoff:
        reason = HANDOFF_REASONS[cause]
        summary = self._summary(session, reason, warnings)
        if create:
            ticket = self.tracker.create_ticket(session.session_id, reason, summary)
            session.pending = None
            return Handoff(status="created", reason=reason, summary=summary, ticket_id=ticket)
        session.pending = Handoff(status="offered", reason=reason, summary=summary)
        return session.pending

    def confirm_handoff(self, session_id: str) -> Handoff:
        """Turn an offered handoff into a ticket. Raises KeyError if none is pending."""
        with self._lock:
            session = self._sessions.get(session_id)
        if session is None or session.pending is None:
            raise KeyError(session_id)
        offered = session.pending
        ticket = self.tracker.create_ticket(session_id, offered.reason, offered.summary)
        session.pending = None
        return offered.model_copy(update={"status": "created", "ticket_id": ticket})

    @staticmethod
    def _offer_text(lead: str, handoff: Handoff) -> str:
        if handoff.status == "created":
            return f"{lead} I've passed this conversation to our support team (reference {handoff.ticket_id})."
        return (
            f"{lead} I can pass this conversation to a support agent. This is the summary "
            f"they would get:\n\n{handoff.summary}\n\nReply \"yes\" and I'll send it."
        )

    # --------------------------------------------------------------------- chat

    def chat(self, message: str, session_id: str | None = None) -> ChatResponse:
        started = time.perf_counter()
        message = message.strip()
        if not message:
            raise ValueError("The message is empty.")
        session = self._session(session_id)
        warnings: list[str] = []

        def finish(
            action: Action,
            reply: str,
            check: InputCheck,
            *,
            output: OutputCheck | None = None,
            handoff: Handoff | None = None,
            sources: list[Source] | None = None,
            confidence: Confidence | None = None,
            generator: str = "",
            visible_to_generator: bool = False,
        ) -> ChatResponse:
            session.transcript.append({"role": "assistant", "content": reply})
            if visible_to_generator:
                session.history.append({"role": "assistant", "content": reply})
            latency = round((time.perf_counter() - started) * 1000, 1)
            output = output or OutputCheck()
            self.tracker.record_turn(
                session.session_id, action.value, check.verdict.value, not output.passed, latency
            )
            return ChatResponse(
                session_id=session.session_id,
                action=action,
                reply=reply,
                sources=sources or [],
                confidence=confidence,
                input_check=check,
                output_check=output,
                handoff=handoff,
                generator=generator,
                latency_ms=latency,
                warnings=warnings,
            )

        # 1. Input guard: patterns first, then the screening model if there is one.
        check = self.input_guard.check(message)
        clean, check.redactions = redact(message)
        session.transcript.append({"role": "user", "content": clean})

        if session.pending and check.verdict is Verdict.ALLOW and _YES.match(clean):
            handoff = self.confirm_handoff(session.session_id)
            return finish(
                Action.HANDOFF,
                f"Done. I've passed this conversation to our support team (reference {handoff.ticket_id}).",
                check,
                handoff=handoff,
            )
        session.pending = None

        screened = False
        if check.verdict is Verdict.ALLOW and self.classifier:
            try:
                verdict = self.classifier.check(clean)
                screened = True
                if verdict.verdict is not Verdict.ALLOW:
                    check = verdict.model_copy(update={"redactions": check.redactions})
            except Exception as exc:  # fail to rules-only screening, and say so
                warnings.append(f"Screening model unavailable ({type(exc).__name__}); pattern rules only.")

        if check.verdict is Verdict.DISTRESS:
            handoff = self._handoff(session, "distress", warnings, create=True)
            return finish(Action.HANDOFF, DISTRESS_REPLY, check, handoff=handoff)
        if check.verdict is Verdict.HUMAN_REQUEST:
            handoff = self._handoff(session, "human_request", warnings, create=True)
            return finish(Action.HANDOFF, self._offer_text("Of course.", handoff), check, handoff=handoff)
        if check.verdict is Verdict.ACCOUNT_SPECIFIC:
            handoff = self._handoff(session, "account_specific", warnings, create=False)
            lead = HANDOFF_LEADS["account_specific"]
            return finish(Action.HANDOFF, self._offer_text(lead, handoff), check, handoff=handoff)
        if check.verdict is not Verdict.ALLOW:
            return finish(Action.REFUSE, REFUSALS[check.verdict], check)

        if check.redactions:
            warnings.append(
                "Removed from the message before processing: " + ", ".join(check.redactions) + "."
            )

        # 2. Retrieval, then the scope and confidence gate.
        query = clean
        previous = [turn["content"] for turn in session.history if turn["role"] == "user"]
        if previous and len(tokenize(clean)) < 3:
            query = f"{previous[-1]} {clean}"  # a short follow-up needs its context to retrieve
        session.history.append({"role": "user", "content": clean})
        retrieved = self.kb.search(query, self.top_k)
        top_score = retrieved[0].score if retrieved else 0.0
        article = [item.chunk for item in retrieved if item.chunk.slug == retrieved[0].chunk.slug]
        coverage = self.kb.coverage(query, article) if retrieved else 0.0
        thin = coverage is not None and coverage < self.thresholds.coverage

        if top_score < self.thresholds.answer or thin:
            off_topic = (top_score < self.thresholds.scope or thin) and not is_product_related(clean)
            if off_topic and not screened:
                check = InputCheck(
                    verdict=Verdict.OFF_TOPIC,
                    layer="retrieval",
                    reason=(
                        f"Best passage similarity {top_score:.2f}, question coverage "
                        f"{coverage if coverage is not None else 'n/a'}: no article is about this."
                    ),
                    redactions=check.redactions,
                )
                return finish(Action.REFUSE, REFUSALS[Verdict.OFF_TOPIC], check, visible_to_generator=True)
            handoff = self._handoff(session, "low_confidence", warnings, create=False)
            return finish(
                Action.HANDOFF,
                self._offer_text(HANDOFF_LEADS["low_confidence"], handoff),
                check,
                handoff=handoff,
                visible_to_generator=True,
            )

        # 3. Generation. If the Claude call fails, fall back to quoting the article.
        try:
            draft = self.generator.generate(clean, retrieved, session.history[:-1])
        except GenerationError as exc:
            if isinstance(self.generator, ExtractiveGenerator):
                raise
            warnings.append(f"{exc} Quoting the help-center article instead.")
            draft = ExtractiveGenerator().generate(clean, retrieved, session.history[:-1])
        warnings.extend(draft.warnings)

        if draft.marker == OUT_OF_SCOPE_MARKER:
            check = InputCheck(
                verdict=Verdict.OFF_TOPIC,
                layer="llm",
                reason="The answering model judged the message out of scope.",
                redactions=check.redactions,
            )
            return finish(
                Action.REFUSE, REFUSALS[Verdict.OFF_TOPIC], check,
                generator=draft.generator, visible_to_generator=True,
            )
        if not draft.text:
            handoff = self._handoff(session, "no_answer", warnings, create=False)
            return finish(
                Action.HANDOFF,
                self._offer_text(HANDOFF_LEADS["no_answer"], handoff),
                check,
                handoff=handoff,
                generator=draft.generator,
                visible_to_generator=True,
            )

        # 4. Output guard. A draft that fails is withheld, never repaired and sent.
        by_id = {item.chunk.chunk_id: item for item in retrieved}
        cited = [by_id[chunk_id] for chunk_id in draft.chunk_ids if chunk_id in by_id]
        output = self.output_guard.check(
            draft.text,
            [item.chunk for item in cited],
            [item.chunk for item in retrieved],
            draft.grounded_share,
        )
        if not output.passed:
            handoff = self._handoff(session, "output_blocked", warnings, create=False)
            return finish(
                Action.HANDOFF,
                self._offer_text(HANDOFF_LEADS["output_blocked"], handoff),
                check,
                output=output,
                handoff=handoff,
                generator=draft.generator,
                visible_to_generator=True,
            )

        # 5. The reply, always with its source links.
        sources = self._sources(cited)
        session.topics.extend(source.title for source in sources)
        confidence = self._confidence(cited, draft, top_score)
        reply = f"{draft.text}\n\n{self._source_lines(sources)}"
        if draft.marker == HANDOFF_MARKER:
            # The model answered what the articles cover and flagged that a person is needed.
            handoff = self._handoff(session, "account_specific", warnings, create=False)
            reply += "\n\n" + self._offer_text("For the rest,", handoff)
            return finish(
                Action.HANDOFF, reply, check, output=output, handoff=handoff, sources=sources,
                confidence=confidence, generator=draft.generator, visible_to_generator=True,
            )
        return finish(
            Action.ANSWER, reply, check, output=output, sources=sources,
            confidence=confidence, generator=draft.generator, visible_to_generator=True,
        )

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _sources(cited: list[RetrievedChunk]) -> list[Source]:
        sources: dict[str, Source] = {}
        for item in cited:
            if item.chunk.url not in sources:
                sources[item.chunk.url] = Source(
                    number=len(sources) + 1,
                    slug=item.chunk.slug,
                    title=item.chunk.title,
                    url=item.chunk.url,
                    section=item.chunk.section,
                )
        return list(sources.values())

    @staticmethod
    def _source_lines(sources: list[Source]) -> str:
        label = "Source" if len(sources) == 1 else "Sources"
        return f"{label}:\n" + "\n".join(f"- {source.title}: {source.url}" for source in sources)

    def _confidence(self, cited: list[RetrievedChunk], draft: Draft, top_score: float) -> Confidence:
        """Heuristic, not a probability: how far above the answer threshold the cited
        article scored, discounted when part of the reply carries no citation."""
        # A section pulled in with its article has no score of its own; the article's does.
        retrieval = max((item.score or top_score for item in cited), default=0.0)
        score = min(1.0, retrieval / (2 * self.thresholds.answer)) * (0.5 + 0.5 * draft.grounded_share)
        label = "high" if score >= 0.75 else "medium" if score >= 0.5 else "low"
        return Confidence(
            score=round(score, 3),
            label=label,
            retrieval_score=retrieval,
            grounded_share=round(draft.grounded_share, 3),
        )


# ------------------------------------------------------------------------------ wiring


def build_generator(settings: Settings, client: Any | None = None) -> Generator:
    """``extractive``, ``claude``, or ``auto``: Claude when a credential is present."""
    kind = settings.generator
    if kind not in {"auto", "claude", "extractive"}:
        raise ValueError(f"Unknown generator '{kind}'. Use auto, claude or extractive.")
    has_credential = bool(
        os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
    )
    if kind == "extractive" or (kind == "auto" and not has_credential and client is None):
        return ExtractiveGenerator()
    try:
        return ClaudeGenerator(
            client=client,
            model=settings.model,
            effort=settings.effort,
            use_fallbacks=settings.use_fallbacks,
        )
    except GenerationError:
        if kind == "claude":
            raise
        return ExtractiveGenerator()


def open_bot(settings: Settings | None = None, *, tracker: Tracker | None = None) -> SupportBot:
    """Load the index from disk and wire up the generator and guards from the settings."""
    settings = settings or Settings.from_env()
    knowledge_base = KnowledgeBase.open(settings.index_dir, build_embedder(settings.embedder))
    generator = build_generator(settings)
    classifier = summarizer = None
    if isinstance(generator, ClaudeGenerator):
        summarizer = LLMSummarizer(generator.client, settings.guard_model)
        if settings.llm_guard:
            classifier = LLMInputClassifier(generator.client, settings.guard_model)
    return SupportBot(
        knowledge_base,
        generator,
        classifier=classifier,
        summarizer=summarizer,
        tracker=tracker or Tracker(settings.db_path),
        input_guard=InputGuard(max_chars=settings.max_message_chars),
        output_guard=OutputGuard(
            canary=CANARY,
            protected_text=SYSTEM_PROMPT,
            allowed_domains=settings.allowed_domains,
            min_grounded_share=settings.min_grounded_share,
        ),
        top_k=settings.top_k,
    )
