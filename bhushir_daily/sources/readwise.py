"""Readwise Reader: articles you saved, with the full text Reader captured.

You save an article to Reader while reading it logged in (browser extension,
or Share > Reader on iPad/iPhone). Reader keeps the page as you saw it. Each
morning the paper lists what you saved recently through Reader's official API
(GET /api/v3/list/ with withHtmlContent=true), authenticated with your personal
access token from https://readwise.io/access_token. Nothing logs in to the
publishers' websites.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import requests

from ..clean import clean_html, plain_summary
from ..config import Config, ReadwiseConfig
from ..http import make_image_fetcher, session
from ..models import Article

log = logging.getLogger(__name__)

API = "https://readwise.io/api/v3/list/"


def _when(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def section_for(url: str, rw: ReadwiseConfig) -> str:
    host = (urlparse(url).hostname or "").lower()
    for site, section in rw.sections.items():
        site = site.lower()
        if host == site or host.endswith("." + site):
            return section
    return rw.default_section


def list_documents(token: str, since: datetime, s: requests.Session | None = None) -> list[dict]:
    """All documents updated since `since`, following pagination. Honours rate limits."""
    s = s or session()
    params = {"updatedAfter": since.isoformat(), "withHtmlContent": "true"}
    docs: list[dict] = []
    for _ in range(20):  # page cap: plenty for a day's saves
        r = s.get(API, params=params, headers={"Authorization": f"Token {token}"}, timeout=60)
        if r.status_code == 429:
            time.sleep(min(int(r.headers.get("Retry-After", "30")), 90))
            continue
        if r.status_code in (401, 403):
            raise PermissionError("Readwise rejected the token; get a new one at readwise.io/access_token")
        r.raise_for_status()
        data = r.json()
        docs += data.get("results") or []
        cursor = data.get("nextPageCursor")
        if not cursor:
            break
        params["pageCursor"] = cursor
    return docs


def fetch_readwise(cfg: Config, seen: set[str]) -> list[Article]:
    rw = cfg.readwise
    token = os.environ.get(rw.token_env)
    if not token:
        log.error("readwise: %s is not set in .env; skipping", rw.token_env)
        return []
    window = datetime.now(timezone.utc) - timedelta(hours=rw.lookback_hours)
    s = session()
    try:
        docs = list_documents(token, window, s)
    except (requests.RequestException, PermissionError) as e:
        log.error("readwise: %s", e)
        return []
    fetch_image = make_image_fetcher(s) if cfg.images else None
    articles: list[Article] = []
    for d in docs:
        if d.get("parent_id"):  # highlights and notes are children of a document
            continue
        if rw.categories and d.get("category") not in rw.categories:
            continue
        if rw.locations and d.get("location") not in rw.locations:
            continue
        saved = _when(d.get("saved_at")) or _when(d.get("created_at"))
        if saved and saved < window:
            continue
        url = d.get("source_url") or d.get("url") or ""
        if not url or url in seen:
            continue
        raw = d.get("html_content") or ""
        body, _ = clean_html(raw, url, None, cfg.max_image_width)
        if not body:
            log.info("readwise: no text for %s (still being processed by Reader?)", url)
            continue
        finalize = None
        if fetch_image is not None:
            finalize = lambda raw=raw, url=url: clean_html(raw, url, fetch_image, cfg.max_image_width)
        site = d.get("site_name") or (urlparse(url).hostname or "").removeprefix("www.")
        section = section_for(url, rw)
        articles.append(Article(
            title=d.get("title") or "(untitled)",
            url=url,
            source=section if section != rw.default_section else site,
            section=section,
            html=body,
            author=d.get("author"),
            published=_when(d.get("published_date")) or saved,
            summary=d.get("summary") or plain_summary(body),
            priority=rw.priority,
            finalize=finalize,
        ))
    log.info("readwise: %d saved article(s)", len(articles))
    return articles
