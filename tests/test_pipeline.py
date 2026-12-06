import io
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image as PILImage

from bhushir_daily.clean import clean_html, plain_summary, to_eink_jpeg
from bhushir_daily.config import Config, load_config
from bhushir_daily.epub import build_epub, group_by_section
from bhushir_daily.models import Article
from bhushir_daily.sources.rss import is_paywall_teaser
from bhushir_daily.state import State

ROOT = Path(__file__).resolve().parents[1]


def _png(w=400, h=300) -> bytes:
    buf = io.BytesIO()
    PILImage.new("RGB", (w, h), (200, 30, 30)).save(buf, "PNG")
    return buf.getvalue()


def test_clean_html_strips_cruft_and_embeds_images():
    html = """
    <div class="post">
      <script>alert(1)</script>
      <p style="color:red" onclick="x()">Real <b>content</b> here.</p>
      <img src="https://cdn.example.com/chart.png" width="600">
      <img src="https://t.example.com/open?id=1" width="1" height="1">
      <div class="subscribe-widget"><p>Subscribe now</p></div>
      <p><a href="/p/other">a relative link</a></p>
      <iframe src="https://youtube.com/embed/x"></iframe>
    </div>"""
    body, images = clean_html(html, "https://example.substack.com/p/post",
                              lambda url: _png() if "chart" in url else None)
    assert "script" not in body and "iframe" not in body and "onclick" not in body
    assert "Subscribe now" not in body
    assert "<b>content</b>" in body
    assert 'href="https://example.substack.com/p/other"' in body
    assert len(images) == 1 and images[0].file_name.startswith("images/")
    assert f'src="{images[0].file_name}"' in body
    assert "open?id" not in body


def test_eink_jpeg_is_grayscale_and_downscaled():
    out = to_eink_jpeg(_png(2000, 1000), 800)
    im = PILImage.open(io.BytesIO(out))
    assert im.mode == "L" and im.width == 800
    assert to_eink_jpeg(_png(20, 20), 800) is None  # icons dropped


def test_summary_skips_captions():
    html = ("<figure><img src='x'><figcaption>Photographer: Someone</figcaption></figure>"
            "<p>The actual first paragraph of the story says something useful.</p>")
    assert plain_summary(html).startswith("The actual first paragraph")


def test_paywall_teaser_detection():
    assert is_paywall_teaser("<p>Intro.</p><p>Keep reading with a 7-day free trial</p>")
    assert is_paywall_teaser("<p>This post is for paid subscribers</p>")
    assert not is_paywall_teaser("<p>" + "word " * 50 + "</p>")


def test_state_dedupes_and_counts_editions(tmp_path):
    st = State(tmp_path / "seen.json")
    assert st.next_edition() == 1
    st.mark(["https://a", "https://b"], datetime.now(timezone.utc))
    st.save(1)
    st2 = State(tmp_path / "seen.json")
    assert st2.seen_urls() == {"https://a", "https://b"} and st2.next_edition() == 2
    # entries older than 30 days are forgotten
    st2.mark(["https://old"], datetime.now(timezone.utc) - timedelta(days=40))
    st2.save(2)
    assert "https://old" not in State(tmp_path / "seen.json").seen_urls()


def _article(title, section, source="Test Source"):
    return Article(title=title, url=f"https://example.com/{title}", source=source, section=section,
                   html="<p>" + "lorem ipsum " * 300 + "</p>", summary="A summary.",
                   published=datetime(2026, 11, 27, 5, tzinfo=timezone.utc))


def test_sections_follow_configured_order():
    arts = [_article("x", "Newsletters"), _article("y", "Bloomberg"), _article("z", "Other")]
    groups = group_by_section(arts, ["Bloomberg", "Substack", "Newsletters"])
    assert list(groups) == ["Bloomberg", "Newsletters", "Other"]


def test_build_epub(tmp_path):
    cfg = Config(title="Bhushir Daily")
    arts = [_article("Lead story", "Bloomberg"), _article("Second", "Substack"), _article("Third", "Substack")]
    now = datetime(2026, 11, 27, 6, 30, tzinfo=ZoneInfo("America/New_York"))
    out = build_epub(arts, cfg, now, 7, tmp_path / "paper.epub")
    with zipfile.ZipFile(out) as z:
        names = z.namelist()
        assert z.read("mimetype") == b"application/epub+zip"
        front = z.read("EPUB/front.xhtml").decode()
        opf = z.read("EPUB/content.opf").decode()
    assert "Bhushir Daily" in front and "No. 7" in front and "Friday" in front and "November 2026" in front
    assert "EPUB/images/cover.jpg" in names and "EPUB/style/paper.css" in names
    assert 'href="style/paper.css"' in front
    assert "Fri 27 Nov 2026 · Bhushir Daily" in opf


def test_example_config_loads():
    cfg = load_config(ROOT / "config.example.yaml")
    assert cfg.title == "Bhushir Daily"
    assert cfg.feeds and all(f.url.startswith("https://") for f in cfg.feeds)
    assert cfg.output_dir.is_absolute()


def test_substack_import_parse():
    from bhushir_daily.substack_import import parse, to_yaml

    data = {"subscriptions": [
        {"publication": {"name": "Zeta Letter", "subdomain": "zeta", "custom_domain": None},
         "membership_state": "free_signup"},
        {"publication": {"name": "Alpha Notes", "subdomain": "alpha", "custom_domain": "www.alpha.com"},
         "membership_state": "subscribed"},
    ]}
    pubs = parse(data)
    assert [p["name"] for p in pubs] == ["Alpha Notes", "Zeta Letter"]
    assert pubs[0] == {"name": "Alpha Notes", "url": "https://www.alpha.com/feed", "paid": True}
    assert pubs[1]["url"] == "https://zeta.substack.com/feed" and not pubs[1]["paid"]
    out = to_yaml(pubs, "SUBSTACK_COOKIE")
    assert out.startswith("feeds:") and "# paid subscription" in out


def test_next_run_rolls_to_tomorrow():
    from bhushir_daily.__main__ import next_run

    tz = ZoneInfo("Asia/Dubai")
    assert next_run(datetime(2026, 11, 27, 5, 0, tzinfo=tz), "06:30") == datetime(2026, 11, 27, 6, 30, tzinfo=tz)
    assert next_run(datetime(2026, 11, 27, 6, 30, tzinfo=tz), "06:30") == datetime(2026, 11, 28, 6, 30, tzinfo=tz)


# --- editor -----------------------------------------------------------------

from bhushir_daily.config import BudgetConfig, MarketsConfig
from bhushir_daily.editor import Editor


def _cfg(**budget):
    cfg = Config(
        section_order=["Middle East", "India", "Economy & Markets", "Tech & AI"],
        interests={"Middle East": ["Saudi", "UAE", "Dubai", "Aramco"],
                   "India": ["India", "RBI"],
                   "Tech & AI": ["AI", "Nvidia"]},
        budget=BudgetConfig(**budget),
        markets=MarketsConfig(enabled=True),
    )
    return cfg


def _story(title, words, section="Economy & Markets", priority=3, **kw):
    return Article(title=title, url=f"https://x/{title}", source="S", section=section,
                   html="<p>" + "word " * words + "</p>", priority=priority, **kw)


def test_auto_section_moves_story_to_matching_interest():
    cfg = _cfg()
    a = _story("Aramco raises Saudi output", 400, auto_section=True)
    b = _story("Aramco raises Saudi output", 400)  # fixed section: stays put
    ed = Editor(cfg)
    ed.score(a)
    ed.score(b)
    assert a.section == "Middle East" and b.section == "Economy & Markets"
    assert a.score > 2 * a.priority  # interest added


def test_ai_keyword_is_case_sensitive():
    cfg = _cfg()
    a = _story("He said the Thai rain was heavy", 300, auto_section=True)
    Editor(cfg).score(a)
    assert a.section == "Economy & Markets"


def test_budget_is_respected_and_spread_across_sections():
    cfg = _cfg(total_minutes=30, max_minutes=40, markets_minutes=2, briefs=6, brief_minutes=0.25,
               long_read_min_minutes=5, long_read_max_minutes=10, max_article_minutes=6)
    pool = []
    for i in range(8):  # ~3.5 min each
        pool.append(_story(f"Dubai story {i}", 800, auto_section=True))
        pool.append(_story(f"India story {i}", 800, auto_section=True))
        pool.append(_story(f"Nvidia AI story {i}", 800, auto_section=True))
    pool.append(_story("A long essay", 2000, section="Ideas", longform=True))  # ~8.7 min
    pool.append(_story("A huge essay", 9000, section="Ideas", longform=True, priority=5))  # too long
    ed = Editor(cfg).select(pool)
    assert 30 <= ed.minutes <= 40 + 1e-6  # reaches the target, never passes the ceiling
    assert ed.long_read is not None and ed.long_read.title == "A long essay"
    sections = {a.section for a in ed.articles}
    assert {"Middle East", "India", "Tech & AI"} <= sections
    assert len(ed.briefs) == 6
    printed = ed.printed
    assert len({id(a) for a in printed}) == len(printed)  # nothing twice


def test_teasers_and_brief_only_never_print_in_full():
    cfg = _cfg()
    pool = [_story("Short teaser", 60), _story("Link post", 600, brief_only=True)]
    ed = Editor(cfg).select(pool)
    assert ed.articles == [] and {a.title for a in ed.briefs} == {"Short teaser", "Link post"}


# --- markets ----------------------------------------------------------------

def _chart(closes, start=datetime(2025, 12, 1, 21, tzinfo=timezone.utc)):
    stamps = [int((start + timedelta(days=i)).timestamp()) for i in range(len(closes))]
    return {"chart": {"result": [{"meta": {"shortName": "Test Co", "currency": "USD"},
                                  "timestamp": stamps,
                                  "indicators": {"quote": [{"close": closes}]}}]}}


def test_parse_chart_computes_changes():
    from bhushir_daily.markets import parse_chart

    # Daily closes from Dec 1: 100 for 31 days, 110 for 40 days, a gap, then 121.
    closes = [100.0] * 31 + [110.0] * 40 + [None, 121.0]
    q = parse_chart("TEST", _chart(closes))
    assert q.last == 121.0
    assert abs(q.day_pct - 10.0) < 1e-9  # 110 -> 121, skipping the missing close
    assert abs(q.month_pct - 10.0) < 1e-9  # a month ago the close was 110
    assert q.three_month_pct is None  # less than 3 months of history


def test_three_month_change_and_old_cache_entries():
    from bhushir_daily.markets import Quote, parse_chart

    closes = [50.0] * 30 + [80.0] * 70 + [100.0]
    q = parse_chart("TEST", _chart(closes))
    assert abs(q.three_month_pct - 100.0) < 1e-9  # 50 -> 100
    old = {"symbol": "X", "name": "X", "currency": "USD", "last": 1.0, "day_pct": 1.0,
           "month_pct": 2.0, "ytd_pct": 3.0, "as_of": "2026-11-27", "spark": [1, 2]}
    assert Quote.from_cache(old).three_month_pct is None  # cache from the previous version loads


def test_markets_render_columns_and_stale_rows():
    from bhushir_daily.markets import Quote, render

    up = Quote("AMZN", "Amazon.com", "USD", 254.12, 3.96, 5.0, 12.5, "2026-11-27")
    down = Quote("^VIX", "VIX", "USD", 23.81, -11.16, -2.0, None, "2026-11-27", stale=True)
    html, images = render({"My holdings": [up, down]})
    assert images == []
    for text in ("<th>3M</th>", ">AMZN<", ">VIX<", "Amazon.com", "254.12", "+3.96%", "&#8722;11.16%",
                 "+12.5%", "VIX*", "Not updated today"):
        assert text in html, text
    assert "spark" not in html and "^VIX" not in html


def test_promo_paragraphs_are_removed_but_stories_kept():
    html = ("<p>The central bank held rates and said subscribers to its bulletin will hear more.</p>"
            "<p>Want more Bloomberg Opinion? OPIN &lt;GO&gt;. Or you can subscribe to our daily newsletter.</p>"
            "<p>Sign up for the Next Africa newsletter and subscribe to the Next Africa podcast on Apple.</p>"
            "<p>Read more: Oil Rallies as OPEC Holds Output</p>")
    body, _ = clean_html(html, "https://x", None)
    assert "central bank held rates" in body
    assert "OPIN" not in body and "Next Africa" not in body and "Read more" not in body


def test_several_kindle_addresses():
    from bhushir_daily.mailer import kindle_addresses

    assert kindle_addresses("a_1@kindle.com") == ["a_1@kindle.com"]
    assert kindle_addresses("a_1@kindle.com, b_2@kindle.com") == ["a_1@kindle.com", "b_2@kindle.com"]
    assert kindle_addresses(" a@kindle.com;b@kindle.com ,") == ["a@kindle.com", "b@kindle.com"]


def test_send_to_kindle_sends_one_email_each(tmp_path, monkeypatch):
    import smtplib

    from bhushir_daily import mailer
    from bhushir_daily.config import EmailConfig

    sent = []

    class FakeSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, u, p): pass
        def send_message(self, msg):
            if msg["To"].startswith("bad"):
                raise smtplib.SMTPRecipientsRefused({})
            sent.append(msg["To"])

    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setenv("KINDLE_EMAIL", "one@kindle.com, bad@kindle.com, two@kindle.com")
    monkeypatch.setenv("SMTP_USER", "me@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "x")
    f = tmp_path / "paper.epub"
    f.write_bytes(b"epub")
    mailer.send_to_kindle(f, "Bhushir Daily", EmailConfig())
    assert sent == ["one@kindle.com", "two@kindle.com"]  # the bad one didn't stop the rest


def test_briefs_link_inside_the_paper_not_to_the_web(tmp_path):
    cfg = Config(title="Bhushir Daily")
    full = [_article("Lead story", "Middle East")]
    with_body = _article("Brief with a body", "India")  # 600 words: gets a page
    teaser = Article(title="Headline only", url="https://ft.com/x", source="FT", section="Economy",
                     html="<p>Just a teaser line.</p>", summary="Just a teaser line.")
    now = datetime(2026, 11, 28, 6, 30, tzinfo=ZoneInfo("Asia/Dubai"))
    out = build_epub(full, cfg, now, 3, tmp_path / "p.epub", briefs=[with_body, teaser])
    with zipfile.ZipFile(out) as z:
        briefs = z.read("EPUB/briefs.xhtml").decode()
        front = z.read("EPUB/front.xhtml").decode()
        names = z.namelist()
        brief_page = z.read("EPUB/b000.xhtml").decode()
    assert "EPUB/b000.xhtml" in names and "EPUB/b001.xhtml" not in names
    assert 'href="b000.xhtml"' in briefs and "Headline only" in briefs
    assert 'href="http' not in briefs  # nothing on In Brief opens the web browser
    assert 'href="https://ft.com' not in front and 'href="briefs.xhtml"' in front
    assert 'href="briefs.xhtml"' in brief_page  # "back to In Brief"


# --- inbox ------------------------------------------------------------------

def _eml(tmp_path, name, sender, subject, html, date="Tue, 01 Dec 2026 05:00:00 +0000"):
    from email.message import EmailMessage

    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"] = sender, "reader@example.com", subject, date
    m["Message-ID"] = f"<{name}@example.com>"
    m.set_content("plain version")
    m.add_alternative(html, subtype="html")
    (tmp_path / f"{name}.eml").write_bytes(bytes(m))


def _inbox_cfg(tmp_path):
    from bhushir_daily.config import InboxConfig, InboxRule

    return Config(inbox=InboxConfig(enabled=True, eml_dir=str(tmp_path), rules=[
        InboxRule(sender="news.example-wire.com", name="Wire", section="Finance"),
        InboxRule(sender="paper.example.com", name="Daily Paper", mode="index",
                  link_pattern=r"example\.com/articles/", skip_subjects=["Puzzle"]),
    ]))


def test_inbox_newsletter_becomes_one_article_without_footer_or_links(tmp_path):
    from bhushir_daily.sources.inbox import fetch_inbox

    para = "<p>" + "Gulf cloud spending rose again this quarter as data centers expanded. " * 6 + "</p>"
    _eml(tmp_path, "nl", "Wire Tech <noreply@news.example-wire.com>", "Fwd: The Gulf's cloud race",
         f"<div>{para}<p>See <a href='https://x/y'>the full story</a> online.</p>{para}</div>"
         "<p>You received this message because you subscribed.</p><p>Unsubscribe</p>")
    arts = fetch_inbox(_inbox_cfg(tmp_path), datetime.now(timezone.utc), set())
    assert len(arts) == 1
    a = arts[0]
    assert a.title == "The Gulf's cloud race" and a.source == "Wire" and a.url.startswith("email:")
    assert "<a" not in a.html and "the full story" in a.html
    assert "You received" not in a.html and "Unsubscribe" not in a.html


def test_inbox_index_email_becomes_briefs_and_skips_puzzles(tmp_path):
    from bhushir_daily.sources.inbox import fetch_inbox

    _eml(tmp_path, "idx", "Editors <access@paper.example.com>", "In Today's Paper",
         "<p><a href='https://www.example.com/articles/cloud-deal-1?mod=x'>Big Cloud Deal Signed in Riyadh</a>"
         " - A hyperscaler commits billions to a new region. A1</p>"
         "<p><a href='https://www.example.com/articles/rates-2'>Central Bank Holds Rates Steady</a> B2</p>"
         "<p><a href='https://www.example.com/newsletters'>Sign up for newsletters here</a></p>")
    _eml(tmp_path, "puz", "Editors <access@paper.example.com>", "Today's Puzzle: Word Play", "<p>fun</p>")
    arts = fetch_inbox(_inbox_cfg(tmp_path), datetime.now(timezone.utc), set())
    titles = [a.title for a in arts]
    assert titles == ["Big Cloud Deal Signed in Riyadh", "Central Bank Holds Rates Steady"]
    assert arts[0].summary == "A hyperscaler commits billions to a new region."
    assert arts[0].url == "https://www.example.com/articles/cloud-deal-1" and arts[0].brief_only


def test_combined_section_needs_both_interests():
    cfg = Config(section_order=["Cloud & Tech · Middle East", "Cloud & Tech · Global", "UAE & India"],
                 interests={"Cloud & Tech · Global": ["AWS", "cloud", "data center"],
                            "Middle East": ["Saudi", "UAE", "Riyadh"],
                            "UAE & India": ["UAE", "India"]},
                 combined_sections={"Cloud & Tech · Middle East": ["Cloud & Tech · Global", "Middle East"]})
    ed = Editor(cfg)
    gulf_cloud = _story("AWS opens a cloud region in Riyadh", 400, auto_section=True)
    global_cloud = _story("AWS cuts cloud prices", 400, auto_section=True)
    gulf_only = _story("Saudi budget unveiled", 400, auto_section=True)  # Middle East is a tag, not a section
    uae = _story("UAE and India sign trade pact", 400, auto_section=True)
    for a in (gulf_cloud, global_cloud, gulf_only, uae):
        ed.score(a)
    assert gulf_cloud.section == "Cloud & Tech · Middle East"
    assert global_cloud.section == "Cloud & Tech · Global"
    assert gulf_only.section == "Economy & Markets"  # stays in its feed section
    assert uae.section == "UAE & India"


def test_pinned_sources_always_make_the_paper():
    cfg = _cfg(total_minutes=10, max_minutes=12, markets_minutes=0, briefs=2, long_read_max_minutes=0,
               pinned_sources={"Paid": 2})
    pool = [_story(f"Free Dubai story {i}", 600, priority=5, auto_section=True) for i in range(10)]
    paid = [_story(f"Paid analysis {i}", 500, priority=1) for i in range(3)]
    for a in paid:
        a.source = "Paid"
    ed = Editor(cfg).select(pool + paid)
    printed_paid = {a.title for a in ed.articles + ed.briefs if a.source == "Paid"}
    # Low priority, yet the two best paid stories are guaranteed a place
    assert {"Paid analysis 0", "Paid analysis 1"} <= printed_paid


def test_duplicate_stories_merge_with_credit():
    a = _story("Quarterly results: How They Make Money", 900)
    a.source = "AppEconomyInsights (email)"
    b = _story("Quarterly Results — How They Make Money", 300)
    b.source = "AppEconomyInsights"
    kept = Editor.merge_duplicates([a, b])
    assert kept == [a] and a.also_in == ["AppEconomyInsights"]


def test_markets_from_published_sheet_csv():
    from bhushir_daily.markets import parse_sheet_csv, render

    csv_text = ("Group,Ticker,Name,Symbol,Last,Day %,1M %,3M %\n"
                "My holdings,AMZN,Amazon,NASDAQ:AMZN,254.95,-1.46,2.35,-2.34\n"
                "My holdings,ANT,Anthropic,ANT,107,0.52,,\n"
                "Benchmarks,DFMGI,Dubai,DFM:DFMGI,,,,\n"
                "Crypto & FX,BTC,Bitcoin (USD),CURRENCY:BTCUSD,\"60,759.38\",2.04,-24.75,-24.49\n")
    groups = parse_sheet_csv(csv_text)
    assert list(groups) == ["My holdings", "Crypto & FX"]  # the row with no price is skipped
    amzn, ant = groups["My holdings"]
    assert amzn.ticker == "AMZN" and amzn.last == 254.95 and amzn.day_pct == -1.46
    assert ant.month_pct is None and groups["Crypto & FX"][0].last == 60759.38
    html, _ = render(groups)
    assert ">AMZN<" in html and "&#8722;1.46%" in html and "60,759" in html


def test_passing_mention_does_not_make_a_story_regional():
    cfg = Config(section_order=["Cloud & Tech · Middle East", "Cloud & Tech · Global"],
                 interests={"Cloud & Tech · Global": ["AI infrastructure", "data center"],
                            "Middle East": ["Gulf", "Saudi"]},
                 combined_sections={"Cloud & Tech · Middle East": ["Cloud & Tech · Global", "Middle East"]})
    a = Article(title="Airport moves into AI infrastructure and data center services", url="u", source="S",
                section="News", auto_section=True,
                html="<p>" + "The airport handles flights to the Gulf. " + "Other words here. " * 80 + "</p>")
    Editor(cfg).score(a)
    assert a.section == "Cloud & Tech · Global"


def test_inbox_article_keeps_inline_colour_image_and_no_links(tmp_path):
    from email.message import EmailMessage

    from bhushir_daily import clean
    from bhushir_daily.config import InboxConfig, InboxRule
    from bhushir_daily.sources.inbox import fetch_inbox

    buf = io.BytesIO()
    PILImage.new("RGB", (600, 300), (200, 30, 30)).save(buf, "PNG")
    m = EmailMessage()
    m["From"], m["Subject"] = "App Economy Insights <appeconomyinsights@substack.com>", "Earnings breakdown"
    m["Date"], m["Message-ID"] = "Tue, 01 Dec 2026 05:00:00 +0000", "<p1@example.com>"
    text = "<p>" + "Cloud revenue grew while margins expanded across the segment. " * 12 + "</p>"
    m.set_content("plain")
    m.add_alternative(f'<div>{text}<img src="cid:chart1" width="600" height="300"/>'
                      f'<p>Read <a href="https://x.substack.com/p/y">online</a>.</p>{text}</div>', subtype="html")
    m.get_payload()[1].add_related(buf.getvalue(), maintype="image", subtype="png", cid="<chart1>")
    (tmp_path / "aei.eml").write_bytes(bytes(m))

    clean.configure(color_images=True, links=False)
    try:
        cfg = Config(inbox=InboxConfig(enabled=True, eml_dir=str(tmp_path), rules=[
            InboxRule(sender="appeconomyinsights", name="AppEconomyInsights")]))
        (a,) = fetch_inbox(cfg, datetime.now(timezone.utc), set())
        assert a.images == [] and "<img" not in a.html  # text only until printed
        a.embed_images()
        assert len(a.images) == 1 and f'src="{a.images[0].file_name}"' in a.html
        assert PILImage.open(io.BytesIO(a.images[0].data)).mode == "RGB"  # colour kept
        assert "<a " not in a.html
    finally:
        clean.configure(color_images=False, links=True)


def test_color_markets_page_has_charts_and_colours():
    from bhushir_daily.markets import parse_sheet_csv, render_color

    csv_text = ("Group,Ticker,Name,Symbol,Last,Day %,1M %,3M %,History\n"
                "My holdings,AMZN,Amazon,NASDAQ:AMZN,254.52,-1.65,4.4,-2.02,\"250,252,249,255,254.52\"\n"
                "Benchmarks,TASI,Saudi Tadawul,TADAWUL:TASI,10223.76,0.15,3.05,-8.38,\n")
    groups = parse_sheet_csv(csv_text)
    assert groups["My holdings"][0].history == [250, 252, 249, 255, 254.52]
    html, images = render_color(groups)
    assert len(images) == 1 and images[0].media_type == "image/png"  # TASI has no history: no chart
    assert 'class="chg down"' in html and 'class="up"' in html and 'class="down"' in html
    assert ">AMZN<" in html and "Amazon" in html


def test_color_theme_cover_and_css(tmp_path):
    cfg = Config(title="Bhushir Daily", theme="color", section_order=["Cloud & Tech · Global"])
    arts = [_article("Lead", "Cloud & Tech · Global"), _article("Second", "Cloud & Tech · Global")]
    now = datetime(2026, 12, 5, 6, 30, tzinfo=ZoneInfo("Asia/Dubai"))
    out = build_epub(arts, cfg, now, 1, tmp_path / "p.epub")
    with zipfile.ZipFile(out) as z:
        css = z.read("EPUB/style/paper.css").decode()
        front = z.read("EPUB/front.xhtml").decode()
        cover = PILImage.open(io.BytesIO(z.read("EPUB/images/cover.jpg")))
    assert ".up { color" in css and cover.mode == "RGB"
    assert "background-color: #1f4e8c" in front  # first section's accent band


# --- provider layout ----------------------------------------------------------

def test_wsj_index_headlines_get_wsj_sections(tmp_path):
    from bhushir_daily.sources.inbox import fetch_inbox

    _eml(tmp_path, "idx", "Editors <access@paper.example.com>", "In Today's Paper",
         "<p>In Today's Paper PAGE ONE</p>"
         "<p><a href='https://www.example.com/articles/one'>Private Equity Circles a New Industry</a> - Sample. A1</p>"
         "<p>BUSINESS &amp; FINANCE</p>"
         "<p><a href='https://www.example.com/articles/two'>Exchange Plans Weekend Trading Hours</a> - Sample. B1</p>"
         "<p><a href='https://www.example.com/articles/three'>Copper Shipments Surge to Record</a> B2</p>")
    arts = fetch_inbox(_inbox_cfg(tmp_path), datetime.now(timezone.utc), set())
    assert [a.category for a in arts] == ["Page One", "Business & Finance", "Business & Finance"]


def test_no_limit_mode_keeps_everything_by_section_and_recency():
    cfg = Config(layout="by_source", section_order=["WSJ", "Morning Brew"],
                 budget=BudgetConfig(enabled=False, min_article_words=120))
    old = _story("Older brew story", 300, section="Morning Brew")
    new = _story("Newer brew story", 300, section="Morning Brew")
    old.published = datetime(2026, 12, 5, 6, tzinfo=timezone.utc)
    new.published = datetime(2026, 12, 6, 6, tzinfo=timezone.utc)
    head = _story("A WSJ headline", 10, section="WSJ", brief_only=True)
    long_piece = _story("Very long analysis", 5000, section="Morning Brew")  # no length cap
    ed = Editor(cfg).select([old, head, new, long_piece])
    assert [a.title for a in ed.articles][:2] == ["Very long analysis", "Newer brew story"] or \
        {a.title for a in ed.articles} == {"Older brew story", "Newer brew story", "Very long analysis"}
    assert len(ed.articles) == 3 and ed.briefs == [head] and ed.long_read is None


def test_by_source_epub_has_a_headlines_page_per_provider(tmp_path):
    cfg = Config(title="Bhushir Daily", layout="by_source", section_order=["WSJ", "Morning Brew"])
    brew = _article("Brew story", "Morning Brew")
    heads = []
    for i, cat in enumerate(["Page One", "Page One", "World"]):
        h = Article(title=f"WSJ headline {i}", url=f"https://wsj/{i}", source="WSJ", section="WSJ",
                    html="<p>One line.</p>", summary="One line.", category=cat, brief_only=True)
        heads.append(h)
    now = datetime(2026, 12, 6, 6, 30, tzinfo=ZoneInfo("Asia/Dubai"))
    out = build_epub([brew], cfg, now, 1, tmp_path / "p.epub", briefs=heads)
    with zipfile.ZipFile(out) as z:
        names = z.namelist()
        hp = z.read("EPUB/h00.xhtml").decode()
        front = z.read("EPUB/front.xhtml").decode()
    assert "EPUB/briefs.xhtml" not in names  # no shared In Brief page
    assert "WSJ: today's headlines" in hp and hp.index("Page One") < hp.index("World")
    assert 'href="h00.xhtml"' in front and "All 3 WSJ headlines" in front


def test_by_source_front_page_follows_provider_order(tmp_path):
    cfg = Config(title="Bhushir Daily", layout="by_source", section_order=["WSJ", "Bloomberg", "Morning Brew"])
    bbg = _article("Bloomberg essay", "Bloomberg")
    bbg.score = 99  # would have been the lead story
    brew = _article("Brew story", "Morning Brew")
    head = Article(title="A WSJ headline here", url="https://wsj/1", source="WSJ", section="WSJ",
                   html="<p>x</p>", summary="x", brief_only=True)
    out = build_epub([bbg, brew], cfg, datetime(2026, 12, 6, 6, 30, tzinfo=ZoneInfo("Asia/Dubai")), 1,
                     tmp_path / "p.epub", briefs=[head])
    with zipfile.ZipFile(out) as z:
        front = z.read("EPUB/front.xhtml").decode()
    assert 'class="lead"' not in front
    assert front.index(">WSJ<") < front.index(">Bloomberg<") < front.index(">Morning Brew<")


# --- readwise reader ----------------------------------------------------------

def test_readwise_saved_articles_map_to_provider_sections(monkeypatch):
    import requests

    from bhushir_daily.config import ReadwiseConfig
    from bhushir_daily.sources import readwise

    now = datetime.now(timezone.utc)
    body = "<p>" + "The full article text as saved while logged in. " * 40 + "</p>"
    pages = [
        {"results": [
            {"id": "1", "url": "https://read.readwise.io/1", "source_url": "https://www.bloomberg.com/news/articles/x",
             "title": "Full Bloomberg story", "category": "article", "location": "new",
             "saved_at": now.isoformat(), "html_content": body, "site_name": "Bloomberg"},
            {"id": "2", "url": "https://read.readwise.io/2", "source_url": "https://the-ken.com/story/y",
             "title": "Full Ken story", "category": "article", "location": "later",
             "saved_at": now.isoformat(), "html_content": body},
            {"id": "3", "source_url": "https://example.com/feed-item", "title": "A feed item",
             "category": "rss", "location": "feed", "saved_at": now.isoformat(), "html_content": body},
        ], "nextPageCursor": "abc"},
        {"results": [
            {"id": "4", "source_url": "https://blog.example.org/post", "title": "Other saved post",
             "category": "article", "location": "new", "saved_at": now.isoformat(), "html_content": body},
            {"id": "5", "source_url": "https://www.wsj.com/articles/old", "title": "Saved last week",
             "category": "article", "location": "new",
             "saved_at": (now - timedelta(days=7)).isoformat(), "html_content": body},
            {"id": "6", "parent_id": "1", "category": "highlight", "title": "a highlight"},
        ], "nextPageCursor": None},
    ]
    calls = []

    class Resp:
        status_code, headers = 200, {}
        def __init__(self, data): self.data = data
        def json(self): return self.data
        def raise_for_status(self): pass

    def fake_get(self, url, params=None, headers=None, timeout=None):
        calls.append(dict(params))
        assert headers["Authorization"] == "Token test-token" and params["withHtmlContent"] == "true"
        return Resp(pages[len(calls) - 1])

    monkeypatch.setattr(requests.Session, "get", fake_get)
    monkeypatch.setenv("READWISE_TOKEN", "test-token")
    cfg = Config(images=False, readwise=ReadwiseConfig(enabled=True, sections={
        "bloomberg.com": "Bloomberg", "the-ken.com": "The Ken", "wsj.com": "WSJ"}))
    arts = readwise.fetch_readwise(cfg, set())
    assert [(a.title, a.section, a.source) for a in arts] == [
        ("Full Bloomberg story", "Bloomberg", "Bloomberg"),
        ("Full Ken story", "The Ken", "The Ken"),
        ("Other saved post", "Saved", "blog.example.org"),
    ]
    assert calls[1]["pageCursor"] == "abc" and arts[0].word_count > 300


def test_podcast_emails_are_detected():
    from bhushir_daily.sources.inbox import is_podcast

    pod = ("<p>This week on the show we talk to a CEO about chips.</p>"
           "<p><a href='https://podcasts.apple.com/us/podcast/x/id1'>Listen now</a></p>")
    assert is_podcast("Odd Lots: The chip shortage returns", pod)
    assert is_podcast("New episode: markets", "<p>Short note.</p>")
    story = "<p>" + "A long newsletter essay about Gulf data centers. " * 80 + "</p>"
    assert not is_podcast("The Gulf's data-center race", story)


def test_newsletter_gets_link_to_full_article(tmp_path):
    from bhushir_daily.sources.inbox import fetch_inbox, original_link

    html = ("<p><a href='https://www.example-news.com/account/newsletters/tech'>Sign up</a></p>"
            "<p><a href='https://x.com/examplenews'>Follow</a></p>"
            "<p><a href='https://www.example-news.com/news/articles/2026-12-06/gulf-cloud?cmpid=nl'>Read the full story</a></p>")
    assert original_link(html, "example-news.com") == \
        "https://www.example-news.com/news/articles/2026-12-06/gulf-cloud?cmpid=nl"

    para = "<p>" + "Gulf cloud spending rose again this quarter as data centers expanded. " * 6 + "</p>"
    _eml(tmp_path, "nl", "Wire <noreply@news.example-wire.com>", "Gulf cloud race",
         f"{para}<p><a href='https://www.example-wire.com/news/gulf-cloud'>Read more</a></p>{para}")
    (a,) = fetch_inbox(_inbox_cfg(tmp_path), datetime.now(timezone.utc), set())
    assert a.url.startswith("email:") and a.web_link == "https://www.example-wire.com/news/gulf-cloud"
    assert a.web_host == "example-wire.com"


def test_source_links_render_read_on_link_but_body_stays_link_free(tmp_path):
    cfg = Config(title="Bhushir Daily", layout="by_source", section_order=["Bloomberg"],
                 links=False, source_links=True)
    a = _article("Newsletter story", "Bloomberg")
    a.url, a.link = "email:abc", "https://www.bloomberg.com/news/newsletters/x"
    head = Article(title="A Bloomberg headline here", url="https://www.bloomberg.com/news/articles/y",
                   source="Bloomberg", section="Bloomberg", html="<p>x</p>", summary="x", brief_only=True)
    out = build_epub([a, _article("Other", "Bloomberg")], cfg,
                     datetime(2026, 12, 6, 6, 30, tzinfo=ZoneInfo("Asia/Dubai")), 1, tmp_path / "p.epub",
                     briefs=[head])
    with zipfile.ZipFile(out) as z:
        pages = {n: z.read(n).decode() for n in z.namelist() if n.endswith(".xhtml")}
    article_page = next(v for v in pages.values() if "Newsletter story" in v and "article-body" in v)
    assert "Read the full article on bloomberg.com" in article_page
    assert 'href="https://www.bloomberg.com/news/articles/y"' in pages["EPUB/h00.xhtml"]
