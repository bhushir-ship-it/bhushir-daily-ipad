"""Newsletters from a mailbox: the subscriber's own emails, read over IMAP.

Each email is matched to a rule by its From address:

- mode "article": the whole email becomes one story (Bloomberg newsletters,
  paid Substack posts). Footers are cut at the rule's footer markers and links
  are removed, so nothing on the Kindle opens a browser.
- mode "index": the email lists headlines (WSJ "In Today's Paper"); each linked
  headline becomes a brief, with the text after it as the summary.

Emails matching no rule are ignored.
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import imaplib
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path

from bs4 import BeautifulSoup

from ..clean import clean_html, plain_summary
from ..config import Config, InboxConfig, InboxRule
from ..models import Article

log = logging.getLogger(__name__)

DEFAULT_FOOTERS = [
    "You received this message because", "You are receiving this", "Unsubscribe",
    "Follow Us", "More from Bloomberg", "Explore more newsletters", "Upgrade to paid",
    "Like\nComment\nRestack", "© 20", "Manage your email preferences",
]


# --------------------------------------------------------------------------
# Fetching


def fetch_messages(inbox: InboxConfig, since: datetime) -> list[EmailMessage]:
    if inbox.eml_dir:
        msgs = []
        for p in sorted(Path(inbox.eml_dir).glob("*.eml")):
            msgs.append(email.message_from_bytes(p.read_bytes(), policy=email.policy.default))
        return msgs
    user, password = os.environ.get(inbox.user_env), os.environ.get(inbox.password_env)
    if not user or not password:
        log.error("inbox: %s / %s not set in .env; skipping", inbox.user_env, inbox.password_env)
        return []
    msgs = []
    with imaplib.IMAP4_SSL(inbox.host, inbox.port) as imap:
        imap.login(user, password)
        imap.select(inbox.folder, readonly=True)  # read-only: never marks or deletes anything
        # IMAP SINCE is by date (no time); filter precisely below.
        day = (since - timedelta(days=1)).strftime("%d-%b-%Y")
        typ, data = imap.search(None, "SINCE", day)
        ids = data[0].split() if typ == "OK" else []
        for i in ids[-400:]:
            typ, parts = imap.fetch(i, "(BODY.PEEK[])")
            if typ == "OK" and parts and isinstance(parts[0], tuple):
                msgs.append(email.message_from_bytes(parts[0][1], policy=email.policy.default))
    log.info("inbox: %d message(s) since %s", len(msgs), day)
    return msgs


# --------------------------------------------------------------------------
# Parsing


def _html_body(msg: EmailMessage) -> str:
    part = msg.get_body(preferencelist=("html", "plain"))
    if part is None:
        return ""
    content = part.get_content()
    if part.get_content_type() == "text/plain":
        paras = [p.strip() for p in re.split(r"\n\s*\n", content) if p.strip()]
        content = "".join(f"<p>{_esc(p)}</p>" for p in paras)
    return content


def _esc(text: str) -> str:
    from html import escape
    return escape(text)


def _when(msg: EmailMessage) -> datetime | None:
    try:
        d = parsedate_to_datetime(msg["Date"])
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _rule_for(msg: EmailMessage, rules: list[InboxRule]) -> InboxRule | None:
    sender = parseaddr(msg.get("From", ""))[1].lower()
    # Forwarded mail: the original sender is often kept in these headers.
    originals = " ".join(str(msg.get(h, "")) for h in ("X-Original-Sender", "X-Forwarded-For", "Reply-To")).lower()
    for r in rules:
        if r.sender.lower() in sender or r.sender.lower() in originals:
            return r
    return None


def _subject(msg: EmailMessage) -> str:
    s = str(msg.get("Subject", "")).strip()
    return re.sub(r"^(fwd?|fw):\s*", "", s, flags=re.I)


def _cut_footer(html: str, markers: list[str]) -> str:
    """Drop everything from the first block that starts a footer."""
    soup = BeautifulSoup(html, "lxml")
    body = soup.body or soup
    for el in body.find_all(["p", "div", "td", "table", "span", "h2", "h3", "h4"]):
        text = el.get_text("\n", strip=True)
        if not text or len(text) > 400:
            continue
        if any(text.startswith(m) or (len(text) < 160 and m in text) for m in markers):
            # remove this element and everything after it in document order
            for nxt in list(el.find_all_next()):
                nxt.extract()
            el.extract()
            break
    return str(body)


def _strip_links(html: str) -> str:
    soup = BeautifulSoup(html, "lxml")
    for a in soup.find_all("a"):
        a.unwrap()
    return "".join(str(c) for c in (soup.body or soup).contents)


def _image_fetcher(msg: EmailMessage):
    """Images in a newsletter: inline parts (src="cid:...") or remote URLs."""
    from ..http import make_image_fetcher, session

    inline = {}
    for part in msg.walk():
        cid = part.get("Content-ID")
        if cid and part.get_content_maintype() == "image":
            inline[cid.strip("<>")] = part.get_payload(decode=True)
    remote = make_image_fetcher(session())

    def fetch(url: str) -> bytes | None:
        if url.startswith("cid:"):
            return inline.get(url[4:])
        return remote(url) if url.startswith("http") else None
    return fetch


PODCAST_WORDS = re.compile(r"\b(podcast|episode|listen now|listen to|listen on|tune in)\b", re.I)
AUDIO_LINKS = re.compile(r"(podcasts\.apple\.com|open\.spotify\.com/(episode|show)|\.mp3\b|omny\.fm|"
                         r"megaphone\.fm|art19\.com|simplecast|/podcasts?/)", re.I)


def is_podcast(subject: str, html: str) -> bool:
    """An email that is mainly a pointer to an audio episode: talk of listening
    or episodes (in the subject or the opening), audio links, and little text."""
    text = BeautifulSoup(html, "lxml").get_text(" ", strip=True)
    words = len(text.split())
    talky = bool(PODCAST_WORDS.search(subject) or PODCAST_WORDS.search(text[:600]))
    audio = bool(AUDIO_LINKS.search(html))
    return (talky and audio and words < 700) or (PODCAST_WORDS.search(subject) is not None and words < 350)


NOT_ARTICLE = re.compile(r"(account|newsletters?/?(\?|$)|subscribe|unsubscribe|login|signin|sign-in|"
                         r"preferences|privacy|terms|/help|mailto:|facebook|twitter|x\.com|linkedin|instagram)", re.I)


def original_link(html: str, domain: str) -> str | None:
    """The web version of a newsletter: the first link to the publisher's own
    site that isn't an account, sign-up or social link."""
    from urllib.parse import urlparse

    soup = BeautifulSoup(html, "lxml")
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        host = (urlparse(href).hostname or "").lower()
        if href.startswith("http") and (host == domain or host.endswith("." + domain)) and not NOT_ARTICLE.search(href):
            return href
    return None


def _sender_domain(msg: EmailMessage) -> str:
    host = parseaddr(msg.get("From", ""))[1].split("@")[-1].lower()
    return ".".join(host.split(".")[-2:])


def parse_article(msg: EmailMessage, rule: InboxRule, cfg: Config) -> Article | None:
    title = _subject(msg)
    full_html = _html_body(msg)
    if rule.skip_podcasts and is_podcast(title, full_html):
        log.info("inbox: skipping podcast email %r", title)
        return None
    raw = _cut_footer(full_html, rule.footer_markers or DEFAULT_FOOTERS)
    base = "https://mail.invalid/"
    # Text first (for scoring); images are fetched later, only if the story is printed.
    body = _strip_links(clean_html(raw, base, None, cfg.max_image_width)[0])
    if len(BeautifulSoup(body, "lxml").get_text(" ").split()) < 60:
        return None
    finalize = None
    if cfg.images:
        fetch = _image_fetcher(msg)

        def finalize(raw=raw):
            html, images = clean_html(raw, base, fetch, cfg.max_image_width)
            return _strip_links(html), images
    msgid = str(msg.get("Message-ID", "")) or title
    return Article(
        title=title,
        url="email:" + hashlib.sha1(msgid.encode()).hexdigest()[:16],
        source=rule.name,
        section=rule.section,
        html=body,
        published=_when(msg),
        summary=plain_summary(body),
        priority=rule.priority,
        auto_section=rule.auto_section,
        longform=rule.longform,
        finalize=finalize,
        label=rule.label,
        link=original_link(full_html, rule.link_domain or _sender_domain(msg)),
    )


HEADING_RE = re.compile(r"^[A-Z][A-Z .,&'’/-]{1,40}$")
HEADING_SKIP = {"LEAVE THIS BOX EMPTY", "ADVERTISEMENT"}


def _heading(text: str) -> str | None:
    """Short ALL-CAPS lines between links are the paper's own sections."""
    t = re.sub(r"\s+", " ", text).strip()
    if t.upper().startswith("IN TODAY'S PAPER") or t.upper().startswith("IN TODAY’S PAPER"):
        t = re.sub(r"(?i)^in today.s paper\s*", "", t)
    if not t or t in HEADING_SKIP or not HEADING_RE.match(t) or sum(c.isalpha() for c in t) < 2:
        return None
    return "U.S." if t == "U.S." else t.title()


def parse_index(msg: EmailMessage, rule: InboxRule) -> list[Article]:
    """Each matching headline link becomes a brief; the text after it is the
    summary, and the nearest heading above it (e.g. "BUSINESS & FINANCE") its category."""
    from bs4 import NavigableString

    soup = BeautifulSoup(_html_body(msg), "lxml")
    pat = re.compile(rule.link_pattern) if rule.link_pattern else None
    out, seen = [], set()
    category = None
    for node in soup.descendants:
        if isinstance(node, NavigableString):
            if node.find_parent("a") is None:
                h = _heading(str(node))
                if h:
                    category = h
            continue
        if getattr(node, "name", None) != "a" or not node.get("href"):
            continue
        a = node
        href = a["href"].split("?")[0]
        title = a.get_text(" ", strip=True)
        if (pat and not pat.search(a["href"])) or len(title.split()) < 3 or href in seen:
            continue
        seen.add(href)
        # Summary: text that follows the link in the same block, e.g. " - Legal firms remain ... A1"
        tail = ""
        for sib in a.next_siblings:
            if hasattr(sib, "name") and sib.name == "a":
                break
            t = sib.get_text(" ", strip=True) if hasattr(sib, "get_text") else str(sib).strip()
            tail += " " + t
        tail = re.sub(r"\s+", " ", tail).strip(" -–—")
        tail = re.sub(r"\s*\b[A-Z]\d{1,2}\s*$", "", tail)  # drop page numbers like "A1", "B10"
        out.append(Article(
            title=title, url=href, source=rule.name, section=rule.section,
            html=f"<p>{_esc(tail)}</p>" if tail else "", summary=tail,
            published=_when(msg), priority=rule.priority, category=category,
            auto_section=rule.auto_section, brief_only=True,
        ))
    return out


def fetch_inbox(cfg: Config, since: datetime, seen: set[str]) -> list[Article]:
    inbox = cfg.inbox
    window = datetime.now(timezone.utc) - timedelta(hours=inbox.lookback_hours)
    try:
        msgs = fetch_messages(inbox, window)
    except (imaplib.IMAP4.error, OSError) as e:
        log.error("inbox: could not read %s: %s", inbox.host, e)
        return []
    articles: list[Article] = []
    for msg in msgs:
        rule = _rule_for(msg, inbox.rules)
        if not rule:
            continue
        when = _when(msg)
        if when and when < window and not inbox.eml_dir:
            continue
        subject = _subject(msg)
        if rule.only_subjects and not any(re.search(p, subject, re.I) for p in rule.only_subjects):
            continue
        if any(re.search(p, subject, re.I) for p in rule.skip_subjects):
            continue
        if rule.mode == "index":
            items = parse_index(msg, rule)
        else:
            a = parse_article(msg, rule, cfg)
            items = [a] if a else []
        articles += [a for a in items if a.url not in seen]
    counts = {}
    for a in articles:
        counts[a.source] = counts.get(a.source, 0) + 1
    log.info("inbox: %s", ", ".join(f"{k} {v}" for k, v in counts.items()) or "nothing matched")
    return articles
