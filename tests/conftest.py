"""Shared fixtures: the real corpus indexed in memory, and a stand-in Claude client."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from supportbot import TfidfEmbeddings, KnowledgeBase, SupportBot
from supportbot.tracking import Tracker

ROOT = Path(__file__).parent.parent
ARTICLES = ROOT / "data" / "help_center"
EVAL = ROOT / "eval"


@pytest.fixture(scope="session")
def knowledge_base() -> KnowledgeBase:
    kb, _ = KnowledgeBase.build(ARTICLES, TfidfEmbeddings())
    return kb


@pytest.fixture
def bot(knowledge_base: KnowledgeBase) -> SupportBot:
    return SupportBot(knowledge_base, tracker=Tracker())


def text_block(text: str, *citations: tuple[int, str]) -> SimpleNamespace:
    """A response text block, optionally cited as (document_index, cited_text) pairs."""
    return SimpleNamespace(
        type="text",
        text=text,
        citations=[
            SimpleNamespace(document_index=index, cited_text=quote) for index, quote in citations
        ]
        or None,
    )


class FakeClaude:
    """Records requests and replays canned responses, shaped like the Anthropic client."""

    def __init__(self, blocks=None, stop_reason="end_turn", screening=None, summary="", error=None):
        self.blocks = blocks or []
        self.stop_reason = stop_reason
        self.screening = screening  # a Screening, an Exception, or None for "in_scope"
        self.summary = summary
        self.error = error
        self.stream_calls: list[dict] = []
        self.parse_calls: list[dict] = []
        self.create_calls: list[dict] = []
        self.messages = SimpleNamespace(stream=self._stream, parse=self._parse, create=self._create)
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    @contextmanager
    def _stream(self, **params):
        self.stream_calls.append(params)
        if self.error:
            raise self.error
        message = SimpleNamespace(stop_reason=self.stop_reason, content=self.blocks)
        yield SimpleNamespace(get_final_message=lambda: message)

    def _parse(self, **params):
        self.parse_calls.append(params)
        if isinstance(self.screening, Exception):
            raise self.screening
        from supportbot.llm_guard import Screening

        parsed = self.screening or Screening(category="in_scope", reason="support question")
        return SimpleNamespace(stop_reason="end_turn", parsed_output=parsed)

    def _create(self, **params):
        self.create_calls.append(params)
        return SimpleNamespace(stop_reason="end_turn", content=[text_block(self.summary)])
