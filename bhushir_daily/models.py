from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

WORDS_PER_MINUTE = 230


@dataclass
class Image:
    """An image already converted for e-ink, ready to embed in the EPUB."""

    file_name: str  # e.g. "images/3f9a1c.jpg"
    data: bytes
    media_type: str = "image/jpeg"


@dataclass
class Article:
    title: str
    url: str
    source: str  # publication name shown in the byline, e.g. "Money Stuff"
    section: str  # newspaper section, e.g. "Middle East"
    html: str  # cleaned body HTML (no <html>/<body> wrapper), text only until finalized
    author: str | None = None
    published: datetime | None = None
    summary: str = ""
    images: list[Image] = field(default_factory=list)
    # Editor inputs
    priority: int = 3
    auto_section: bool = False
    longform: bool = False
    brief_only: bool = False
    category: str | None = None  # the source's own section, e.g. Bloomberg "Economics"
    score: float = 0.0
    also_in: list[str] = field(default_factory=list)  # other sources that ran the same story
    label: str | None = None  # e.g. "Newsletter": shown next to the source
    link: str | None = None  # the full article on the web (when url isn't one, e.g. emails)

    @property
    def web_link(self) -> str | None:
        if self.link:
            return self.link
        return self.url if self.url.startswith("http") else None

    @property
    def web_host(self) -> str:
        from urllib.parse import urlparse
        return (urlparse(self.web_link or "").hostname or "").removeprefix("www.")
    # Re-cleans the body with images embedded. Only run for printed articles,
    # so the paper doesn't download images for stories the editor drops.
    finalize: Callable[[], tuple[str, list[Image]]] | None = field(default=None, repr=False)
    _words: int | None = field(default=None, repr=False)

    @property
    def word_count(self) -> int:
        if self._words is None:
            from bs4 import BeautifulSoup

            self._words = len(BeautifulSoup(self.html, "lxml").get_text(" ").split())
        return self._words

    @property
    def minutes(self) -> float:
        return self.word_count / WORDS_PER_MINUTE

    @property
    def reading_minutes(self) -> int:
        return max(1, round(self.minutes))

    def embed_images(self) -> None:
        if self.finalize is None:
            return
        html, images = self.finalize()
        if html:
            self.html, self.images = html, images
        self.finalize = None
