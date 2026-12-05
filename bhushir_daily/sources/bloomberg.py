"""Bloomberg via Calibre's maintained news recipe.

Bloomberg's site changes often and blocks naive scrapers. Calibre ships a
recipe that its community keeps working, so we let `ebook-convert` do the
fetching, then lift the articles out of the EPUB it produces and re-typeset
them in our own paper.
"""

from __future__ import annotations

import logging
import re
import posixpath
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup
from ebooklib import epub

from ..clean import clean_html, plain_summary
from ..config import BloombergConfig, Config
from ..models import Article

log = logging.getLogger(__name__)

# Fake origin so urljoin() can resolve relative image paths inside the EPUB.
EPUB_ORIGIN = "http://calibre-epub.invalid/"


def fetch_bloomberg(cfg: Config, seen: set[str]) -> list[Article]:
    bb = cfg.bloomberg
    exe = shutil.which("ebook-convert")
    if not exe:
        log.error("Bloomberg is enabled but Calibre's ebook-convert is not on PATH; skipping")
        return []

    with tempfile.TemporaryDirectory(prefix="bhushir-bbg-") as tmp:
        out = Path(tmp) / "bloomberg.epub"
        recipe = bb.recipe if bb.recipe.endswith(".recipe") else f"{bb.recipe}.recipe"
        cmd = [exe, recipe, str(out), *bb.extra_args]
        log.info("running %s", " ".join(cmd))
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=bb.timeout_minutes * 60
            )
        except subprocess.TimeoutExpired:
            log.error("Calibre recipe timed out after %d min", bb.timeout_minutes)
            return []
        if proc.returncode != 0 or not out.exists():
            log.error("Calibre recipe failed (exit %s):\n%s", proc.returncode, proc.stdout[-3000:] + proc.stderr[-3000:])
            return []
        return articles_from_calibre_epub(out, bb, cfg, seen)


def articles_from_calibre_epub(path: Path, bb: BloombergConfig, cfg: Config, seen: set[str]) -> list[Article]:
    book = epub.read_epub(str(path), options={"ignore_ncx": False})
    items = {it.get_name(): it for it in book.get_items()}

    def fetch_image(url: str) -> bytes | None:
        if not url.startswith(EPUB_ORIGIN):
            return None
        name = unquote(urlparse(url).path.lstrip("/"))
        item = items.get(name) or items.get(posixpath.normpath(name))
        return item.get_content() if item else None

    wanted = {s.lower() for s in bb.include_sections}
    unwanted = {s.lower() for s in bb.exclude_sections}
    articles: list[Article] = []
    urls: set[str] = set()
    for section_title, title, href in _walk_toc(book.toc):
        if len(articles) >= bb.max_articles:
            break
        sec = (section_title or "").lower()
        if (wanted and sec not in wanted) or sec in unwanted:
            continue
        name = href.split("#", 1)[0]
        item = items.get(name)
        if item is None:
            continue
        raw = item.get_content().decode("utf-8", errors="replace")
        url = _original_url(raw) or f"bloomberg:{title}"
        if url in seen or url in urls:
            continue  # the recipe lists some stories under several sections
        urls.add(url)
        raw, author, deck = _split_meta(raw)

        body, _ = clean_html(raw, EPUB_ORIGIN + name, None, cfg.max_image_width)
        body = _tidy(body, title)
        if not body:
            continue
        finalize = None
        if cfg.images:
            def finalize(raw=raw, name=name, title=title):
                html, images = clean_html(raw, EPUB_ORIGIN + name, fetch_image, cfg.max_image_width)
                return _tidy(html, title), images
        articles.append(
            Article(
                title=title,
                url=url,
                source="Bloomberg",
                section=bb.section,
                html=body,
                author=author,
                summary=deck or plain_summary(body),
                priority=bb.priority,
                auto_section=True,
                category=section_title,
                finalize=finalize,
            )
        )
    log.info("Bloomberg: %d article(s)", len(articles))
    return articles


def _walk_toc(toc, section: str | None = None):
    """Yield (section_title, article_title, href) for every leaf in the TOC."""
    for node in toc:
        if isinstance(node, tuple):
            head, children = node
            yield from _walk_toc(children, getattr(head, "title", None))
        elif isinstance(node, epub.Link):
            if section is None:
                continue  # top-level links are calibre's own index pages
            yield section, node.title, node.href


def _original_url(raw: str) -> str | None:
    """The Bloomberg recipe stores the source URL in the headline's title attribute;
    other recipes put it in calibre's navbar ('downloaded by calibre from <URL>')."""
    soup = BeautifulSoup(raw, "lxml")
    h = soup.find(["h1", "h2"], title=lambda t: t and t.startswith("http"))
    if h:
        return h["title"]
    for bar in soup.find_all(class_=lambda c: c and "calibre_navbar" in c):
        for a in bar.find_all("a", href=True):
            if a["href"].startswith("http") and "calibre-ebook.com" not in a["href"]:
                return a["href"]
    return None


def _split_meta(raw: str) -> tuple[str, str | None, str | None]:
    """Pull byline (.auth) and standfirst (.subhead) out of the recipe's HTML,
    and drop the category label (.cat), so the body starts with the story."""
    soup = BeautifulSoup(raw, "lxml")
    author = deck = None
    auth = soup.find(class_="auth")
    if auth:
        text = auth.get_text(" ", strip=True)
        m = re.match(r"(?:By\s+)?(.+?)\s*(?:\||$)", text)
        author = m.group(1).strip() if m and m.group(1) else None
        auth.decompose()
    sub = soup.find(class_="subhead")
    if sub:
        deck = sub.get_text(" ", strip=True) or None
    for tag in soup.find_all(class_=["cat", "time"]):
        tag.decompose()
    return str(soup), author, deck


def _tidy(body: str, title: str) -> str:
    soup = BeautifulSoup(body, "lxml")
    root = soup.body or soup
    # Our template prints the headline; drop the recipe's copy of it.
    first_h = root.find(["h1", "h2"])
    if first_h and first_h.get_text(strip=True) == title.strip():
        first_h.decompose()
    # Internal calibre links point into the throwaway EPUB.
    for a in root.find_all("a", href=True):
        if a["href"].startswith(EPUB_ORIGIN):
            a.unwrap()
    return "".join(str(c) for c in root.contents).strip()
