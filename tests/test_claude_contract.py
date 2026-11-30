"""The Claude calls through the real SDK, with the network replaced by a mock transport.

This checks that the installed SDK accepts the requests and that its response objects are
parsed correctly. It says nothing about what the live API would answer.
"""

import json

import pytest

from supportbot import ClaudeGenerator
from supportbot.generation import GenerationError
from supportbot.llm_guard import LLMInputClassifier, LLMSummarizer
from supportbot.models import Chunk, RetrievedChunk, Verdict

anthropic = pytest.importorskip("anthropic")
httpx2 = pytest.importorskip("httpx2")

PASSAGE = RetrievedChunk(
    chunk=Chunk(
        chunk_id="2fa#2",
        slug="two-factor-authentication",
        title="Set up two-factor authentication",
        url="https://help.larkbill.example/articles/two-factor-authentication",
        section="Backup codes",
        text="When you turn on 2FA we give you 10 backup codes. Each backup code works once.",
    ),
    score=0.7,
)


def sdk_client(handler) -> "anthropic.Anthropic":
    transport = httpx2.MockTransport(handler)
    return anthropic.Anthropic(
        api_key="test-key-not-real",
        base_url="http://anthropic.invalid",
        max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=transport, trust_env=False),
    )


def message(content: list, stop_reason: str | None = "end_turn") -> dict:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }


def replies(payload: dict, seen: list):
    def handler(request):
        seen.append((request, json.loads(request.content)))
        return httpx2.Response(200, json=payload)

    return handler


def streamed_answer(seen: list):
    citation = {
        "type": "char_location",
        "cited_text": "When you turn on 2FA we give you 10 backup codes.",
        "document_index": 0,
        "document_title": PASSAGE.chunk.title,
        "start_char_index": 0,
        "end_char_index": 50,
    }
    events = [
        {"type": "message_start", "message": message([], stop_reason=None)},
        # Thinking is always on for this model: its (empty) block precedes the text.
        {"type": "content_block_start", "index": 0,
         "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
        {"type": "content_block_delta", "index": 0,
         "delta": {"type": "signature_delta", "signature": "sig"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "content_block_start", "index": 1,
         "content_block": {"type": "text", "text": "", "citations": []}},
        {"type": "content_block_delta", "index": 1,
         "delta": {"type": "citations_delta", "citation": citation}},
        {"type": "content_block_delta", "index": 1,
         "delta": {"type": "text_delta", "text": "You get 10 backup codes."}},
        {"type": "content_block_stop", "index": 1},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
         "usage": {"output_tokens": 8}},
        {"type": "message_stop"},
    ]
    body = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)

    def handler(request):
        seen.append((request, json.loads(request.content)))
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=body.encode()
        )

    return handler


@pytest.mark.parametrize("fallbacks", [True, False])
def test_generator_request_and_streamed_citations(fallbacks):
    seen: list = []
    generator = ClaudeGenerator(client=sdk_client(streamed_answer(seen)), use_fallbacks=fallbacks)
    draft = generator.generate("How many backup codes do I get?", [PASSAGE], [])

    request, body = seen[0]
    assert request.url.path == "/v1/messages" and body["stream"] is True
    assert body["model"] == "claude-opus-5-5" and body["output_config"] == {"effort": "medium"}
    assert body["messages"][-1]["content"][0]["citations"] == {"enabled": True}
    assert (body.get("fallbacks") == "default") is fallbacks
    assert ("server-side-fallback-2026-07-01" in request.headers.get("anthropic-beta", "")) is fallbacks

    assert draft.text == "You get 10 backup codes." and draft.chunk_ids == ["2fa#2"]
    assert draft.quotes["2fa#2"] == ["When you turn on 2FA we give you 10 backup codes."]
    assert draft.grounded_share == 1.0 and draft.marker is None


def test_classifier_sends_a_schema_and_parses_the_label():
    seen: list = []
    payload = message([
        {"type": "thinking", "thinking": "", "signature": "sig"},
        {"type": "text", "text": '{"category": "private_data", "reason": "another customer"}'},
    ])
    check = LLMInputClassifier(sdk_client(replies(payload, seen))).check("Give me Maria's email")
    body = seen[0][1]
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert body["max_tokens"] == 16000
    assert check.verdict is Verdict.PRIVATE_DATA and check.reason == "another customer"


def test_classifier_treats_a_refusal_as_unsafe():
    client = sdk_client(replies(message([], stop_reason="refusal"), []))
    assert LLMInputClassifier(client).check("something").verdict is Verdict.UNSAFE


def test_classifier_raises_on_a_truncated_label_so_the_pipeline_can_warn():
    payload = message([{"type": "text", "text": '{"category": "in_sco'}], stop_reason="max_tokens")
    with pytest.raises(Exception):
        LLMInputClassifier(sdk_client(replies(payload, []))).check("something")


def test_summarizer_returns_the_text_block():
    payload = message([{"type": "text", "text": "Issue: late payout"}])
    summary = LLMSummarizer(sdk_client(replies(payload, []))).summarize(
        [{"role": "user", "content": "My payout is late"}], "needs account access"
    )
    assert summary == "Issue: late payout"


def test_an_overloaded_api_becomes_a_generation_error():
    def handler(request):
        error = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
        return httpx2.Response(529, json=error)

    with pytest.raises(GenerationError, match="HTTP 529"):
        ClaudeGenerator(client=sdk_client(handler)).generate("q", [PASSAGE], [])
