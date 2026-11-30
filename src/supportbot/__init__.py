"""Customer support chatbot with guardrails."""

from .config import Settings, Thresholds
from .embeddings import TfidfEmbeddings, MiniLMEmbeddings, build_embedder
from .generation import ClaudeGenerator, ExtractiveGenerator
from .guardrails import InputGuard, OutputGuard
from .models import Action, ChatResponse, Verdict
from .pipeline import SupportBot, open_bot
from .store import KnowledgeBase

__version__ = "0.1.0"

__all__ = [
    "Action",
    "ChatResponse",
    "ClaudeGenerator",
    "ExtractiveGenerator",
    "TfidfEmbeddings",
    "InputGuard",
    "KnowledgeBase",
    "MiniLMEmbeddings",
    "OutputGuard",
    "Settings",
    "SupportBot",
    "Thresholds",
    "Verdict",
    "build_embedder",
    "open_bot",
]
