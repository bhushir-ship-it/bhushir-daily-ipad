# Bhushir Daily

**iPad mini edition.** This repo is the colour edition of Bhushir Daily, read in the Kindle
app on an iPad mini. It started as a copy of the e-ink `bhushir-daily` and differs in:

- colour photos at iPad resolution (`color_images`, `max_image_width: 1400`), including the
  images in paid Substack and Bloomberg newsletter emails
- no links out to websites anywhere (`links: false`): distraction-free reading
- a colour theme (`theme: color`): section colour bands, the lead story's photo on the
  front page, and a colour date-first cover
- a colour markets page (`markets.style: color`): green/red changes and a 3-month chart per
  ticker, from the Google Sheet "Bhushir Daily iPad – Markets" (it has a History column)
- `KINDLE_EMAIL` is the iPad Kindle app's Send-to-Kindle address; it runs as its own
  container (`bhushir-daily-ipad`)


A personal morning newspaper for Kindle. Every morning it gathers the day's stories
from Bloomberg, Gulf and Indian news sites, economics and AI writers, long-form
magazines and your Substacks. It picks what fits a 30-minute read and typesets it
as a newspaper-style EPUB under the "Bhushir Daily" masthead. Then it emails the
EPUB to your Kindle.

What you get on the device:

- A cover for the library grid with the masthead, date, edition number and top headlines
- A front page: the lead story, then headlines by section (Middle East, India,
  Economy & Markets, Tech & AI, Ideas & Long Reads) and the "In brief" list
- A markets page: your holdings and Gulf, India and US benchmarks with the last
  close, day, 1-month and 3-month change
- Full articles, one per page, with grayscale images for e-ink
- One long read (5 to 10 minutes) from a long-form source
- "In brief": the next best stories as a headline and two lines, linking to the original

Nothing is sent twice: URLs that went out are remembered for 30 days in `state/seen.json`.

## The editor and the 30-minute budget

The app fetches far more stories than it prints, usually 150 to 250 candidates. It
scores each one by the source's `priority` (1 to 5), how strongly it matches your
`interests` keywords (headline hits count triple) and how recent it is. Bloomberg
stories also get a nudge from Bloomberg's own section (`section_bonus`). Sources
marked `auto_section` file each story under the interest it matches best, so a
Bloomberg story about Aramco lands in Middle East.

It then fills `budget.total_minutes` (230 words a minute):

1. the markets page (`markets_minutes`)
2. one long read from a `longform` source, between the min and max length
3. full articles, taking turns across sections in `section_order`, best first,
   within each section's cap in `section_minutes`. Pieces longer than
   `max_article_minutes` and short teasers are never printed in full.
4. "In brief": the best of the rest, at most `briefs_per_section` per section

To change what you get, raise or lower a source's `priority`, add words to
`interests`, or change the minutes. The log line `editor: N candidates -> ...`
shows each morning's result.

## How it works

```
RSS feeds (news, writers, Substacks) --\
                                         >-- editor (score, 30-min budget) --> EPUB --> Gmail --> Kindle
Calibre "Bloomberg" recipe -------------/                    ^
Yahoo Finance prices --> markets page -----------------------/
```

| Piece | File |
|---|---|
| Feed fetching, full-text extraction for teaser feeds, paywall detection | `bhushir_daily/sources/rss.py` |
| Bloomberg, via Calibre's `ebook-convert Bloomberg.recipe` | `bhushir_daily/sources/bloomberg.py` |
| Scoring, sections and the reading budget | `bhushir_daily/editor.py` |
| Markets page and trend lines | `bhushir_daily/markets.py` |
| HTML cleanup and e-ink image conversion | `bhushir_daily/clean.py` |
| Newspaper layout, cover, EPUB packaging | `bhushir_daily/epub.py`, `bhushir_daily/templates/` |
| Send to Kindle | `bhushir_daily/mailer.py` |

### Markets data

Prices come from Yahoo Finance's public chart data, with no account or key needed.
Symbols are fetched one at a time with retries. The last good price for each is
saved in `state/markets.json`. If Yahoo throttles or is down, the page shows saved
prices marked with `*` and their date. After three failures in a row the app stops
asking Yahoo for that morning so the paper isn't delayed. A symbol Yahoo doesn't
recognise is named in the log; look it up on finance.yahoo.com and fix it in
`markets.groups`.

### A note on Bloomberg

Bloomberg blocks automated logins, so this uses Calibre's community-maintained
Bloomberg recipe, which is what [KindleEar](https://github.com/RXUARJ/KindleEar) and
Calibre's own "Fetch news" feature use. That recipe does **not** log in with your
subscription. Current versions read the story list and article text that Bloomberg
serves to its mobile app, about 130 stories a day across Markets, Finance, Economics,
Technology, AI, Politics, Opinion and more. Bloomberg has no Middle East or India
section there, so the editor picks the relevant stories by your `interests`. When Bloomberg changes its site the recipe breaks
until Calibre ships a fix, so keep Calibre up to date. If it fails, the paper still
goes out with everything else and the log says why.

Install Calibre from https://calibre-ebook.com/download rather than your Linux
distribution's package; distro builds are often a year or more behind on recipes.

## Setup

Needs Python 3.10+ and Calibre (for Bloomberg).

```bash
git clone git@github.com:<you>/bhushir-daily.git ~/bhushir-daily
cd ~/bhushir-daily
python3 -m venv .venv
.venv/bin/pip install -e .
cp config.example.yaml config.yaml
cp .env.example .env
```

Then:

1. In `config.yaml`, set `timezone` and replace the example feeds with yours. A Substack
   publication's feed is its URL plus `/feed`, e.g. `https://www.noahpinion.blog/feed`.
   Most newsletter platforms (Ghost, Beehiiv, Buttondown, WordPress) also publish `/feed`
   or `/rss`.
2. In `.env`, fill in:
   - `KINDLE_EMAIL`: your Send-to-Kindle address, from Amazon > Manage Your Content and
     Devices > Preferences > Personal Document Settings.
   - `SMTP_USER` and `SMTP_PASSWORD`: a Gmail address and a Gmail
     [app password](https://myaccount.google.com/apppasswords) (needs 2-Step Verification).
3. On that same Amazon page, add `SMTP_USER` to the Approved Personal Document E-mail List.
   Without this Amazon silently drops the email.

Try it without sending:

```bash
.venv/bin/python -m bhushir_daily --no-send --ignore-seen
```

The EPUB lands in `output/`. Open it in Calibre's viewer or Apple Books to check it,
then send one for real:

```bash
.venv/bin/python -m bhushir_daily
```

### Your Substack subscriptions

If you read Substack in the app you may not know every publication's URL. The
importer asks Substack for your subscription list and prints it as `feeds:` entries:

1. On a computer, log in at https://substack.com in Chrome, Edge or Firefox.
2. Open developer tools (F12, or Cmd+Option+I on a Mac) and go to
   Application > Cookies > https://substack.com (Firefox: Storage > Cookies).
3. Copy the value of the cookie named `substack.sid`. It starts with `s%3A`.
4. Put it in `.env`: `SUBSTACK_COOKIE=substack.sid=s%3A...`
5. Run the importer and paste its output over the `feeds:` list in `config.yaml`:

```bash
.venv/bin/python -m bhushir_daily.substack_import --check
```

Delete any publications you don't want in the paper. The importer uses Substack's
private API, which can change; if it prints nothing useful, run it with `--raw` and
look at the response, or open substack.com > Settings and copy publication URLs by hand.
Any publication's feed is its homepage URL plus `/feed`.

The same cookie also lets paid posts into the paper. Without it, paid posts are
skipped with a log line. Feeds marked `cookie_env: SUBSTACK_COOKIE` send it. Treat the
cookie like a password: it logs in as you. It lasts months; if paid posts start
getting skipped, copy a fresh one.

## Running on a Synology NAS (Docker)

The recommended home: the NAS is always on, and the Docker image bundles Python and
the latest Calibre, so nothing is installed on DSM itself. Needs a model that supports
**Container Manager** (most Intel/AMD "+" models, e.g. DS224+, DS923+).

The container stays running and publishes every day at 06:30 in the config's time
zone (Asia/Dubai). Logs and EPUBs stay on the NAS.

### One-time setup

1. **Install Container Manager.** DSM > Package Center > search "Container Manager" > Install.
2. **Make a folder for it.** File Station > `docker` shared folder (create it if
   missing) > Create folder `bhushir-daily`.
3. **Put the code in it.** On GitHub, open this repo > green **Code** button >
   **Download ZIP**. Unzip it on your Mac and upload the *contents* of the unzipped
   folder (Dockerfile, docker-compose.yml, bhushir_daily/ and the rest) into
   `docker/bhushir-daily`.
4. **Create your two settings files** in that same NAS folder:
   - `config.yaml`: a copy of `config.example.yaml`. It already has your feeds and
     time zone, so no edits are needed to start.
   - `.env`: a copy of `.env.example` with your Kindle address, Gmail address and
     Gmail app password filled in (see "Setup" above for where to find each).

   Tip: Finder hides files whose names start with a dot. Edit `.env` on your Mac,
   press Cmd+Shift+. in Finder to see it, and upload it. Or install DSM's
   **Text Editor** package and edit it on the NAS directly.
5. **Create the project.** Container Manager > **Project** > **Create**:
   - Project name: `bhushir-daily`
   - Path: `/docker/bhushir-daily`
   - Source: "Use existing docker-compose.yml"

   Click through to **Done**. The first build downloads Calibre and takes 5 to 10
   minutes. When it's finished, the project shows as running.

### Send a test paper now

Container Manager > **Container** > `bhushir-daily` > **Action** > **Open terminal**
(or the Terminal tab under Details) > **Create** > **bash**, then type:

```bash
python -m bhushir_daily --config /data/config.yaml --ignore-seen
```

It takes a minute or two (Bloomberg is the slow part). The paper should reach your
Kindle a few minutes later. If it doesn't, check the output in that terminal.

### Day to day

- **Logs:** Container Manager > Container > `bhushir-daily` > Details > **Log**. Each
  morning shows the article count, or the reason something failed.
- **Changing feeds:** edit `config.yaml` on the NAS. It's re-read every morning, so no
  restart is needed.
- **Updating the code or Calibre** (for example when the Bloomberg recipe breaks):
  upload the new code over the old files, then Container Manager > Project >
  `bhushir-daily` > Action > **Build**. Rebuilding also fetches the newest Calibre.
- Past papers are kept in `docker/bhushir-daily/output/`.

## Running every morning (on a Mac or Linux computer instead)

`run.sh` uses the repo's `.venv`, adds Calibre's usual install locations to `PATH`, and
appends output to `logs/YYYY-MM.log`. Pick one scheduler:

**Linux with systemd** (handles sleep and reboots, recommended):

```bash
mkdir -p ~/.config/systemd/user
cp deploy/bhushir-daily.service deploy/bhushir-daily.timer ~/.config/systemd/user/
# edit the time zone in the .timer file and the path in the .service file if needed
systemctl --user daemon-reload
systemctl --user enable --now bhushir-daily.timer
loginctl enable-linger "$USER"   # keep running while you're logged out
systemctl --user list-timers bhushir-daily.timer
```

**Any Unix with cron:** paste `deploy/crontab.txt` into `crontab -e` with your path.

**macOS:** copy `deploy/com.bhushir.daily.plist` to `~/Library/LaunchAgents/`, fix the
path, and `launchctl load` it. If the Mac is asleep at 6:30 it runs on wake.

Bloomberg takes a minute or two via Calibre, so the paper usually arrives a few
minutes after the scheduled time.

## Configuration reference

See `config.example.yaml`. Each feed accepts:

| Key | Default | Meaning |
|---|---|---|
| `url` | required | RSS/Atom feed URL |
| `name` | feed title | Source name shown in bylines |
| `section` | `Newsletters` | Front-page section |
| `max_articles` | 3 | Newest N posts per run |
| `full_text` | true | Fetch the web page when the feed only has a teaser |
| `cookie_env` | none | Env var with a `Cookie` header (paid Substacks) |

Global options include `lookback_hours` (default 26), `images` (set `false` for a
smaller text-only paper), and `section_order`.

Command line flags: `--no-send`, `--no-bloomberg`, `--ignore-seen`, `--no-save`, `--verbose`.

## Development

```bash
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest
```

## Prior art

- [goosepaper](https://github.com/j6k4m8/goosepaper): a daily newspaper PDF for reMarkable,
  from RSS, Wikipedia, weather and more. The newspaper-for-e-ink idea comes from here.
- [rsspub](https://github.com/SirRon99/rsspub): RSS to a daily EPUB with Send-to-Kindle email.
- [KindleEar](https://github.com/RXUARJ/KindleEar): Calibre recipes delivered to Kindle on a schedule.
