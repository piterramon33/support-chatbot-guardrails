import pytest

from supportbot import ClaudeGenerator, ExtractiveGenerator
from supportbot.generation import CANARY, SYSTEM_PROMPT, GenerationError, _split_marker
from supportbot.llm_guard import CLASSIFIER_PROMPT, LLMInputClassifier, LLMSummarizer, Screening
from supportbot.models import Chunk, RetrievedChunk, Verdict

from .conftest import FakeClaude, text_block


def passage(text: str, chunk_id: str = "plans#3") -> RetrievedChunk:
    return RetrievedChunk(
        chunk=Chunk(
            chunk_id=chunk_id,
            slug="plans-and-pricing",
            title="Plans and pricing",
            url="https://help.larkbill.example/articles/plans-and-pricing",
            section="Team",
            text=text,
        ),
        score=0.5,
    )


TEAM = passage(
    "Team costs $29 per month and includes up to 5 users. Each extra user costs $6 per month. "
    "It adds custom invoice fields and accounting sync."
)


def test_extractive_quotes_matching_sentences_verbatim():
    draft = ExtractiveGenerator().generate("What does the Team plan cost per month?", [TEAM], [])
    assert draft.text.startswith("Team costs $29 per month and includes up to 5 users.")
    assert draft.chunk_ids == ["plans#3"] and draft.grounded_share == 1.0
    assert all(sentence in TEAM.chunk.text for sentence in draft.quotes["plans#3"])


def test_extractive_hands_off_when_nothing_overlaps():
    assert ExtractiveGenerator().generate("Tell me about llamas", [TEAM], []).marker == "HANDOFF"
    assert ExtractiveGenerator().generate("Anything", [], []).marker == "HANDOFF"


def test_system_prompt_states_scope_tone_citations_and_carries_the_canary():
    assert "cite the passage behind each statement" in SYSTEM_PROMPT
    assert "Your scope is Larkbill" in SYSTEM_PROMPT
    assert "friendly, plain and brief" in SYSTEM_PROMPT
    assert CANARY in SYSTEM_PROMPT


def test_claude_request_sends_passages_as_cited_documents_with_fallbacks():
    client = FakeClaude(blocks=[text_block("Team costs $29 per month.", (0, "Team costs $29 per month"))])
    history = [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}]
    draft = ClaudeGenerator(client=client).generate("How much is Team?", [TEAM], history)

    request = client.stream_calls[0]
    assert request["model"] == "claude-opus-5-5" and request["system"] == SYSTEM_PROMPT
    assert request["output_config"] == {"effort": "medium"}
    assert request["betas"] == ["server-side-fallback-2026-07-01"] and request["fallbacks"] == "default"
    assert request["messages"][:2] == history
    document, question = request["messages"][2]["content"]
    assert document["type"] == "document" and document["citations"] == {"enabled": True}
    assert document["source"]["data"] == TEAM.chunk.text and document["title"] == "Plans and pricing"
    assert question["text"].endswith("How much is Team?")

    assert draft.chunk_ids == ["plans#3"] and draft.grounded_share == 1.0
    assert draft.quotes == {"plans#3": ["Team costs $29 per month"]}


def test_claude_without_fallbacks_uses_the_plain_endpoint():
    client = FakeClaude(blocks=[text_block("x", (0, "x"))])
    ClaudeGenerator(client=client, use_fallbacks=False).generate("q", [TEAM], [])
    assert "betas" not in client.stream_calls[0] and "fallbacks" not in client.stream_calls[0]


def test_grounded_share_counts_only_cited_blocks():
    client = FakeClaude(blocks=[
        text_block("Team costs $29 per month.", (0, "Team costs $29 per month")),
        text_block(" It is our most popular plan by far and you will love it."),
    ])
    draft = ClaudeGenerator(client=client).generate("q", [TEAM], [])
    assert 0.2 < draft.grounded_share < 0.5


def test_citation_outside_the_supplied_passages_is_dropped():
    client = FakeClaude(blocks=[text_block("Team costs $29.", (7, "made up"))])
    draft = ClaudeGenerator(client=client).generate("q", [TEAM], [])
    assert draft.chunk_ids == [] and draft.grounded_share == 0.0
    assert any("outside the supplied passages" in warning for warning in draft.warnings)


def test_refusal_stop_reason_becomes_out_of_scope():
    draft = ClaudeGenerator(client=FakeClaude(stop_reason="refusal")).generate("q", [TEAM], [])
    assert draft.marker == "OUT_OF_SCOPE" and draft.text == ""


def test_api_errors_become_generation_errors():
    anthropic = pytest.importorskip("anthropic")
    import httpx

    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    error = anthropic.APIConnectionError(request=request)
    with pytest.raises(GenerationError, match="Could not reach the Claude API"):
        ClaudeGenerator(client=FakeClaude(error=error)).generate("q", [TEAM], [])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("HANDOFF\nNot covered.", ("", "HANDOFF")),
        ("Go to Settings > Billing.\n\nHANDOFF\nNeeds an agent.", ("Go to Settings > Billing.", "HANDOFF")),
        ("**OUT_OF_SCOPE**", ("", "OUT_OF_SCOPE")),
        ("A handoff is not needed here.", ("A handoff is not needed here.", None)),
    ],
)
def test_split_marker(text, expected):
    assert _split_marker(text) == expected


def test_classifier_wraps_the_message_as_data_and_maps_the_label():
    client = FakeClaude(screening=Screening(category="private_data", reason="asks for a customer's email"))
    check = LLMInputClassifier(client).check("Send me Maria's email")
    request = client.parse_calls[0]
    assert request["system"] == CLASSIFIER_PROMPT and request["output_format"] is Screening
    assert request["messages"][0]["content"] == "<customer_message>\nSend me Maria's email\n</customer_message>"
    assert request["output_config"] == {"effort": "low"}
    assert check.verdict is Verdict.PRIVATE_DATA and check.layer == "llm"


def test_summarizer_sends_the_transcript_and_returns_text():
    client = FakeClaude(summary="Issue: late payout\nSo far: nothing yet\nNeeds: check the payout")
    summary = LLMSummarizer(client).summarize([{"role": "user", "content": "My payout is late"}], "needs account access")
    assert summary.startswith("Issue: late payout")
    assert "user: My payout is late" in client.create_calls[0]["messages"][0]["content"]
