"""Text helpers shared by the lexical embedder, the extractive generator and the guards."""

from __future__ import annotations

import re
import unicodedata

STOPWORDS = frozenset(
    """
    a about after again all also am an and any are as at be because been before being but by can
    could did do does doing done each for from get gets getting go going got had has have having
    he her here him his how i if in into is it its just like may me might more most much my need
    needs no not now of off on once one only or other our out over own please same she should so
    some such than that the their them then there these they this those through to too until up us
    very want wants was we were what when where which while who why will with without would you
    your yours am ve ll re d s t don didn doesn isn aren wasn weren won couldn shouldn
    many long soon often ever yet still already anymore really actually
    """.split()
)

# Multi-word expressions folded into one token before tokenizing, so that
# "log in", "sign-in" and "signing in" all meet in the same place.
_PHRASES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), replacement)
    for pattern, replacement in (
        (r"\b(?:two|2)[\s-]?(?:factor|step)(?:\s+(?:authentication|verification|login))?\b", " twofactor "),
        (r"\b(?:2fa|mfa)\b", " twofactor "),
        (r"\b(?:log(?:ged|ging)?|sign(?:ed|ing)?)[\s-]?in(?:to)?\b", " signin "),
        (r"\blogin\b", " signin "),
        (r"\bmoney[\s-]back\b", " refund "),
        (r"\be-mail\b", " email "),
        (r"\bcharge[\s-]?backs?\b", " dispute "),
        (r"\bcredit notes?\b", " creditnote "),
        (r"\bback[\s-]?up codes?\b", " backupcode "),
    )
)

# Stem -> canonical stem. A short list of support vocabulary, not a thesaurus.
_CANONICAL = {
    "cost": "pric", "paid": "pay", "sent": "send", "lost": "lose", "los": "lose",
    "bought": "purchas", "buy": "purchas", "reimburs": "refund", "stop": "cancel",
    "terminat": "cancel", "unsubscrib": "cancel", "customer": "client", "quot": "estimat",
    "declin": "fail", "reject": "fail", "bounc": "fail", "reply": "respond", "answer": "respond",
    "download": "export", "remov": "delet", "eras": "delet", "peopl": "user", "person": "user",
    "seat": "user", "monthly": "month", "yearly": "year", "annual": "year", "annually": "year",
    "weekly": "week", "daily": "day", "mail": "email", "outag": "down", "incident": "down",
    "payment": "pay",
}

_TOKEN = re.compile(r"[a-z0-9]+(?:[.,][0-9]+)*%?")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")


def fold(text: str) -> str:
    """Lowercase and apply Unicode compatibility folding."""
    return unicodedata.normalize("NFKC", text).lower()


def stem(word: str) -> str:
    """A deliberately small suffix stripper: enough to match plurals and verb forms."""
    if word in _CANONICAL:
        return _CANONICAL[word]
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 5 and word.endswith("ing"):
        word = word[:-3]
    elif len(word) > 4 and word.endswith("ed"):
        word = word[:-2]
    elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    if len(word) > 4 and word.endswith("e"):
        word = word[:-1]
    return _CANONICAL.get(word, word)


def tokenize(text: str, *, keep_stopwords: bool = False) -> list[str]:
    """Split into canonical stems. Numbers, prices and percentages survive as tokens."""
    text = fold(text)
    for pattern, replacement in _PHRASES:
        text = pattern.sub(replacement, text)
    out: list[str] = []
    for raw in _TOKEN.findall(text):
        if not keep_stopwords and raw in STOPWORDS:
            continue
        out.append(raw if raw[0].isdigit() else stem(raw))
    return out


def split_sentences(text: str) -> list[str]:
    """Sentences and list items, in order."""
    sentences: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        line = re.sub(r"^(?:[-*]|\d+\.)\s+", "", line)
        sentences.extend(part.strip() for part in _SENTENCE_END.split(line) if part.strip())
    return sentences
