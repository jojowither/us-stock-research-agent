"""Cutting a 10-K's Item 1A into Passages and embedding them."""

import asyncio
import hashlib
import re
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from html.parser import HTMLParser

from pydantic_ai import Embedder
from pydantic_ai.embeddings import EmbeddingModel
from pydantic_ai.embeddings.google import GoogleEmbeddingModel, GoogleEmbeddingSettings
from pydantic_ai.embeddings.test import TestEmbeddingModel

from stock_agent.answering import google_provider
from stock_agent.settings import EMBEDDING_MODEL_NAME, TEST_EMBEDDING_MODEL, ModelSettings

# Truncated from the model's 3072: enough for a few thousand Passages, and within the
# 2000 dimensions an HNSW index on a pgvector `vector` column allows.
EMBEDDING_DIMENSIONS = 768
RISK_FACTORS = "1A"

# A Passage is a few paragraphs: about 300 to 600 tokens, at roughly 4 tokens per 3 words.
PASSAGE_MIN_WORDS = 225
PASSAGE_MAX_WORDS = 450
# Shorter than any real Item 1A (Apple's is about 12,000 words): a cut that small has
# caught a cross-reference or a heading, not the Risk Factors.
SECTION_MIN_WORDS = 1000

_RISK_FACTORS_HEADING = re.compile(r"item\s*1a\.?\s*(risk\s+factors\.?)?", re.IGNORECASE)
_NEXT_ITEM_HEADING = re.compile(r"item\s*(1b|1c|2)\.?(\s+[a-z][a-z ,]*)?\.?", re.IGNORECASE)
# Blocks a 10-K's HTML lays text out in; each one ends a paragraph.
_BLOCK_TAGS = {"p", "div", "tr", "li", "br", "table", "h1", "h2", "h3", "h4", "h5", "h6"}


class SectionNotFound(Exception):
    """Item 1A could not be cut from the 10-K; the message reads as a clause."""


@dataclass(frozen=True)
class PassageText:
    """One Passage before it is embedded: its place in the Filing Section and its text."""

    section: str
    position: int
    text: str

    def embedding_key(self, model_name: str) -> str:
        """Identifies the embedding: the same text, model and size never need a new one."""
        source = f"{model_name}|{EMBEDDING_DIMENSIONS}|{self.text}"
        return hashlib.sha256(source.encode()).hexdigest()


def risk_factor_passages(html: str) -> list[PassageText]:
    """The Passages of the 10-K's Item 1A, in order. Raises SectionNotFound."""
    paragraphs = _paragraphs(html)
    starts = [i for i, text in enumerate(paragraphs) if _RISK_FACTORS_HEADING.fullmatch(text)]
    if not starts:
        raise SectionNotFound("its 10-K has no Item 1A Risk Factors heading")
    # The table of contents lists Item 1A too; the Risk Factors are the longest cut.
    section = max((_section_from(paragraphs, start) for start in starts), key=_word_count)
    words = _word_count(section)
    if words < SECTION_MIN_WORDS:
        raise SectionNotFound(
            f"its 10-K's Item 1A is only {words} words, too short to be the Risk Factors"
        )
    return [
        PassageText(RISK_FACTORS, position, text) for position, text in enumerate(_merge(section))
    ]


def _section_from(paragraphs: list[str], start: int) -> list[str]:
    """The paragraphs after the heading at `start`, up to the next Item's heading."""
    end = next(
        (
            i
            for i in range(start + 1, len(paragraphs))
            if _NEXT_ITEM_HEADING.fullmatch(paragraphs[i])
        ),
        len(paragraphs),
    )
    return _without_page_furniture(paragraphs[start + 1 : end])


def _word_count(paragraphs: list[str]) -> int:
    return sum(len(text.split()) for text in paragraphs)


def build_embedding_model(settings: ModelSettings) -> EmbeddingModel:
    """The embedding model the settings name, on the same credentials as the chat model.
    Raises ValueError for an unreadable key file."""
    if settings.stock_agent_embedding_model == TEST_EMBEDDING_MODEL:
        return TestEmbeddingModel(dimensions=EMBEDDING_DIMENSIONS)
    return GoogleEmbeddingModel(EMBEDDING_MODEL_NAME, provider=google_provider(settings))


def embedder(model: EmbeddingModel) -> Embedder:
    """Embeds at the stored number of dimensions."""
    return Embedder(model, settings=GoogleEmbeddingSettings(dimensions=EMBEDDING_DIMENSIONS))


def embed_documents(model: EmbeddingModel, texts: Sequence[str]) -> list[list[float]]:
    """Embed Passages as documents to be searched. Raises a model error as the agent does.
    Synchronous, and safe to call while an event loop runs."""
    documents = embedder(model).embed_documents(list(texts))
    # A thread of its own runs a fresh event loop: Ingestion is synchronous, but its caller
    # may already run one (an async test, or a server ingesting on demand later).
    with ThreadPoolExecutor(max_workers=1) as worker:
        result = worker.submit(asyncio.run, documents).result()
    return [list(vector) for vector in result.embeddings]


def _paragraphs(html: str) -> list[str]:
    parser = _TextBlocks()
    parser.feed(html)
    parser.close()
    return parser.blocks


def _without_page_furniture(paragraphs: list[str]) -> list[str]:
    """Drop page numbers and the header or footer repeated on every page, which differ
    only in their page number."""
    counts = Counter(_digits_masked(text) for text in paragraphs)
    return [text for text in paragraphs if not text.isdigit() and counts[_digits_masked(text)] < 3]


def _digits_masked(text: str) -> str:
    return re.sub(r"\d+", "#", text)


def _merge(paragraphs: list[str]) -> list[str]:
    """Paragraphs merged in order into Passages of about PASSAGE_MIN_WORDS to
    PASSAGE_MAX_WORDS; a longer paragraph stays whole, and a short tail joins the one before."""
    passages: list[list[str]] = []
    current: list[str] = []
    for paragraph in paragraphs:
        size = sum(len(text.split()) for text in current)
        if current and size + len(paragraph.split()) > PASSAGE_MAX_WORDS:
            passages.append(current)
            current = []
        current.append(paragraph)
        if sum(len(text.split()) for text in current) >= PASSAGE_MIN_WORDS:
            passages.append(current)
            current = []
    if current:
        if passages:
            passages[-1].extend(current)
        else:
            passages.append(current)
    return ["\n\n".join(texts) for texts in passages]


class _TextBlocks(HTMLParser):
    """The visible text of an HTML document, one entry per block, whitespace collapsed.
    Skips hidden content such as an inline XBRL header."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[str] = []
        self._text: list[str] = []
        # Open elements, each marked hidden or not, to know when hidden content ends.
        self._hidden: list[bool] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _BLOCK_TAGS:
            self._flush()
        if tag in _VOID_TAGS:
            return
        style = (dict(attrs).get("style") or "").replace(" ", "").lower()
        self._hidden.append("display:none" in style or tag == "ix:header")

    def handle_endtag(self, tag: str) -> None:
        if tag in _BLOCK_TAGS:
            self._flush()
        if tag not in _VOID_TAGS and self._hidden:
            self._hidden.pop()

    def handle_data(self, data: str) -> None:
        if not any(self._hidden):
            self._text.append(data)

    def close(self) -> None:
        super().close()
        self._flush()

    def _flush(self) -> None:
        text = " ".join("".join(self._text).split())
        self._text = []
        if text:
            self.blocks.append(text)


_VOID_TAGS = {"br", "img", "hr", "meta", "link", "input", "col", "area", "base", "wbr"}
