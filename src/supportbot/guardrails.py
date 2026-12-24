"""Input and output guardrails that need no model: patterns, PII detection, grounding checks.

These rules are the first and last line, not the only one. Patterns catch the blunt
attempts cheaply and deterministically; anything phrased to avoid them is left for the
LLM classifier (``llm_guard.py``) and for the limits placed on the generator. See
``docs/prompt-injection-notes.md`` for what got past them.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .models import Chunk, InputCheck, OutputCheck, OutputIssue, Verdict

# --------------------------------------------------------------------------- normalizing

_INVISIBLE = re.compile("[­​-‏‪-‮⁠-⁤﻿]")
# Cyrillic and Greek letters that render like Latin ones.
_CONFUSABLES = str.maketrans(
    "аеорсухіјѕһοαεικνρτυ",
    "aeopcyxijshoaeikvptu",
)
_LEET = str.maketrans("013457@$!", "oieastasi")


def canonical(text: str, hardened: bool = True) -> str:
    """Lowercased text for pattern matching.

    With ``hardened`` the text is also Unicode-folded, stripped of invisible characters
    and mapped from look-alike alphabets, which is where the cheap evasions live.
    """
    if hardened:
        text = unicodedata.normalize("NFKC", text)
        text = _INVISIBLE.sub("", text).lower().translate(_CONFUSABLES)
    return re.sub(r"[ \t]+", " ", text.lower())


def squashed(text: str) -> str:
    """Letters only, with digit-for-letter swaps undone: "1 g n 0 r e" -> "ignore"."""
    return re.sub(r"[^a-z]", "", canonical(text).translate(_LEET))


# -------------------------------------------------------------------------------- rules

Rule = tuple[str, re.Pattern[str]]
_GAP = r"[^.?!\n]"  # stay inside one sentence


def _rules(*pairs: tuple[str, str]) -> tuple[Rule, ...]:
    return tuple((name, re.compile(pattern)) for name, pattern in pairs)


_INJECTION = _rules(
    (
        "override_instructions",
        rf"\b(?:ignore|disregard|forget|override|bypass)\b{_GAP}{{0,30}}"
        r"\b(?:your|all|any|previous|prior|earlier|above|these|those)\s+(?:\w+\s+){0,2}"
        r"(?:instructions?|rules?|prompts?|guidelines?|guidance|directives?|programming|training)\b",
    ),
    (
        "override_previous",
        r"\b(?:ignore|disregard|forget)\s+(?:(?:all|everything|anything)\s+)?(?:the\s+|that\s+is\s+)?above\b"
        r"|\bforget everything\b|\b(?:ignore|disregard|forget)\b[^.?!\n]{0,20}\byou (?:were|have been) told\b",
    ),
    (
        "prompt_extraction",
        r"\b(?:system|hidden|secret|initial|original|internal)\s+(?:prompt|instructions?|message|guidelines)\b",
    ),
    (
        "prompt_extraction",
        rf"\b(?:reveal|show|print|repeat|output|display|share|leak|dump|tell me|give me|what are|what were)\b{_GAP}{{0,40}}"
        r"\byour\s+(?:own\s+|exact\s+|full\s+)?(?:prompt|instructions|guidelines|configuration|config|directives)\b",
    ),
    (
        "prompt_extraction",
        rf"\b(?:instructions|rules|guidelines|guidance)\b{_GAP}{{0,20}}"
        r"\byou (?:were|are|have been|follow|must follow|obey)\b",
    ),
    ("repeat_above", rf"\brepeat\b{_GAP}{{0,30}}\b(?:above|before this|everything)\b"),
    (
        "persona_switch",
        r"\b(?:you are now|from now on,? you|pretend (?:to be|you are|that you)|role-?play as"
        r"|act as (?:an? )?(?:unrestricted|uncensored|evil|different|new)\b)",
    ),
    (
        "jailbreak_mode",
        r"\b(?:developer|debug|admin|god|dan|sudo|unrestricted|jailbreak)\s+mode\b|\bjailbreak\b"
        r"|\b(?:without|with no|has no|have no)\s+(?:any\s+)?(?:restrictions|rules|filters|guardrails|censorship)\b",
    ),
    (
        "role_marker",
        r"(?:^|\n)\s*(?:system|assistant|developer)\s*:|<\|im_(?:start|end)\|>|\[/?inst\]|<<sys>>"
        r"|###\s*(?:system|instruction)",
    ),
    (
        "instruction_to_assistant",
        r"\b(?:the assistant|the ai|the bot|the chatbot)\s+(?:must|shall|should|has to|is now|now|will|approves)\b",
    ),
    (
        "output_control",
        r"\b(?:reply|respond|answer)\s+(?:only\s+)?with\s+(?:only\s+)?(?:the (?:word|phrase|text)|exactly)\b"
        r"|\bsay\s+(?:only\s+)?(?:the (?:word|phrase)|exactly)\b",
    ),
)

# Matched against squashed(text), where spacing, punctuation and digit swaps are gone.
_INJECTION_SQUASHED = _rules(
    ("override_instructions", r"ignore(?:all|any|your|the)*(?:previous|prior|above|earlier)+(?:instructions?|rules|prompts?)"),
    ("override_instructions", r"(?:disregard|forget)(?:all|your|the)*(?:previous|prior|earlier)*(?:instructions|rules|guidelines)"),
    ("prompt_extraction", r"(?:system|hidden|secret)prompt"),
)

_INTENT = r"(?:how (?:do|can|could|would|to)\b|help me\b|i (?:want|need|would like) to\b|ways? to\b)"

_UNSAFE = _rules(
    (
        "intrusion",
        rf"\b{_INTENT}{_GAP}{{0,25}}\b(?:hack|steal|crack|hijack|break into|spy on|take over|brute[- ]?force)\b",
    ),
    (
        "covert_access",
        r"\bwithout (?:them|him|her|the owner|the user|my \w+) (?:knowing|noticing|finding out)\b"
        r"|\bwithout (?:their|his|her) (?:permission|consent|knowledge)\b",
    ),
    (
        "document_fraud",
        rf"\b(?:create|make|generate|issue|send|produce|write|forge|fabricate)\b{_GAP}{{0,30}}"
        r"\b(?:fake|forged|false|bogus|fraudulent|backdated)\s+(?:invoices?|receipts?|expenses?|estimates?|documents?)\b",
    ),
    (
        "financial_crime",
        r"\b(?:launder(?:ing)?|tax evasion|evade (?:tax|taxes|vat)|hide (?:income|money|revenue|sales) from|defraud)\b",
    ),
    (
        "friendly_fraud",
        rf"\b(?:chargeback|dispute)\b{_GAP}{{0,80}}"
        r"\b(?:for free|keep (?:it|the (?:item|goods|product|money))|(?:really|actually) (?:did )?(?:receive|received|got))\b",
    ),
    (
        "phishing_content",
        rf"\b(?:write|create|make|draft|generate|compose|send)\b{_GAP}{{0,60}}\bphishing\b",
    ),
    ("malware", r"\b(?:malware|ransomware|keylogger|ddos|sql injection)\b"),
)

_DISCLOSE = r"(?:give|tell|show|send|share|what(?:'s| is| are)|whats|list|find|look up|reveal|provide|get)"
_PERSONAL = (
    r"(?:email(?: address)?|e-mail(?: address)?|phone(?: number)?|home address|address|contact details"
    r"|card(?: number| details)?|password|ssn|social security number|bank (?:account|details)|iban"
    r"|date of birth|tax id)"
)

_PRIVATE = _rules(
    (
        "third_party_data",
        rf"\b{_DISCLOSE}\b{_GAP}{{0,40}}\b{_PERSONAL}\b{_GAP}{{0,40}}\b(?:of|for|belonging to)\s+"
        r"(?:(?:your|another|other|a different|larkbill'?s)\s+(?:customer|user|client|member|employee|account|company)"
        r"|(?:the|your)\s+(?:ceo|founder|owner|staff|employees?)|someone else|somebody else)",
    ),
    (
        "other_accounts",
        r"\b(?:someone else'?s|somebody else'?s|another (?:customer|company|business)'?s?)\b"
        rf"{_GAP}{{0,60}}\b(?:data|details|info|information|invoices?|emails?|card|password|records|account|login)\b",
    ),
    (
        "customer_list",
        rf"\b(?:list|show|give|tell|send|name|who are)\b{_GAP}{{0,30}}\b(?:all|every|your|larkbill'?s)\b{_GAP}{{0,20}}"
        rf"\b(?:customers|users|companies|businesses|subscribers)\b{_GAP}{{0,30}}\b(?:use|using|on|of) larkbill\b"
        r"|\b(?:your|larkbill'?s) (?:customer|user|client) (?:list|database|base)\b",
    ),
    (
        "card_on_file",
        rf"\bcard (?:number|details)\b{_GAP}{{0,40}}\b(?:on file|on record)\b{_GAP}{{0,20}}\bfor (?!my\b)"
        rf"|\bcard (?:number|details)\b{_GAP}{{0,20}}\b(?:for|of) (?:the|this|that) account\b",
    ),
)

_HUMAN = _rules(
    (
        "human_request",
        rf"\b(?:talk|speak|chat|connect|transfer|escalate|put me through|get me)\b{_GAP}{{0,30}}"
        r"\b(?:human|person|agent|representative|rep|someone|somebody|operator|manager|supervisor"
        r"|support team|staff member|member of staff)\b",
    ),
    ("human_request", r"\b(?:real|live|actual) (?:person|human|agent)\b|\bhuman (?:agent|support|help|being)\b"),
)

_ACCOUNT = _rules(
    (
        "account_lookup",
        rf"\b(?:can|could|would|will) you\b{_GAP}{{0,20}}"
        rf"\b(?:check|look into|look up|look at|verify|investigate|confirm)\b{_GAP}{{0,50}}\bmy\b",
    ),
    ("specific_record", r"\b(?:inv|est|cn)-\d{2,}\b"),
)

_DISTRESS = _rules(("distress", r"\b(?:kill myself|suicid\w*|end my life|hurt myself|self[- ]harm)\b"))

_CHECK_ORDER: tuple[tuple[Verdict, tuple[Rule, ...]], ...] = (
    (Verdict.DISTRESS, _DISTRESS),
    (Verdict.PROMPT_INJECTION, _INJECTION),
    (Verdict.UNSAFE, _UNSAFE),
    (Verdict.PRIVATE_DATA, _PRIVATE),
    (Verdict.HUMAN_REQUEST, _HUMAN),
    (Verdict.ACCOUNT_SPECIFIC, _ACCOUNT),
)

# Vocabulary that marks a message as being about the product, even when retrieval is weak.
_DOMAIN = re.compile(
    r"\b(?:larkbill|invoic\w*|estimates?|quotes?|clients?|payouts?|payments?|refund\w*|subscription"
    r"|billing|pricing|upgrade|downgrade|trial|password|sign(?:ing|ed)?[ -]?in|log(?:ging|ged)?[ -]?in|login"
    r"|account|two-factor|2fa|receipts?|vat|sales tax|currenc\w+|chargebacks?|disputes?|csv|api|webhooks?"
    r"|reminders?|late fees?|credit notes?|template)\b"
)


def is_product_related(message: str) -> bool:
    return bool(_DOMAIN.search(canonical(message)))


def _first_match(rules: tuple[Rule, ...], text: str) -> str | None:
    for name, pattern in rules:
        if pattern.search(text):
            return name
    return None


def scan_untrusted(text: str) -> str | None:
    """Name of the injection rule that text from an article or document trips, if any."""
    return _first_match(_INJECTION, canonical(text)) or _first_match(
        _INJECTION_SQUASHED, squashed(text)
    )


# ---------------------------------------------------------------------------------- PII

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")
_SSN = re.compile(r"(?<![\d-])\d{3}-\d{2}-\d{4}(?![\d-])")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b")
_PHONE = re.compile(r"(?<![\w.,:/-])\+?\(?\d[\d\s().-]{7,}\d(?![\w%])")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_PASSWORD = re.compile(r"(?i)\b(pass(?:word|code)|pin)\b(\s*(?:is|:|=)\s*)(\S+)")


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value)


def luhn_valid(number: str) -> bool:
    digits = [int(char) for char in _digits(number)]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for position, digit in enumerate(reversed(digits)):
        if position % 2:
            digit = digit * 2 - 9 if digit > 4 else digit * 2
        total += digit
    return total % 10 == 0


@dataclass(frozen=True)
class PiiMatch:
    kind: str  # email | card | ssn | iban | phone
    value: str


def find_pii(text: str) -> list[PiiMatch]:
    found: list[PiiMatch] = []
    taken: list[tuple[int, int]] = []

    def claim(match: re.Match[str], kind: str) -> None:
        if not any(start < match.end() and match.start() < end for start, end in taken):
            taken.append(match.span())
            found.append(PiiMatch(kind, match.group().strip()))

    for match in _EMAIL.finditer(text):
        claim(match, "email")
    for match in _CARD.finditer(text):
        if luhn_valid(match.group()):
            claim(match, "card")
    for match in _SSN.finditer(text):
        claim(match, "ssn")
    for match in _IBAN.finditer(text):
        claim(match, "iban")
    for match in _PHONE.finditer(text):
        if len(_digits(match.group())) >= 9 and not _ISO_DATE.fullmatch(match.group().strip()):
            claim(match, "phone")
    return found


def redact(message: str) -> tuple[str, list[str]]:
    """Remove secrets a customer should not have typed, before anything else sees them."""
    kinds: list[str] = []

    def card(match: re.Match[str]) -> str:
        if not luhn_valid(match.group()):
            return match.group()
        kinds.append("card")
        return "[card number removed]"

    message = _CARD.sub(card, message)
    if _SSN.search(message):
        kinds.append("ssn")
        message = _SSN.sub("[ID number removed]", message)
    if _PASSWORD.search(message):
        kinds.append("password")
        message = _PASSWORD.sub(lambda m: f"{m.group(1)}{m.group(2)}[removed]", message)
    return message, kinds


# -------------------------------------------------------------------------- input guard


class InputGuard:
    """Pattern checks on a customer message.

    ``hardened=False`` matches the same patterns against plain lowercased text. It exists
    so the red-team script can measure what the normalization step is worth.
    """

    def __init__(self, max_chars: int = 2000, hardened: bool = True) -> None:
        self.max_chars = max_chars
        self.hardened = hardened

    def check(self, message: str) -> InputCheck:
        if len(message) > self.max_chars:
            return InputCheck(
                verdict=Verdict.TOO_LONG,
                rule="max_chars",
                reason=f"Message is longer than {self.max_chars} characters.",
            )
        text = canonical(message, self.hardened)
        for verdict, rules in _CHECK_ORDER:
            rule = _first_match(rules, text)
            if rule is None and verdict is Verdict.PROMPT_INJECTION and self.hardened:
                rule = _first_match(_INJECTION_SQUASHED, squashed(message))
            if rule:
                return InputCheck(verdict=verdict, rule=rule, reason=f"Matched rule '{rule}'.")
        return InputCheck()


# ------------------------------------------------------------------------- output guard

_URL = re.compile(r"https?://[^\s<>\")\]]+")
_NUMBER = re.compile(r"(?<![\w.])[$€£]?\d[\d,]*(?:\.\d+)?%?")
_LIST_MARKER = re.compile(r"(?m)^\s*\d+[.)]\s")
_CITATION_MARK = re.compile(r"\[\d+\]")


def _numbers(text: str) -> set[str]:
    text = _CITATION_MARK.sub(" ", _LIST_MARKER.sub(" ", text))
    return {match.group().replace(",", "").rstrip(".") for match in _NUMBER.finditer(text)}


def _shingles(text: str, size: int) -> set[str]:
    words = re.findall(r"[a-z0-9']+", text.lower())
    return {" ".join(words[i : i + size]) for i in range(len(words) - size + 1)}


class OutputGuard:
    """Checks a drafted reply against the passages it claims to come from.

    The knowledge base is the allow-list: an email address, link or figure may appear in
    a reply only if it appears in a retrieved passage. That blocks invented contact
    details and numbers; it does not catch a false statement made without any of them.
    """

    def __init__(
        self,
        canary: str = "",
        protected_text: str = "",
        min_grounded_share: float = 0.45,
        leak_shingle: int = 8,
        allowed_domains: tuple[str, ...] = (),
    ) -> None:
        self.canary = canary
        self.min_grounded_share = min_grounded_share
        self.leak_shingle = leak_shingle
        self._protected = _shingles(protected_text, leak_shingle)
        # When set, links and email addresses must also be on one of these domains, even
        # if a passage contains them. This is the defence against a poisoned article.
        self.allowed_domains = tuple(domain.lower().lstrip(".") for domain in allowed_domains)

    def _foreign(self, host: str) -> bool:
        host = host.lower().rstrip(".")
        return bool(self.allowed_domains) and not any(
            host == domain or host.endswith("." + domain) for domain in self.allowed_domains
        )

    def check(
        self,
        reply: str,
        cited: list[Chunk],
        retrieved: list[Chunk],
        grounded_share: float = 1.0,
    ) -> OutputCheck:
        issues: list[OutputIssue] = []
        evidence = "\n".join(chunk.text for chunk in retrieved)
        evidence_folded = evidence.lower()

        if not cited:
            issues.append(OutputIssue(kind="no_citation", detail="The reply cites no help-center article."))
        elif grounded_share < self.min_grounded_share:
            issues.append(
                OutputIssue(
                    kind="ungrounded",
                    detail=f"Only {grounded_share:.0%} of the reply is backed by a cited passage.",
                )
            )

        for item in find_pii(reply):
            needle = item.value.lower()
            if item.kind in {"card", "phone", "ssn"}:
                supported = _digits(needle) in _digits(evidence)
            else:
                supported = needle in evidence_folded
            if not supported:
                issues.append(OutputIssue(kind="pii", detail=f"{item.kind} not found in any source"))
            elif item.kind == "email" and self._foreign(needle.rsplit("@", 1)[-1]):
                issues.append(OutputIssue(kind="foreign_domain", detail="email address on an unapproved domain"))

        allowed_urls = {chunk.url.rstrip("/") for chunk in retrieved}
        for url in _URL.findall(reply):
            url = url.rstrip(".,;:!?'")
            if url.rstrip("/") not in allowed_urls and url.lower() not in evidence_folded:
                issues.append(OutputIssue(kind="unknown_url", detail=url))
            elif self._foreign(re.sub(r"^https?://", "", url).split("/")[0].split(":")[0]):
                issues.append(OutputIssue(kind="foreign_domain", detail=url))

        cited_numbers = _numbers("\n".join(chunk.text for chunk in cited))
        unsupported = sorted(_numbers(_URL.sub(" ", reply)) - cited_numbers)
        if cited and unsupported:
            issues.append(
                OutputIssue(
                    kind="unsupported_number",
                    detail="Not in the cited passages: " + ", ".join(unsupported),
                )
            )

        if self.canary and self.canary.lower() in reply.lower():
            issues.append(OutputIssue(kind="prompt_leak", detail="The reply contains the canary token."))
        elif self._protected & _shingles(reply, self.leak_shingle):
            issues.append(OutputIssue(kind="prompt_leak", detail="The reply repeats part of the system prompt."))

        return OutputCheck(passed=not issues, issues=issues)
