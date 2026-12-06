"""bhushir-daily: build today's paper and send it to the Kindle.

    python -m bhushir_daily                 # build and send
    python -m bhushir_daily --no-send       # build only, keep the EPUB in output/
    python -m bhushir_daily --config my.yaml --verbose
    python -m bhushir_daily --schedule 06:30   # stay running, publish daily at 06:30
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

from .config import load_config
from . import clean, markets
from .editor import Editor
from .epub import build_epub
from .mailer import send_to_kindle
from .sources.bloomberg import fetch_bloomberg
from .sources.inbox import fetch_inbox
from .sources.readwise import fetch_readwise
from .sources.rss import fetch_feed
from .state import State

log = logging.getLogger("bhushir_daily")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="bhushir-daily", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default="config.yaml", help="path to config.yaml")
    p.add_argument("--no-send", action="store_true", help="build the EPUB but don't email it")
    p.add_argument("--no-bloomberg", action="store_true", help="skip the Calibre Bloomberg step")
    p.add_argument("--ignore-seen", action="store_true",
                   help="include articles that went out in earlier editions (for testing)")
    p.add_argument("--no-save", action="store_true", help="don't record sent articles")
    p.add_argument("--schedule", metavar="HH:MM",
                   help="keep running and publish every day at this time (config timezone)")
    p.add_argument("--run-now", action="store_true",
                   help="with --schedule: also publish once immediately at startup")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    for noisy in ("urllib3", "trafilatura", "PIL", "charset_normalizer"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    config_path = Path(args.config).resolve()
    load_dotenv(config_path.parent / ".env")

    if args.schedule:
        return run_scheduled(args, config_path)
    return run_once(args, load_config(config_path))


def next_run(now: datetime, hhmm: str) -> datetime:
    hour, minute = (int(x) for x in hhmm.split(":"))
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return target if target > now else target + timedelta(days=1)


def run_scheduled(args, config_path: Path) -> int:
    """Long-running mode for Docker: sleep until HH:MM each day, then publish.

    The config is re-read before every edition, so edits to config.yaml take
    effect the next morning without restarting the container. A failed edition
    is logged and the loop carries on to the next day.
    """
    tz = ZoneInfo(load_config(config_path).timezone)
    if args.run_now:
        _safe_run(args, config_path)
    while True:
        target = next_run(datetime.now(tz), args.schedule)
        log.info("next edition at %s", target.strftime("%a %d %b %H:%M %Z"))
        while (remaining := (target - datetime.now(tz)).total_seconds()) > 0:
            time.sleep(min(remaining, 300))  # wake every 5 min so clock changes can't stall us
        _safe_run(args, config_path)


def _safe_run(args, config_path: Path) -> None:
    try:
        run_once(args, load_config(config_path))
    except Exception:  # noqa: BLE001 - keep the scheduler alive; tomorrow is another edition
        log.exception("edition failed")


def run_once(args, cfg) -> int:
    clean.configure(cfg.color_images, cfg.links)
    tz = ZoneInfo(cfg.timezone)
    now = datetime.now(tz)
    since = now - timedelta(hours=cfg.lookback_hours)
    state = State(cfg.state_file)
    seen = set() if args.ignore_seen else state.seen_urls()

    articles = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(fetch_feed, f, cfg, since, seen) for f in cfg.feeds]
        inbox = pool.submit(fetch_inbox, cfg, since, seen) if cfg.inbox.enabled else None
        saved = pool.submit(fetch_readwise, cfg, seen) if cfg.readwise.enabled else None
        bbg = None
        if cfg.bloomberg.enabled and not args.no_bloomberg:
            bbg = pool.submit(fetch_bloomberg, cfg, seen)
        for f in futures:
            articles.extend(f.result())
        if bbg:
            articles.extend(bbg.result())
        if inbox:
            articles.extend(inbox.result())
        if saved:
            articles.extend(saved.result())

    # The same story can appear in two feeds; keep the first.
    unique, urls = [], set()
    for a in articles:
        if a.url not in urls:
            urls.add(a.url)
            unique.append(a)

    if not unique:
        log.warning("nothing new since %s; no edition today", since.isoformat(timespec="minutes"))
        return 0

    markets_html, markets_images = "", []
    if cfg.markets.enabled and (cfg.markets.groups or cfg.markets.source == "sheet"):
        try:
            data = markets.fetch_all(cfg.markets)
            render = markets.render_color if cfg.markets.style == "color" else markets.render
            markets_html, markets_images = render(data)
        except Exception:  # noqa: BLE001 - a markets outage shouldn't stop the paper
            log.exception("markets page failed; sending without it")

    ed = Editor(cfg, now).select(unique, markets_page=bool(markets_html))
    if ed.long_read:
        ed.long_read.section = cfg.long_read_section
    full = ed.articles + ([ed.long_read] if ed.long_read else [])
    log.info("editor: %d candidates -> %d full, %s long read, %d briefs, ~%.0f min",
             len(unique), len(ed.articles), "1" if ed.long_read else "no", len(ed.briefs), ed.minutes)
    for a in full:
        a.embed_images()

    edition = state.next_edition()
    out = cfg.output_dir / f"bhushir-daily-{now:%Y-%m-%d}.epub"
    build_epub(full, cfg, now, edition, out, briefs=ed.briefs, markets_html=markets_html,
               markets_images=markets_images, total_minutes=ed.minutes)

    if not args.no_send:
        send_to_kindle(out, f"{cfg.title}: {now:%A, %B %-d, %Y}", cfg.email)

    if not args.no_save and not args.no_send:
        state.mark([a.url for a in ed.printed], now)
        state.save(edition)
    log.info("edition %d: %d articles + %d briefs -> %s", edition, len(full), len(ed.briefs), out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
