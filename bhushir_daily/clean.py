"""HTML cleanup and image handling for e-ink.

Feed HTML is messy: tracking pixels, share buttons, subscribe widgets, inline
styles, iframes. Kindle's EPUB converter is also picky, so we reduce every
article to a small whitelist of tags and re-encode images as small grayscale
JPEGs embedded in the book.
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
from typing import Callable
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Comment, Tag
from PIL import Image as PILImage

from .models import Image

log = logging.getLogger(__name__)

ImageFetcher = Callable[[str], bytes | None]

ALLOWED_TAGS = {
    "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6",
    "a", "b", "strong", "i", "em", "u", "s", "sub", "sup", "small", "mark",
    "blockquote", "q", "cite", "code", "pre", "kbd",
    "ul", "ol", "li", "dl", "dt", "dd",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td", "caption",
    "figure", "figcaption", "img", "span", "div",
}
DROP_WITH_CONTENT = {
    "script", "style", "noscript", "iframe", "form", "button", "input", "select",
    "textarea", "svg", "video", "audio", "object", "embed", "nav", "footer", "aside",
    "header", "source",
}
ALLOWED_ATTRS = {"a": {"href"}, "img": {"src", "alt"}, "td": {"colspan", "rowspan"},
                 "th": {"colspan", "rowspan"}}

# Substack and newsletter cruft identified by class names.
JUNK_CLASS_RE = re.compile(
    r"subscribe|subscription|share|social|button|footer|paywall|signup|sign-up|"
    r"newsletter-form|comments?|like-button|post-ufi|calibre_navbar|calibre_feed_description|"
    r"image-link-expand|advert|promo",
    re.I,
)
JUNK_TEXT_RE = re.compile(
    r"^(subscribe now|share|leave a comment|upgrade to paid|forward this email|"
    r"view in browser|read in app|this was downloaded by calibre.*)$",
    re.I,
)


# Short promo paragraphs at the end of news stories ("Sign up for the Next Africa
# newsletter...", "Want more Bloomberg Opinion? OPIN <GO>"). Only paragraphs under
# PROMO_MAX_WORDS are tested, so a story *about* subscriptions isn't touched.
PROMO_RE = re.compile(
    r"\bsign up (?:for|here|to)\b|\bsubscribe (?:to|here|now)\b|<GO>|\bnewsletter\b.*\b(?:here|inbox)\b|"
    r"\blisten (?:on|to) .*\b(?:podcast|spotify|apple)|\bwatch .* on youtube\b|"
    r"\bfollow (?:us|bloomberg|him|her) on\b|\bclick here\b|\bread more:|\bmore from bloomberg\b|"
    r"\bget (?:the|our) .*newsletter\b",
    re.I,
)
PROMO_MAX_WORDS = 45


# Edition-wide settings, set once per run from config (see configure()).
SETTINGS = {"color": False, "quality": 70, "links": True}


def configure(color_images: bool, links: bool) -> None:
    """color_images: keep photos in colour at higher quality (iPad).
    links: keep links to other websites (False = distraction-free: no browser)."""
    SETTINGS.update(color=color_images, quality=82 if color_images else 70, links=links)


def clean_html(
    html: str,
    base_url: str,
    fetch_image: ImageFetcher | None,
    max_image_width: int = 800,
) -> tuple[str, list[Image]]:
    """Return (clean_html, images). Images are only embedded if fetch_image is given."""
    soup = BeautifulSoup(html or "", "lxml")
    body = soup.body or soup

    for c in body.find_all(string=lambda s: isinstance(s, Comment)):
        c.extract()
    for tag in body.find_all(list(DROP_WITH_CONTENT)):
        tag.decompose()
    for tag in body.find_all(True):
        if tag.decomposed:
            continue
        classes = " ".join(tag.get("class") or []) + " " + (tag.get("id") or "")
        if classes.strip() and JUNK_CLASS_RE.search(classes) and tag.name not in ("p", "img"):
            tag.decompose()
    for tag in body.find_all(["p", "a", "div", "span"]):
        if not tag.decomposed and JUNK_TEXT_RE.match(tag.get_text(" ", strip=True)):
            tag.decompose()

    for p in body.find_all(["p", "li", "div"]):
        if p.decomposed or p.find(["p", "div"]):
            continue
        text = p.get_text(" ", strip=True)
        if text and len(text.split()) <= PROMO_MAX_WORDS and PROMO_RE.search(text):
            p.decompose()

    images: list[Image] = []
    seen: dict[str, Image] = {}
    for img in body.find_all("img"):
        src = img.get("src") or img.get("data-src") or ""
        if not src or src.startswith("data:") or _looks_like_tracker(img):
            img.decompose()
            continue
        if fetch_image is None:
            img.decompose()
            continue
        absolute = urljoin(base_url, src)
        converted = seen.get(absolute)
        if converted is None:
            data = fetch_image(absolute)
            converted = to_reader_jpeg(data, max_image_width) if data else None
            if converted is None:
                img.decompose()
                continue
            name = "images/" + hashlib.sha1(absolute.encode()).hexdigest()[:16] + ".jpg"
            converted = Image(file_name=name, data=converted)
            seen[absolute] = converted
            images.append(converted)
        img.attrs = {"src": converted.file_name, "alt": img.get("alt", "")}

    for tag in body.find_all(True):
        if tag.name not in ALLOWED_TAGS:
            tag.unwrap()
            continue
        allowed = ALLOWED_ATTRS.get(tag.name, set())
        tag.attrs = {k: v for k, v in tag.attrs.items() if k in allowed}
        if tag.name == "a" and not SETTINGS["links"]:
            tag.unwrap()  # distraction-free: no links out to the web
            continue
        if tag.name == "a" and "href" in tag.attrs:
            href = tag["href"]
            if href.startswith(("javascript:", "#")) or not href:
                tag.unwrap()
            else:
                tag["href"] = urljoin(base_url, href)

    _drop_empty(body)
    inner = "".join(str(c) for c in body.contents)
    return inner.strip(), images


def _looks_like_tracker(img: Tag) -> bool:
    w, h = img.get("width"), img.get("height")
    try:
        if w is not None and h is not None and int(w) <= 3 and int(h) <= 3:
            return True
    except ValueError:
        pass
    src = (img.get("src") or "").lower()
    return any(k in src for k in ("pixel", "tracking", "/open?", "beacon", "spacer.gif"))


def _drop_empty(body: Tag) -> None:
    changed = True
    while changed:
        changed = False
        for tag in body.find_all(["p", "div", "span", "li", "figure", "blockquote", "a", "strong", "em"]):
            if tag.find("img") or tag.get_text(strip=True):
                continue
            tag.decompose()
            changed = True


def to_reader_jpeg(data: bytes, max_width: int) -> bytes | None:
    """Downscale and JPEG-encode (grayscale for e-ink, colour for tablets).
    Returns None for tiny or broken images."""
    try:
        im = PILImage.open(io.BytesIO(data))
        im.load()
    except Exception:  # noqa: BLE001 - any decode failure just drops the image
        return None
    if im.width < 60 or im.height < 60:
        return None  # icons, avatars, spacers
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = PILImage.new("RGBA", im.size, "white")
        im = PILImage.alpha_composite(bg, im)
    im = im.convert("RGB" if SETTINGS["color"] else "L")
    if im.width > max_width:
        im = im.resize((max_width, round(im.height * max_width / im.width)), PILImage.LANCZOS)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=SETTINGS["quality"], optimize=True, progressive=False)
    return out.getvalue()


def plain_summary(html: str, limit: int = 220) -> str:
    """First ~220 characters of the story's paragraphs (skips captions and credits)."""
    soup = BeautifulSoup(html or "", "lxml")
    for t in soup.find_all(["figure", "figcaption", "img", "table", "h1", "h2", "h3"]):
        t.decompose()
    paras = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
    paras = [p for p in paras if len(p.split()) > 6]
    text = " ".join(paras) if paras else soup.get_text(" ", strip=True)
    text = re.sub(r"\s+", " ", text)
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(",.;:") + "..."


to_eink_jpeg = to_reader_jpeg  # old name, kept for callers and tests
