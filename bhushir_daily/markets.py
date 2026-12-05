"""Markets page: holdings and benchmarks with last close, day, 1-month and 3-month moves.

Prices come from Yahoo Finance's public chart endpoint (no account or key).
Symbols use Yahoo's format: AMZN, ^GSPC, ^NSEI, ^TASI.SR, BZ=F, INR=X.

At 6:30 in Dubai the US, Gulf and Indian markets are all closed, so the page
shows each market's last close. Yahoo throttles bursts, so symbols are fetched
one at a time with retries. The last good quote for every symbol is cached; if
a fetch fails, the cached quote is shown with its date instead of a blank row.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

import requests

from .config import MarketsConfig
from .http import USER_AGENT
from .models import Image

log = logging.getLogger(__name__)

HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
RETRY_WAITS = (4, 12, 30)
GIVE_UP_AFTER = 3  # consecutive failed symbols before switching to saved prices


@dataclass
class Quote:
    symbol: str
    name: str
    currency: str
    last: float
    day_pct: float | None
    month_pct: float | None
    three_month_pct: float | None
    as_of: str  # ISO date of the last close
    stale: bool = False
    ticker: str = ""  # short display ticker; defaults to the symbol without "^"
    history: list[float] | None = None  # daily closes, oldest first (for charts)

    @classmethod
    def from_cache(cls, d: dict) -> "Quote":
        """Build from a cached dict, ignoring fields from older versions."""
        known = cls.__dataclass_fields__
        data = {k: v for k, v in d.items() if k in known}
        for k in ("day_pct", "month_pct", "three_month_pct"):
            data.setdefault(k, None)
        data.pop("ticker", None)
        data.pop("history", None)
        return cls(**data)


def parse_chart(symbol: str, data: dict) -> Quote | None:
    """Turn a v8/finance/chart response (range=1y, interval=1d) into a Quote."""
    try:
        res = data["chart"]["result"][0]
    except (KeyError, IndexError, TypeError):
        return None
    meta = res.get("meta", {})
    stamps = res.get("timestamp") or []
    closes = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    points = [(t, c) for t, c in zip(stamps, closes) if c is not None]
    if not points:
        return None
    t_last, last = points[-1]
    last_day = datetime.fromtimestamp(t_last, timezone.utc)

    def pct(base):
        return None if not base else (last / base - 1) * 100

    prev = points[-2][1] if len(points) >= 2 else None

    def close_on_or_before(days: int) -> float | None:
        cutoff = last_day - timedelta(days=days)
        return next((c for t, c in reversed(points)
                     if datetime.fromtimestamp(t, timezone.utc) <= cutoff), None)

    return Quote(
        symbol=symbol,
        name=meta.get("shortName") or meta.get("longName") or symbol,
        currency=meta.get("currency") or "",
        last=last,
        day_pct=pct(prev),
        month_pct=pct(close_on_or_before(30)),
        three_month_pct=pct(close_on_or_before(91)),
        as_of=last_day.date().isoformat(),
    )


def fetch_quote(s: requests.Session, symbol: str) -> Quote | None:
    for attempt, wait in enumerate((0, *RETRY_WAITS)):
        if wait:
            time.sleep(wait)
        host = HOSTS[attempt % len(HOSTS)]
        try:
            r = s.get(f"https://{host}/v8/finance/chart/{requests.utils.quote(symbol)}",
                      params={"range": "1y", "interval": "1d"}, timeout=20)
        except requests.RequestException as e:
            log.debug("%s: %s", symbol, e)
            continue
        if r.status_code == 429 or r.status_code >= 500:
            continue
        if r.status_code != 200:
            log.warning("markets: %s not found (HTTP %s); check the symbol on finance.yahoo.com",
                        symbol, r.status_code)
            return None
        return parse_chart(symbol, r.json())
    log.warning("markets: %s throttled or unreachable", symbol)
    return None


def fetch_all(cfg: MarketsConfig) -> dict[str, list[Quote]]:
    if cfg.source == "sheet":
        if not cfg.sheet_csv_url:
            log.error("markets: source is 'sheet' but sheet_csv_url is empty")
            return {}
        return fetch_sheet(cfg)
    cache = _load_cache(cfg.cache_file)
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
    out: dict[str, list[Quote]] = {}
    fresh = 0
    failures_in_a_row = 0
    for group, symbols in cfg.groups.items():
        rows = []
        for sym in symbols:
            q = None
            if failures_in_a_row < GIVE_UP_AFTER:
                q = fetch_quote(s, sym)
                time.sleep(0.8)
                failures_in_a_row = 0 if q else failures_in_a_row + 1
                if failures_in_a_row == GIVE_UP_AFTER:
                    log.warning("markets: Yahoo isn't answering; using saved prices for the rest")
            if q:
                fresh += 1
                cache[sym] = asdict(q)
            elif sym in cache:
                q = Quote.from_cache({**cache[sym], "stale": True})
            if q:
                q.name = cfg.labels.get(sym, q.name)
                q.ticker = cfg.tickers.get(sym, "")
                rows.append(q)
        out[group] = rows
    _save_cache(cfg.cache_file, cache)
    log.info("markets: %d fresh quote(s)", fresh)
    return out


def parse_sheet_csv(text: str) -> dict[str, list[Quote]]:
    """Rows from the published Google Sheet: Group, Ticker, Name, Symbol, Last, Day %, 1M %, 3M %.

    Rows whose price is empty (a symbol Google doesn't know) are skipped.
    """
    import csv
    import io

    def num(v):
        v = (v or "").strip().replace(",", "")
        try:
            return float(v)
        except ValueError:
            return None

    groups: dict[str, list[Quote]] = {}
    today = datetime.now(timezone.utc).date().isoformat()
    for row in csv.DictReader(io.StringIO(text)):
        last = num(row.get("Last"))
        if last is None:
            log.warning("markets sheet: no price for %s (%s)", row.get("Ticker"), row.get("Symbol"))
            continue
        hist = [v for v in (num(x) for x in (row.get("History") or "").split(",")) if v is not None]
        q = Quote(symbol=row.get("Symbol") or row.get("Ticker") or "", name=row.get("Name") or "",
                  currency="", last=last, day_pct=num(row.get("Day %")),
                  month_pct=num(row.get("1M %")), three_month_pct=num(row.get("3M %")),
                  as_of=today, ticker=row.get("Ticker") or "", history=hist or None)
        groups.setdefault(row.get("Group") or "Markets", []).append(q)
    return groups


def fetch_sheet(cfg: MarketsConfig) -> dict[str, list[Quote]]:
    """Read the published CSV; fall back to the last good copy if it can't be fetched."""
    cache = cfg.cache_file.with_name("markets-sheet.csv")
    try:
        r = requests.get(cfg.sheet_csv_url, timeout=30, headers={"User-Agent": USER_AGENT})
        r.raise_for_status()
        text = r.content.decode("utf-8-sig")
        groups = parse_sheet_csv(text)
        if groups:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(text, encoding="utf-8")
            log.info("markets: %d row(s) from the Google Sheet", sum(len(v) for v in groups.values()))
            return groups
    except requests.RequestException as e:
        log.warning("markets sheet unreachable (%s); using the last saved copy", e)
    if cache.exists():
        groups = parse_sheet_csv(cache.read_text(encoding="utf-8"))
        for rows in groups.values():
            for q in rows:
                q.stale = True
                q.as_of = datetime.fromtimestamp(cache.stat().st_mtime, timezone.utc).date().isoformat()
        return groups
    return {}


def _load_cache(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _save_cache(path: Path, cache: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache))


# -- rendering --------------------------------------------------------------

def _fmt_price(q: Quote) -> str:
    v = q.last
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    if abs(v) >= 10:
        return f"{v:,.2f}"
    return f"{v:,.3f}"


def _fmt_pct(p: float | None, decimals: int = 1) -> str:
    if p is None:
        return "&#8211;"
    if round(p, decimals) == 0:
        return f"{0:.{decimals}f}%"
    sign = "+" if p > 0 else "&#8722;"
    return f"{sign}{abs(p):.{decimals}f}%"


def display_ticker(symbol: str) -> str:
    return symbol.lstrip("^")


def render(groups: dict[str, list[Quote]]) -> tuple[str, list[Image]]:
    """Return (html, images) for the markets page. (No images any more; the
    return shape is kept so callers don't change.)"""
    parts = []
    stale_dates = set()
    for group, rows in groups.items():
        if not rows:
            continue
        parts.append(f'<p class="mkt-group">{escape(group)}</p>')
        parts.append('<table class="mkt"><tr><th class="l">Ticker</th><th class="l">Name</th>'
                     '<th>Last</th><th>Day</th><th>1M</th><th>3M</th></tr>')
        for q in rows:
            mark = "*" if q.stale else ""
            if q.stale:
                stale_dates.add(q.as_of)
            parts.append(
                f'<tr><td class="l tk">{escape(q.ticker or display_ticker(q.symbol))}</td>'
                f'<td class="l">{escape(q.name)}{mark}</td><td>{_fmt_price(q)}</td>'
                f'<td>{_fmt_pct(q.day_pct, 2)}</td><td>{_fmt_pct(q.month_pct)}</td>'
                f'<td>{_fmt_pct(q.three_month_pct)}</td></tr>')
        parts.append("</table>")
    if not parts:
        return "", []
    note = "Last close for each market. Day: change from the previous close. 1M, 3M: change over one and three months."
    if stale_dates:
        note += f" * Not updated today; last data from {', '.join(sorted(stale_dates))}."
    parts.append(f'<p class="mkt-note">{note}</p>')
    return "\n".join(parts), []


# -- colour edition (iPad) ---------------------------------------------------

UP, DOWN, FLAT = (22, 128, 61), (200, 40, 40), (110, 110, 110)


def color_chart(values: list[float], w: int = 300, h: int = 78) -> bytes | None:
    """A 3-month price line: green if the period is up, red if down, with a soft
    fill and a dotted line at the starting level. Drawn large, then downsampled."""
    from PIL import Image as PILImage, ImageDraw

    if not values or len(values) < 2:
        return None
    k = 3
    W, H, pad = w * k, h * k, 4 * k
    color = UP if values[-1] >= values[0] else DOWN
    im = PILImage.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(im, "RGBA")
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1
    pts = [(pad + i * (W - 2 * pad) / (len(values) - 1), H - pad - (v - lo) / span * (H - 2 * pad))
           for i, v in enumerate(values)]
    d.polygon(pts + [(pts[-1][0], H - pad), (pts[0][0], H - pad)], fill=color + (38,))
    base_y = pts[0][1]
    for x in range(pad, W - pad, 8 * k):
        d.line([(x, base_y), (x + 3 * k, base_y)], fill=(150, 150, 150, 255), width=k)
    d.line(pts, fill=color + (255,), width=2 * k, joint="curve")
    r = 4 * k
    d.ellipse([pts[-1][0] - r, pts[-1][1] - r, pts[-1][0] + r, pts[-1][1] + r], fill=color + (255,))
    im = im.resize((w, h), PILImage.LANCZOS)
    out = io.BytesIO()
    im.save(out, "PNG", optimize=True)
    return out.getvalue()


def _cls(p: float | None) -> str:
    if p is None or round(p, 2) == 0:
        return "flat"
    return "up" if p > 0 else "down"


def render_color(groups: dict[str, list[Quote]]) -> tuple[str, list[Image]]:
    """Colour markets page: one row per ticker with coloured changes and a 3-month chart."""
    images: list[Image] = []
    parts, stale_dates = [], set()
    for group, rows in groups.items():
        if not rows:
            continue
        parts.append(f'<p class="mkt-group">{escape(group)}</p>')
        parts.append('<table class="mkt mkt-color"><tr><th class="l">Ticker</th><th>Last</th><th>Day</th>'
                     '<th>1M</th><th>3M</th><th class="c">3 months</th></tr>')
        for q in rows:
            chart = ""
            png = color_chart(q.history or [])
            if png:
                name = "images/chart-" + hashlib.sha1((q.symbol or q.name).encode()).hexdigest()[:10] + ".png"
                images.append(Image(file_name=name, data=png, media_type="image/png"))
                chart = f'<img class="chart" src="{name}" alt=""/>'
            if q.stale:
                stale_dates.add(q.as_of)
            parts.append(
                f'<tr><td class="l"><span class="tk">{escape(q.ticker or display_ticker(q.symbol))}</span>'
                f'{"*" if q.stale else ""}<br/><span class="nm">{escape(q.name)}</span></td>'
                f'<td class="px">{_fmt_price(q)}</td>'
                f'<td><span class="chg {_cls(q.day_pct)}">{_fmt_pct(q.day_pct, 2)}</span></td>'
                f'<td class="{_cls(q.month_pct)}">{_fmt_pct(q.month_pct)}</td>'
                f'<td class="{_cls(q.three_month_pct)}">{_fmt_pct(q.three_month_pct)}</td>'
                f'<td class="c">{chart}</td></tr>')
        parts.append("</table>")
    if not parts:
        return "", []
    note = ("Last close for each market. Day: change from the previous close. 1M, 3M: change over one "
            "and three months. Charts: three months of daily closes; dotted line = starting level.")
    if stale_dates:
        note += f" * Not updated today; last data from {', '.join(sorted(stale_dates))}."
    parts.append(f'<p class="mkt-note">{note}</p>')
    return "\n".join(parts), images
