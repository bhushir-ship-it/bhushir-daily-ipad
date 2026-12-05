"""RSS/Atom feeds: Substack, newsletters, blogs, anything with a feed."""

from __future__ import annotations

import calendar
import logging
import os
import re
from datetime import datetime, timedelta, timezone

import feedparser
import requests
import trafilatura
from bs4 import BeautifulSoup

from ..clean import clean_html, plain_summary
from ..config import Config, FeedConfig
from ..http import make_image_fetcher, session
from ..models import Article

log = logging.getLogger(__name__)

# Below this many words we assume the feed only carries a teaser and fetch the page.
TEASER_WORDS = 250


def fetch_feed(feed: FeedConfig, cfg: Config, since: datetime, seen: set[str]) -> list[Article]:
    s = session()
    cookie = os.environ.get(feed.cookie_env) if feed.cookie_env else None
    if cookie:
        s.headers["Cookie"] = cookie

    try:
        r = s.get(feed.url, timeout=30)
        r.raise_for_status()
    except requests.RequestException as e:
        log.warning("feed %s failed: %s", feed.url, e)
        return []

    window_start = since
    if feed.lookback_hours is not None:
        window_start = datetime.now(timezone.utc) - timedelta(hours=feed.lookback_hours)

    parsed = feedparser.parse(r.content)
    source = feed.name or parsed.feed.get("title") or feed.url
    fetch_image = make_image_fetcher(s) if cfg.images else None

    articles: list[Article] = []
    for entry in parsed.entries:
        if len(articles) >= feed.max_articles:
            break
        url = entry.get("link") or entry.get("id")
        if not url or url in seen:
            continue
        published = _entry_time(entry)
        if published and published < window_start:
            continue

        raw = _entry_html(entry)
        if feed.full_text and _words(raw) < TEASER_WORDS:
            page = _fetch_full_text(s, url)
            if page and _words(page) > _words(raw):
                raw = page

        if not cookie and is_paywall_teaser(raw):
            log.info("skipping paywalled post %s (set cookie_env for this feed to include it)", url)
            continue

        # Text only for now; images are fetched later for the stories the editor keeps.
        body, _ = clean_html(raw, url, None, cfg.max_image_width)
        if not body:
            log.info("skipping empty article %s", url)
            continue
        finalize = None
        if fetch_image is not None:
            finalize = (lambda raw=raw, url=url:
                        clean_html(raw, url, fetch_image, cfg.max_image_width))
        articles.append(
            Article(
                title=_text(entry.get("title")) or "(untitled)",
                url=url,
                source=source,
                section=feed.section,
                html=body,
                author=entry.get("author"),
                published=published,
                summary=plain_summary(entry.get("summary") or body),
                priority=feed.priority,
                auto_section=feed.auto_section,
                longform=feed.longform,
                brief_only=feed.brief_only,
                finalize=finalize,
            )
        )
    log.info("%s: %d article(s)", source, len(articles))
    return articles


PAYWALL_RE = re.compile(
    r"keep reading with a \d+-day free trial|this post is for paid subscribers|"
    r"subscribe to [^.]{1,80} to keep reading|already a paid subscriber\?",
    re.I,
)


def is_paywall_teaser(html: str) -> bool:
    """Substack's teaser for paid posts: a few paragraphs then a subscribe wall."""
    text = BeautifulSoup(html or "", "lxml").get_text(" ", strip=True)
    return bool(PAYWALL_RE.search(text)) and len(text.split()) < 600


def _entry_html(entry) -> str:
    for c in entry.get("content") or []:
        if c.get("value"):
            return c["value"]
    return entry.get("summary") or ""


def _entry_time(entry) -> datetime | None:
    for key in ("published_parsed", "updated_parsed"):
        t = entry.get(key)
        if t:
            return datetime.fromtimestamp(calendar.timegm(t), tz=timezone.utc)
    return None


def _fetch_full_text(s: requests.Session, url: str) -> str | None:
    try:
        r = s.get(url, timeout=30)
        r.raise_for_status()
    except requests.RequestException as e:
        log.debug("page %s failed: %s", url, e)
        return None
    return trafilatura.extract(
        r.text,
        url=url,
        output_format="html",
        include_images=True,
        include_links=True,
        include_comments=False,
        favor_recall=True,
    )


def _words(html: str | None) -> int:
    return len(BeautifulSoup(html or "", "lxml").get_text(" ").split())


def _text(value: str | None) -> str:
    return BeautifulSoup(value or "", "lxml").get_text(" ", strip=True)
