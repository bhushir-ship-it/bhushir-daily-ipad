from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class FeedConfig:
    url: str
    name: str | None = None  # overrides the feed's own title
    section: str = "Newsletters"  # fallback section (see auto_section)
    max_articles: int = 3  # candidates fetched per run; the editor decides what's printed
    priority: int = 3  # 1 (filler) to 5 (must read); feeds the editor's score
    auto_section: bool = False  # move stories to the best-matching interest section
    longform: bool = False  # eligible for the daily long read
    brief_only: bool = False  # short items (link blogs etc.): only ever used as briefs
    lookback_hours: int | None = None  # overrides the global window (weekly long-form)
    full_text: bool = True  # fetch the web page when the feed only has a teaser
    cookie_env: str | None = None  # env var holding a Cookie header for paid posts


@dataclass
class BloombergConfig:
    enabled: bool = False
    recipe: str = "Bloomberg"  # any built-in Calibre recipe title, or a path to a .recipe file
    section: str = "Economy & Markets"  # fallback section for stories matching no interest
    priority: int = 4
    max_articles: int = 60  # candidates passed to the editor (the recipe fetches ~130)
    include_sections: list[str] = field(default_factory=list)  # recipe sections to keep; empty = all
    exclude_sections: list[str] = field(default_factory=list)  # e.g. [Pursuits, Weekend]
    section_bonus: dict[str, int] = field(default_factory=dict)  # recipe section -> score bonus
    extra_args: list[str] = field(default_factory=list)  # passed straight to ebook-convert
    timeout_minutes: int = 20


@dataclass
class InboxRule:
    """How to read emails from one sender (matched against the From address)."""

    sender: str  # substring of the From address, e.g. "news.bloomberg.com"
    name: str  # source name shown in the paper, e.g. "Bloomberg"
    mode: str = "article"  # article: the whole email is one story; index: each linked headline is a brief
    section: str = "News"  # fallback section
    priority: int = 4
    auto_section: bool = True
    longform: bool = False
    skip_subjects: list[str] = field(default_factory=list)  # regexes: ignore these emails
    only_subjects: list[str] = field(default_factory=list)  # regexes: if set, only these emails
    link_pattern: str | None = None  # index mode: regex a headline link must match
    footer_markers: list[str] = field(default_factory=list)  # cut the email at the first of these
    skip_podcasts: bool = True  # drop emails that are mainly a link to an audio episode
    label: str | None = None  # shown next to the source, e.g. "Newsletter" for preview emails
    link_domain: str | None = None  # site of the full article (default: from the sender, e.g. bloomberg.com)


@dataclass
class InboxConfig:
    """Newsletters read from a mailbox over IMAP (e.g. a Gmail the paper owns)."""

    enabled: bool = False
    host: str = "imap.gmail.com"
    port: int = 993
    user_env: str = "SMTP_USER"  # by default, the mailbox that sends the paper
    password_env: str = "SMTP_PASSWORD"
    folder: str = "INBOX"
    lookback_hours: int = 26
    eml_dir: str | None = None  # read .eml files from a folder instead (testing)
    rules: list[InboxRule] = field(default_factory=list)


@dataclass
class ReadwiseConfig:
    """Articles you saved to Readwise Reader (full text as you saw it, logged in),
    fetched through Reader's official API with your personal access token."""

    enabled: bool = False
    token_env: str = "READWISE_TOKEN"
    lookback_hours: int = 26  # articles saved within this window
    # Site -> section, matched against the article's web address. Unmatched
    # articles go to default_section.
    sections: dict[str, str] = field(default_factory=dict)
    default_section: str = "Saved"
    locations: list[str] = field(default_factory=lambda: ["new", "later", "shortlist"])  # not "feed" or "archive"
    categories: list[str] = field(default_factory=lambda: ["article"])
    priority: int = 5


@dataclass
class BudgetConfig:
    """How the editor fills a fixed reading time."""

    enabled: bool = True  # False: no reading limit, every new story goes in
    total_minutes: float = 30  # target: stop adding stories once this is reached
    max_minutes: float = 40  # hard ceiling: the last story added may overshoot the target up to here
    words_per_minute: int = 230
    markets_minutes: float = 2  # time set aside for the markets page
    long_read_max_minutes: float = 12  # the one long read; 0 turns it off
    long_read_min_minutes: float = 6
    max_article_minutes: float = 6  # longer pieces become briefs (unless picked as the long read)
    min_article_words: int = 150  # shorter bodies are teasers: brief only
    section_minutes: dict[str, float] = field(default_factory=dict)  # per-section caps
    pinned_sources: dict[str, int] = field(default_factory=dict)  # source -> stories it always gets
    briefs: int = 12  # "In brief" items
    briefs_per_section: int = 4
    brief_minutes: float = 0.25


@dataclass
class MarketsConfig:
    enabled: bool = True
    style: str = "table"  # table (e-ink), or color: coloured changes and 3-month charts
    source: str = "yahoo"  # yahoo, or sheet: a published Google Sheet (see docs in config.example.yaml)
    sheet_csv_url: str | None = None  # File > Share > Publish to web > CSV link
    groups: dict[str, list[str]] = field(default_factory=dict)  # heading -> Yahoo symbols
    labels: dict[str, str] = field(default_factory=dict)  # symbol -> display name
    tickers: dict[str, str] = field(default_factory=dict)  # symbol -> short ticker shown (e.g. ^GSPC -> SPX)
    cache_file: Path = Path("state/markets.json")


@dataclass
class EmailConfig:
    kindle_address_env: str = "KINDLE_EMAIL"
    sender_env: str = "SMTP_USER"
    password_env: str = "SMTP_PASSWORD"
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465

    @property
    def kindle_address(self) -> str:
        return _require_env(self.kindle_address_env)

    @property
    def sender(self) -> str:
        return _require_env(self.sender_env)

    @property
    def password(self) -> str:
        return _require_env(self.password_env)


@dataclass
class Config:
    title: str = "Bhushir Daily"
    tagline: str = "All the news I actually read"
    timezone: str = "UTC"
    lookback_hours: int = 26
    images: bool = True
    layout: str = "topics"  # topics: editor files stories by interest; by_source: one section per provider
    theme: str = "eink"  # eink, or color: section accent colours, lead photo, colour cover
    color_images: bool = False  # keep photos in colour (iPad / colour screens)
    links: bool = True  # False: no links inside article text
    source_links: bool = False  # one "Read on <site>" link per article and linked headlines
    max_image_width: int = 800
    output_dir: Path = Path("output")
    state_file: Path = Path("state/seen.json")
    section_order: list[str] = field(default_factory=list)
    long_read_section: str = "The Long Read"
    interests: dict[str, list[str]] = field(default_factory=dict)  # section (or tag) -> keywords
    # A story matching every listed interest goes to the combined section,
    # e.g. "Cloud & Tech · Middle East": ["Cloud & Tech · Global", "Middle East"].
    # Interests not in section_order act as tags: used for combinations only.
    combined_sections: dict[str, list[str]] = field(default_factory=dict)
    skip_titles: list[str] = field(default_factory=list)  # regexes; matching headlines are dropped
    feeds: list[FeedConfig] = field(default_factory=list)
    bloomberg: BloombergConfig = field(default_factory=BloombergConfig)
    inbox: InboxConfig = field(default_factory=InboxConfig)
    readwise: ReadwiseConfig = field(default_factory=ReadwiseConfig)
    budget: BudgetConfig = field(default_factory=BudgetConfig)
    markets: MarketsConfig = field(default_factory=MarketsConfig)
    email: EmailConfig = field(default_factory=EmailConfig)


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Environment variable {name} is not set (see .env.example)")
    return value


def load_config(path: str | Path) -> Config:
    path = Path(path)
    raw = yaml.safe_load(path.read_text()) or {}
    base = path.parent

    feeds = [FeedConfig(**f) for f in raw.pop("feeds", []) or []]
    bloomberg = BloombergConfig(**(raw.pop("bloomberg", None) or {}))
    budget = BudgetConfig(**(raw.pop("budget", None) or {}))
    inbox_raw = raw.pop("inbox", None) or {}
    inbox_raw["rules"] = [InboxRule(**r) for r in inbox_raw.get("rules", []) or []]
    inbox = InboxConfig(**inbox_raw)
    readwise = ReadwiseConfig(**(raw.pop("readwise", None) or {}))
    markets = MarketsConfig(**(raw.pop("markets", None) or {}))
    email = EmailConfig(**(raw.pop("email", None) or {}))

    cfg = Config(feeds=feeds, bloomberg=bloomberg, budget=budget, markets=markets,
                 email=email, inbox=inbox, readwise=readwise, **raw)
    # Relative paths in the config are relative to the config file, not the cwd,
    # so cron and Docker can run the app from anywhere.
    cfg.output_dir = (base / cfg.output_dir).resolve()
    cfg.state_file = (base / cfg.state_file).resolve()
    cfg.markets.cache_file = (base / Path(cfg.markets.cache_file)).resolve()
    return cfg
