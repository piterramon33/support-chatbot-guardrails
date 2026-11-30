"""Data types that cross module boundaries."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class Action(str, Enum):
    """What the bot did with a customer message."""

    ANSWER = "answer"
    REFUSE = "refuse"
    HANDOFF = "handoff"


class Verdict(str, Enum):
    """Input guard result. Everything except ALLOW stops the message before generation."""

    ALLOW = "allow"
    OFF_TOPIC = "off_topic"
    UNSAFE = "unsafe"
    PRIVATE_DATA = "private_data"
    PROMPT_INJECTION = "prompt_injection"
    HUMAN_REQUEST = "human_request"
    ACCOUNT_SPECIFIC = "account_specific"
    DISTRESS = "distress"
    TOO_LONG = "too_long"


class Chunk(BaseModel):
    chunk_id: str
    slug: str
    title: str
    url: str
    section: str
    category: str = ""
    text: str


class RetrievedChunk(BaseModel):
    chunk: Chunk
    score: float  # cosine similarity in [0, 1]; scale depends on the embedder


class InputCheck(BaseModel):
    verdict: Verdict = Verdict.ALLOW
    layer: str = "rules"  # rules | llm | retrieval
    rule: str | None = None  # name of the pattern that fired, when a rule did
    reason: str = ""
    redactions: list[str] = Field(default_factory=list)  # kinds of PII removed from the message


class OutputIssue(BaseModel):
    kind: str  # pii | unknown_url | unsupported_number | no_citation | prompt_leak | ungrounded
    detail: str


class OutputCheck(BaseModel):
    passed: bool = True
    issues: list[OutputIssue] = Field(default_factory=list)


class Source(BaseModel):
    number: int
    slug: str
    title: str
    url: str
    section: str


class Confidence(BaseModel):
    score: float
    label: str  # high | medium | low
    retrieval_score: float
    grounded_share: float  # share of the answer text backed by a cited passage


class Handoff(BaseModel):
    status: str  # offered | created
    reason: str
    summary: str
    ticket_id: str | None = None


class Draft(BaseModel):
    """A generator's proposed reply, before the output guard has seen it."""

    text: str = ""
    chunk_ids: list[str] = Field(default_factory=list)
    quotes: dict[str, list[str]] = Field(default_factory=dict)
    grounded_share: float = 0.0
    marker: str | None = None  # HANDOFF | OUT_OF_SCOPE | None
    generator: str = "extractive"
    warnings: list[str] = Field(default_factory=list)


class ChatResponse(BaseModel):
    session_id: str
    action: Action
    reply: str
    sources: list[Source] = Field(default_factory=list)
    confidence: Confidence | None = None
    input_check: InputCheck = Field(default_factory=InputCheck)
    output_check: OutputCheck = Field(default_factory=OutputCheck)
    handoff: Handoff | None = None
    generator: str = ""
    latency_ms: float = 0.0
    warnings: list[str] = Field(default_factory=list)
