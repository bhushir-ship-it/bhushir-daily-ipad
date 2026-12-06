"""Typeset the day's articles into a newspaper-style EPUB."""

from __future__ import annotations

import io
import logging
import uuid
from collections import OrderedDict
from datetime import datetime
from importlib import resources
from pathlib import Path

from ebooklib import epub
from jinja2 import Environment, FunctionLoader, select_autoescape
from PIL import Image as PILImage, ImageDraw, ImageFont, features

from .config import Config
from .models import Article, Image

log = logging.getLogger(__name__)


def _template(name: str) -> str:
    return resources.files("bhushir_daily").joinpath("templates", name).read_text("utf-8")


_env = Environment(loader=FunctionLoader(_template), autoescape=select_autoescape(["xhtml", "html"]))


ACCENTS = ["#1f4e8c", "#0f766e", "#6d28d9", "#b45309", "#b91c1c", "#334155", "#0e7490", "#7c2d12"]
LONG_READ_ACCENT = "#9d174d"


def accent_for(cfg: Config):
    """Section -> accent colour for the colour theme ('' for e-ink)."""
    if cfg.theme != "color":
        return lambda section: ""
    colors = {s: ACCENTS[i % len(ACCENTS)] for i, s in enumerate(cfg.section_order)}
    colors[cfg.long_read_section] = LONG_READ_ACCENT
    return lambda section: colors.get(section, ACCENTS[-3])


def group_by_section(articles: list[Article], order: list[str]) -> "OrderedDict[str, list[Article]]":
    groups: OrderedDict[str, list[Article]] = OrderedDict()
    for name in order:
        groups[name] = []
    for a in articles:
        groups.setdefault(a.section, []).append(a)
    return OrderedDict((k, v) for k, v in groups.items() if v)


def build_epub(articles: list[Article], cfg: Config, now: datetime, edition: int, out_path: Path,
               briefs: list[Article] | None = None, markets_html: str = "",
               markets_images: list[Image] | None = None, total_minutes: float | None = None) -> Path:
    """articles: printed in full (the long read included, in its own section).
    briefs: shown as headline + summary on the In Brief page.
    markets_html: the markets page body (see markets.render)."""
    briefs = briefs or []
    by_source = cfg.layout == "by_source"
    order = list(cfg.section_order) + [cfg.long_read_section]
    sections = group_by_section(articles, order)
    # by_source: headline-only items (e.g. WSJ's index) stay in their provider's
    # section as a headlines page, instead of a shared "In Brief" page.
    brief_groups = group_by_section(briefs, order) if by_source else {}
    section_names = [n for n in dict.fromkeys(list(order) + list(sections) + list(brief_groups))
                     if n in sections or n in brief_groups]
    headline_hrefs = {name: f"h{i:02d}.xhtml" for i, name in enumerate(brief_groups)}
    ordered = [a for group in sections.values() for a in group]
    hrefs = {id(a): f"a{i:03d}.xhtml" for i, a in enumerate(ordered)}

    date_long = now.strftime("%A, %B %-d, %Y")
    date_short = now.strftime("%b %-d, %Y")
    book_title = f"{now:%a} {now.day} {now:%b} {now.year} · {cfg.title}"  # date first: list view shows it
    sources = {a.source for a in ordered + briefs}
    if total_minutes is None:
        total_minutes = sum(a.minutes for a in ordered)

    book = epub.EpubBook()
    book.set_identifier(f"urn:uuid:{uuid.uuid4()}")
    book.set_title(book_title)
    book.set_language("en")
    book.add_author(cfg.title)
    book.add_metadata("DC", "publisher", cfg.title)
    book.add_metadata("DC", "date", now.date().isoformat())
    book.add_metadata("DC", "description", f"{len(ordered)} stories from {len(sources)} sources")

    css_text = _template("style.css")
    if cfg.theme == "color":
        css_text += "\n" + _template("style-color.css")
    css = epub.EpubItem(uid="style", file_name="style/paper.css", media_type="text/css",
                        content=css_text.encode())
    _env.globals["accent"] = accent_for(cfg)
    _env.globals["theme"] = cfg.theme
    book.add_item(css)
    for font in FONT_FILES:
        book.add_item(epub.EpubItem(uid=f"font-{font.stem}", file_name=f"fonts/{font.name}",
                                    media_type="font/ttf", content=font.read_bytes()))

    news = [a for a in ordered if a.section != cfg.long_read_section]
    long_reads = [a for a in ordered if a.section == cfg.long_read_section]
    lead = max(news, key=lambda a: a.score) if news else (ordered[0] if ordered else None)
    cover_list = ([lead] if lead else []) + [a for a in ordered if a is not lead]
    if by_source:
        lead = None  # the front page follows the provider order; no separate lead story
    book.set_cover("images/cover.jpg", render_cover(cfg, now, edition, cover_list), create_page=False)

    added_images: set[str] = set()

    def add_images(images) -> None:
        for img in images or []:
            if img.file_name not in added_images:
                added_images.add(img.file_name)
                book.add_item(epub.EpubItem(uid=f"img{len(added_images)}", file_name=img.file_name,
                                            media_type=img.media_type, content=img.data))

    # Front page
    front_sections = []
    for name in section_names:
        items = [{"article": a, "href": hrefs[id(a)]} for a in sections.get(name, []) if a is not lead]
        heads = brief_groups.get(name, [])
        if items or heads:
            front_sections.append({"name": name, "entries": items, "headlines": heads[:5],
                                   "headline_count": len(heads), "headlines_href": headline_hrefs.get(name)})
    front_html = _env.get_template("front.xhtml").render(
        title=cfg.title,
        tagline=cfg.tagline,
        date_long=date_long,
        weekday=f"{now:%A}",
        day=now.day,
        month_year=f"{now:%B} {now.year}",
        edition=edition,
        article_count=len(ordered) + len(briefs),
        total_minutes=round(total_minutes),
        lead=lead,
        lead_href=hrefs[id(lead)] if lead else "",
        sections=front_sections,
        has_markets=bool(markets_html),
        briefs=[] if by_source else briefs,
        compiled_at=now.strftime("%-I:%M %p %Z").strip(),
        source_count=len(sources),
    )
    front = epub.EpubHtml(title="Front Page", file_name="front.xhtml", lang="en")
    front.content = _page(cfg.title, front_html)
    front.add_item(css)
    book.add_item(front)
    spine: list = [front]
    toc: list = [epub.Link("front.xhtml", "Front Page", "front")]

    # Markets
    if markets_html:
        page = epub.EpubHtml(title="Markets", file_name="markets.xhtml", lang="en")
        page.content = _page("Markets", _env.get_template("markets.xhtml").render(
            paper_title=cfg.title, date_short=date_short, body=markets_html))
        page.add_item(css)
        book.add_item(page)
        add_images(markets_images)
        spine.append(page)
        toc.append(epub.Link("markets.xhtml", "Markets", "markets"))

    # Articles
    first_after = "briefs.xhtml" if briefs and not by_source else None
    pages: list[epub.EpubHtml] = []
    for i, a in enumerate(ordered):
        nxt = ordered[i + 1] if i + 1 < len(ordered) else None
        html = _env.get_template("article.xhtml").render(
            article=a,
            body=a.html,
            paper_title=cfg.title,
            date_short=date_short,
            show_links=cfg.links or cfg.source_links,
            published=a.published.astimezone(now.tzinfo).strftime("%b %-d, %-I:%M %p") if a.published else None,
            next_href=hrefs[id(nxt)] if nxt else first_after,
            next_title=nxt.title if nxt else ("In Brief" if first_after else None),
        )
        page = epub.EpubHtml(title=a.title, file_name=hrefs[id(a)], lang="en")
        page.content = _page(a.title, html)
        page.add_item(css)
        book.add_item(page)
        pages.append(page)
        add_images(a.images)
    page_by_id = {id(a): p for a, p in zip(ordered, pages)}
    if not by_source:
        spine += pages
        for name, group in sections.items():
            toc.append((epub.Section(name, href=hrefs[id(group[0])]),
                        [epub.Link(page_by_id[id(a)].file_name, a.title, f"l{id(a)}") for a in group]))
    else:
        for name in section_names:
            links = []
            heads = brief_groups.get(name, [])
            if heads:
                cats: dict[str, list[Article]] = {}
                for a in heads:
                    cats.setdefault(a.category or "", []).append(a)
                hp = epub.EpubHtml(title=f"{name}: headlines", file_name=headline_hrefs[name], lang="en")
                hp.content = _page(name, _env.get_template("headlines.xhtml").render(
                    paper_title=cfg.title, date_short=date_short, section=name, groups=cats,
                    count=len(heads), show_links=cfg.links or cfg.source_links))
                hp.add_item(css)
                book.add_item(hp)
                spine.append(hp)
                links.append(epub.Link(headline_hrefs[name], f"Today's headlines ({len(heads)})", f"h{name}"))
            for a in sections.get(name, []):
                spine.append(page_by_id[id(a)])
                links.append(epub.Link(page_by_id[id(a)].file_name, a.title, f"l{id(a)}"))
            first = headline_hrefs.get(name) or hrefs[id(sections[name][0])]
            toc.append((epub.Section(name, href=first), links))

    # In brief. Briefs with a real body get their full text on pages at the
    # back, so tapping a headline stays in the paper instead of opening the
    # Kindle web browser. Headline-only briefs (teasers, link posts) aren't links.
    if briefs and not by_source:
        full_briefs = [a for a in briefs if a.word_count >= cfg.budget.min_article_words]
        brief_hrefs = {id(a): f"b{i:03d}.xhtml" for i, a in enumerate(full_briefs)}
        entries = [{"article": a, "href": brief_hrefs.get(id(a))} for a in briefs]
        page = epub.EpubHtml(title="In Brief", file_name="briefs.xhtml", lang="en")
        page.content = _page("In Brief", _env.get_template("briefs.xhtml").render(
            paper_title=cfg.title, date_short=date_short, entries=entries))
        page.add_item(css)
        book.add_item(page)
        spine.append(page)
        brief_links = []
        for i, a in enumerate(full_briefs):
            nxt = full_briefs[i + 1] if i + 1 < len(full_briefs) else None
            html = _env.get_template("article.xhtml").render(
                article=a,
                body=a.html,
                paper_title=cfg.title,
                date_short=date_short,
                show_links=cfg.links or cfg.source_links,
                published=a.published.astimezone(now.tzinfo).strftime("%b %-d, %-I:%M %p") if a.published else None,
                next_href=brief_hrefs[id(nxt)] if nxt else None,
                next_title=nxt.title if nxt else None,
                back_href="briefs.xhtml",
                back_title="In Brief",
            )
            bp = epub.EpubHtml(title=a.title, file_name=brief_hrefs[id(a)], lang="en")
            bp.content = _page(a.title, html)
            bp.add_item(css)
            book.add_item(bp)
            spine.append(bp)
            add_images(a.images)
            brief_links.append(epub.Link(brief_hrefs[id(a)], a.title, f"b{id(a)}"))
        if brief_links:
            toc.append((epub.Section("In Brief", href="briefs.xhtml"), brief_links))
        else:
            toc.append(epub.Link("briefs.xhtml", "In Brief", "briefs"))

    book.toc = toc
    book.add_item(epub.EpubNcx())
    nav = epub.EpubNav()
    book.add_item(nav)
    book.spine = [spine[0], nav, *spine[1:]]
    book.guide = [{"type": "text", "href": "front.xhtml", "title": "Front Page"}]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    epub.write_epub(str(out_path), book)
    log.info("wrote %s (%.1f KB)", out_path, out_path.stat().st_size / 1024)
    return out_path


def _page(title: str, inner: str) -> str:
    from html import escape

    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        f"<head><title>{escape(title)}</title>"
        '<link rel="stylesheet" type="text/css" href="style/paper.css"/></head>'
        f"<body>{inner}</body></html>"
    )


# ---------------------------------------------------------------------------
# Cover: what you see in the Kindle library grid.

FONT_DIR = Path(__file__).parent / "fonts"
FONT_FILES = sorted(FONT_DIR.glob("*.ttf"))

SERIF_CANDIDATES = [
    str(FONT_DIR / "CormorantGaramond-Bold.ttf"),
    "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
    "/Library/Fonts/Georgia Bold.ttf",
    "C:/Windows/Fonts/georgiab.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSerif-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSerif-Bold.ttf",
]
SERIF_REGULAR_CANDIDATES = [
    str(FONT_DIR / "CormorantGaramond-SemiBoldItalic.ttf"),
    "/System/Library/Fonts/Supplemental/Georgia.ttf",
    "/Library/Fonts/Georgia.ttf",
    "C:/Windows/Fonts/georgia.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
    "/usr/share/fonts/dejavu/DejaVuSerif.ttf",
    "/usr/share/fonts/TTF/DejaVuSerif.ttf",
]


def _font(candidates: list[str], size: int):
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size=size)


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, width: int, max_lines: int) -> list[str]:
    words, lines, line = text.split(), [], ""
    for w in words:
        trial = f"{line} {w}".strip()
        if draw.textlength(trial, font=font) <= width:
            line = trial
        else:
            if line:
                lines.append(line)
            line = w
        if len(lines) == max_lines:
            break
    if line and len(lines) < max_lines:
        lines.append(line)
    if len(lines) == max_lines and " ".join(lines) != " ".join(words):
        lines[-1] = lines[-1].rstrip(",.;:") + "..."
    return lines


def _cover_font(size: int):
    for path in SERIF_CANDIDATES:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size, layout_engine=ImageFont.Layout.RAQM)
            except (OSError, KeyError):
                return ImageFont.truetype(path, size)
    return ImageFont.load_default(size=size)


def _fit(d: ImageDraw.ImageDraw, text: str, size: int, max_w: int, features):
    while size > 40 and d.textlength(text, font=_cover_font(size), features=features) > max_w:
        size -= 6
    return _cover_font(size)


def render_cover(cfg: Config, now: datetime, edition: int, articles: list[Article]) -> bytes:
    """Date-first cover: in the library grid the thumbnail is all you see, so the
    day and month fill it. The colour theme adds a navy band and navy numerals."""
    W, H, M = 1264, 1680, 56
    color = cfg.theme == "color"
    ink, accent, white = ((20, 20, 20), (31, 78, 140), (255, 255, 255)) if color else (0, 0, 0)
    im = PILImage.new("RGB" if color else "L", (W, H), white if color else 255)
    d = ImageDraw.Draw(im)
    lnum = ["lnum"] if features.check("raqm") else None

    band_h = 230 if color else 0
    if color:
        d.rectangle([0, 0, W, band_h], fill=accent)
        wd = now.strftime("%A").upper()
        f = _cover_font(120)
        b = d.textbbox((0, 0), wd, font=f, features=lnum)
        d.text(((W - (b[2] - b[0])) / 2 - b[0], (band_h - (b[3] - b[1])) / 2 - b[1]), wd, font=f,
               fill=white, features=lnum)
        items = [
            (str(now.day), _fit(d, str(now.day), 1150, W - 2 * M, lnum), accent, 0),
            (f"{now:%B} {now.year}", _fit(d, f"{now:%B} {now.year}", 210, W - 2 * M, lnum), ink, 0),
            (cfg.title, _fit(d, cfg.title, 170, W - 2 * M, lnum), accent, 1),
        ]
        top = band_h + 60
    else:
        items = [
            (now.strftime("%A").upper(), _cover_font(110), 0, 0),
            (str(now.day), _fit(d, str(now.day), 1150, W - 2 * M, lnum), 0, 0),
            (f"{now:%B} {now.year}", _fit(d, f"{now:%B} {now.year}", 210, W - 2 * M, lnum), 0, 0),
            (cfg.title, _fit(d, cfg.title, 170, W - 2 * M, lnum), 0, 1),
        ]
        d.rectangle([M, M, W - M, M + 12], fill=0)
        top = M + 12 + 46
    boxes = [d.textbbox((0, 0), t, font=f, features=lnum) for t, f, _, _ in items]
    heights = [b[3] - b[1] for b in boxes]
    bottom = H - M - 12 - 46
    rule_gap = 48
    gap = ((bottom - top) - sum(heights) - 2 * rule_gap) / max(1, len(items) - 1)
    y = top
    for i, ((text, font, fill, rule), box, h) in enumerate(zip(items, boxes, heights)):
        if rule:
            d.rectangle([M, y + rule_gap - 3, W - M, y + rule_gap + 3], fill=accent if color else 0)
            y += 2 * rule_gap
        d.text(((W - (box[2] - box[0])) / 2 - box[0], y - box[1]), text, font=font, fill=fill,
               features=lnum)
        y += h + (gap if i < len(items) - 2 else 0)
    d.rectangle([M, H - M - 12, W - M, H - M], fill=accent if color else 0)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=90)
    return out.getvalue()
