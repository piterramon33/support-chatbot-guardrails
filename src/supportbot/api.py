"""HTTP API and a small chat page.

    POST /chat                       send a message, get a guarded reply
    POST /sessions/{id}/handoff      confirm a handoff the bot offered
    GET  /metrics                    chats, handoffs, refusals, latency
    GET  /health                     index size and active generator
    GET  /                           chat page

The server has no authentication. Keep it on localhost or put it behind your own.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .models import ChatResponse, Handoff
from .pipeline import SupportBot, open_bot

STATIC = Path(__file__).parent / "static"


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    session_id: str | None = Field(default=None, max_length=64)


def create_app(bot: SupportBot | None = None) -> FastAPI:
    state: dict[str, object] = {"bot": bot, "error": None}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if state["bot"] is None:
            try:
                state["bot"] = open_bot()
            except (FileNotFoundError, ValueError, RuntimeError) as exc:
                state["error"] = str(exc)  # report it on each request instead of dying at boot
        yield

    app = FastAPI(title="Support Chatbot with Guardrails", version="0.1.0", lifespan=lifespan)

    def current() -> SupportBot:
        if state["bot"] is None:
            raise HTTPException(status_code=503, detail=state["error"] or "The index is not loaded.")
        return state["bot"]  # type: ignore[return-value]

    @app.post("/chat", response_model=ChatResponse)
    def chat(request: ChatRequest) -> ChatResponse:
        if not request.message.strip():
            raise HTTPException(status_code=422, detail="The message is empty.")
        return current().chat(request.message, request.session_id)

    @app.post("/sessions/{session_id}/handoff", response_model=Handoff)
    def confirm_handoff(session_id: str) -> Handoff:
        try:
            return current().confirm_handoff(session_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="No handoff is pending for this session.") from None

    @app.get("/metrics")
    def metrics() -> dict:
        return current().metrics()

    @app.get("/health")
    def health() -> dict:
        bot = current()
        return {
            "status": "ok",
            "passages": bot.kb.count(),
            "embedder": bot.kb.embedder_name,
            "generator": bot.generator.name,
            "llm_screening": bot.classifier is not None,
        }

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    return app


app = create_app()
