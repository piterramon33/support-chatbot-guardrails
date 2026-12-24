"""Settings, read from the environment. Nothing here loads a .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MODEL = "claude-opus-5-5"


@dataclass(frozen=True)
class Thresholds:
    """Similarity cut-offs. They depend on the embedder, so each one has its own pair.

    ``answer``:   the best passage must score at least this for the bot to answer.
    ``scope``:    below this, a message with no product vocabulary is treated as off-topic.
    ``coverage``: share of the question's words, weighted by rarity, that the chosen
                  article must contain. Only lexical embedders report coverage; it stops
                  answers where one common word matched and the subject did not.
    A message that fails ``answer`` or ``coverage`` gets a handoff offer, not a guess.
    """

    scope: float
    answer: float
    coverage: float = 0.0


# Measured with `supportbot calibrate` on eval/dev_questions.jsonl and the bundled corpus.
# After changing the corpus, run `supportbot calibrate --save`: it stores thresholds next
# to the index, where they take precedence over these.
#
# MiniLM similarity says whether a message is about the product, not whether an article
# answers it, so its two cuts sit together and only off-topic messages fall below them.
DEFAULT_THRESHOLDS = {
    "tfidf": Thresholds(scope=0.17, answer=0.22, coverage=0.28),
    "minilm": Thresholds(scope=0.22, answer=0.23),
}


def _flag(name: str, default: str) -> bool:
    return os.environ.get(name, default).strip().lower() not in {"off", "0", "false", "no"}


@dataclass(frozen=True)
class Settings:
    articles_dir: Path = Path("data/help_center")
    data_dir: Path = Path(".supportbot")
    embedder: str = "minilm"  # minilm | tfidf
    generator: str = "auto"  # auto | claude | extractive
    model: str = DEFAULT_MODEL
    guard_model: str = DEFAULT_MODEL
    effort: str = "medium"
    use_fallbacks: bool = True
    llm_guard: bool = True  # only used when the Claude generator is active
    top_k: int = 4
    max_message_chars: int = 2000
    # Links and email addresses in a reply must be on these domains. Empty disables the check.
    allowed_domains: tuple[str, ...] = ("larkbill.example",)
    # Share of a reply's text that must carry a citation, or the reply is withheld. Set from
    # 40 Claude replies to the dev questions: 0.8 x their 5th percentile, capped at 0.45.
    min_grounded_share: float = 0.45

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ.get
        return cls(
            articles_dir=Path(env("SUPPORTBOT_ARTICLES", "data/help_center")),
            data_dir=Path(env("SUPPORTBOT_DATA", ".supportbot")),
            embedder=env("SUPPORTBOT_EMBEDDER", "minilm").lower(),
            generator=env("SUPPORTBOT_GENERATOR", "auto").lower(),
            model=env("SUPPORTBOT_MODEL", DEFAULT_MODEL),
            guard_model=env("SUPPORTBOT_GUARD_MODEL", DEFAULT_MODEL),
            effort=env("SUPPORTBOT_EFFORT", "medium").lower(),
            use_fallbacks=_flag("SUPPORTBOT_FALLBACKS", "on"),
            llm_guard=_flag("SUPPORTBOT_LLM_GUARD", "on"),
            top_k=int(env("SUPPORTBOT_TOP_K", "4")),
            max_message_chars=int(env("SUPPORTBOT_MAX_CHARS", "2000")),
            allowed_domains=tuple(
                domain.strip()
                for domain in env("SUPPORTBOT_ALLOWED_DOMAINS", "larkbill.example").split(",")
                if domain.strip()
            ),
            min_grounded_share=float(env("SUPPORTBOT_MIN_GROUNDED_SHARE", "0.45")),
        )

    @property
    def index_dir(self) -> Path:
        return self.data_dir / "index"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "supportbot.sqlite3"
