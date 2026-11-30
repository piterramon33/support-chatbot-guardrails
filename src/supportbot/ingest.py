"""Load help-center articles and split them by heading.

Each article is a Markdown file with a small front matter block::

    ---
    title: Reset your password
    slug: reset-your-password
    url: https://help.example.com/articles/reset-your-password
    category: Account and login
    updated: 2026-09-14
    ---

Every chunk keeps the article title and URL, so an answer can always link its source.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter

from .models import Chunk

_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)
REQUIRED_FIELDS = ("title", "url")


class ArticleError(ValueError):
    """An article file is missing its front matter or a required field."""


@dataclass(frozen=True)
class Article:
    slug: str
    title: str
    url: str
    category: str
    updated: str
    body: str


def parse_article(path: Path) -> Article:
    raw = path.read_text(encoding="utf-8")
    match = _FRONT_MATTER.match(raw)
    if not match:
        raise ArticleError(f"{path.name}: no front matter block")
    fields: dict[str, str] = {}
    for line in match.group(1).splitlines():
        key, separator, value = line.partition(":")
        if separator:
            fields[key.strip().lower()] = value.strip()
    missing = [name for name in REQUIRED_FIELDS if not fields.get(name)]
    if missing:
        raise ArticleError(f"{path.name}: missing front matter field(s): {', '.join(missing)}")
    return Article(
        slug=fields.get("slug") or path.stem,
        title=fields["title"],
        url=fields["url"],
        category=fields.get("category", ""),
        updated=fields.get("updated", ""),
        body=raw[match.end():],
    )


def load_articles(directory: Path) -> list[Article]:
    directory = Path(directory)
    if not directory.is_dir():
        raise FileNotFoundError(f"Article folder not found: {directory}")
    articles = [parse_article(path) for path in sorted(directory.glob("*.md"))]
    slugs = [article.slug for article in articles]
    duplicates = sorted({slug for slug in slugs if slugs.count(slug) > 1})
    if duplicates:
        raise ArticleError(f"Duplicate article slug(s): {', '.join(duplicates)}")
    return articles


_HEADER_SPLITTER = MarkdownHeaderTextSplitter(
    headers_to_split_on=[("#", "h1"), ("##", "h2"), ("###", "h3")], strip_headers=True
)
_SIZE_SPLITTER = RecursiveCharacterTextSplitter(chunk_size=1200, chunk_overlap=120)


def split_article(article: Article) -> list[Chunk]:
    """One chunk per section; a long section is split further with a small overlap."""
    chunks: list[Chunk] = []
    sections = _SIZE_SPLITTER.split_documents(_HEADER_SPLITTER.split_text(article.body))
    for position, section in enumerate(sections):
        text = section.page_content.strip()
        if not text:
            continue
        headings = [section.metadata[key] for key in ("h2", "h3") if section.metadata.get(key)]
        chunks.append(
            Chunk(
                chunk_id=f"{article.slug}#{position}",
                slug=article.slug,
                title=article.title,
                url=article.url,
                section=" > ".join(headings) or "Overview",
                category=article.category,
                text=text,
            )
        )
    return chunks


def embedding_text(chunk: Chunk) -> str:
    """What gets embedded: the passage with its title and heading, which carry the topic."""
    return f"{chunk.title}. {chunk.section}.\n{chunk.text}"
