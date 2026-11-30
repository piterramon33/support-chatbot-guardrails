import pytest
from fastapi.testclient import TestClient

from supportbot import SupportBot
from supportbot.api import create_app


@pytest.fixture
def client(bot: SupportBot):
    with TestClient(create_app(bot)) as test_client:
        yield test_client


def test_chat_returns_a_reply_with_sources(client: TestClient):
    response = client.post("/chat", json={"message": "How many backup codes do I get?"})
    assert response.status_code == 200
    body = response.json()
    assert body["action"] == "answer" and body["session_id"]
    assert body["sources"][0]["url"] == "https://help.larkbill.example/articles/two-factor-authentication"
    assert body["input_check"]["verdict"] == "allow" and body["output_check"]["passed"] is True


def test_session_is_kept_across_requests_and_handoff_can_be_confirmed(client: TestClient):
    first = client.post("/chat", json={"message": "Could you check why my payment failed?"}).json()
    assert first["action"] == "handoff" and first["handoff"]["status"] == "offered"
    confirmed = client.post(f"/sessions/{first['session_id']}/handoff")
    assert confirmed.status_code == 200 and confirmed.json()["ticket_id"] == "LB-000001"
    assert client.post(f"/sessions/{first['session_id']}/handoff").status_code == 404
    assert client.post("/sessions/unknown/handoff").status_code == 404


def test_metrics_and_health(client: TestClient):
    client.post("/chat", json={"message": "I want to talk to a real person."})
    metrics = client.get("/metrics").json()
    assert metrics["chats"] == 1 and metrics["chats_ended_in_handoff"] == 1
    health = client.get("/health").json()
    assert health["status"] == "ok" and health["passages"] > 100
    assert health["generator"] == "extractive" and health["llm_screening"] is False


def test_invalid_requests_are_rejected(client: TestClient):
    assert client.post("/chat", json={"message": ""}).status_code == 422
    assert client.post("/chat", json={"message": "   "}).status_code == 422
    assert client.post("/chat", json={}).status_code == 422


def test_chat_page_is_served(client: TestClient):
    response = client.get("/")
    assert response.status_code == 200 and "Larkbill support assistant" in response.text
