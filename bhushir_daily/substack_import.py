"""List the Substacks you subscribe to and print them as config.yaml feeds.

    python -m bhushir_daily.substack_import            # reads SUBSTACK_COOKIE from .env
    python -m bhushir_daily.substack_import --check    # also test each feed

Needs your substack.sid cookie (see README, "Paid Substacks"). The same cookie
lets the paper include paid posts, so paid subscriptions get
`cookie_env: SUBSTACK_COOKIE`.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

from .http import session

SELF_API = "https://substack.com/api/v1/user/profile/self"
PROFILE_API = "https://substack.com/api/v1/user/{handle}/public_profile"
FREE_STATES = {"free_signup", "free", None, ""}


def fetch_subscriptions(cookie: str) -> dict:
    """Your handle from /user/profile/self, then the subscriptions on your profile.

    (The older /api/v1/subscriptions endpoint now answers 400.)
    """
    s = session()
    s.headers["Cookie"] = cookie if "=" in cookie else f"substack.sid={cookie}"
    r = s.get(SELF_API, timeout=30)
    if r.status_code in (401, 403):
        raise SystemExit("Substack rejected the cookie (expired or copied wrong). "
                         "Log in at substack.com and copy substack.sid again.")
    r.raise_for_status()
    me = r.json()
    handle = me.get("handle") or me.get("slug")
    r = s.get(PROFILE_API.format(handle=handle), timeout=30)
    r.raise_for_status()
    profile = r.json()
    if not profile.get("subscriptions") and me.get("subscriptions"):
        profile["subscriptions"] = me["subscriptions"]
    return profile


def parse(data: dict) -> list[dict]:
    """Return [{name, url, paid}] from a public_profile response.

    Each entry in `subscriptions` holds a `publication` (name, subdomain,
    custom_domain) and a `membership_state` such as free_signup or subscribed.
    """
    out, seen = [], set()
    for sub in data.get("subscriptions") or []:
        pub = sub.get("publication") or sub
        domain = pub.get("custom_domain") or (
            f"{pub['subdomain']}.substack.com" if pub.get("subdomain") else None)
        if not domain or domain in seen:
            continue
        seen.add(domain)
        out.append({
            "name": pub.get("name") or domain,
            "url": f"https://{domain}/feed",
            "paid": sub.get("membership_state") not in FREE_STATES,
        })
    return sorted(out, key=lambda p: p["name"].lower())


def check_feed(url: str) -> str:
    try:
        r = session().get(url, timeout=20)
        return "ok" if r.ok and b"<rss" in r.content[:2000] else f"HTTP {r.status_code}"
    except requests.RequestException as e:
        return type(e).__name__


def to_yaml(pubs: list[dict], cookie_env: str, statuses: dict[str, str] | None = None) -> str:
    lines = ["feeds:"]
    for p in pubs:
        note = f"   # {statuses[p['url']]}" if statuses and statuses[p["url"]] != "ok" else ""
        lines += [
            f"  - url: {p['url']}{note}",
            f"    name: {json.dumps(p['name'])}",
            "    section: Substack",
            "    max_articles: 1",
        ]
        if p["paid"]:
            lines.append(f"    cookie_env: {cookie_env}   # paid subscription")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--env-file", default=".env")
    ap.add_argument("--cookie-env", default="SUBSTACK_COOKIE")
    ap.add_argument("--check", action="store_true", help="fetch each feed to confirm it works")
    ap.add_argument("--raw", action="store_true", help="print the raw API response (debugging)")
    args = ap.parse_args(argv)

    load_dotenv(Path(args.env_file))
    cookie = os.environ.get(args.cookie_env)
    if not cookie:
        print(f"Set {args.cookie_env} in {args.env_file} first (see README).", file=sys.stderr)
        return 1

    data = fetch_subscriptions(cookie)
    if args.raw:
        print(json.dumps(data, indent=2))
        return 0
    pubs = parse(data)
    if not pubs:
        print("No subscriptions found. Run with --raw and check the response.", file=sys.stderr)
        return 1
    statuses = {p["url"]: check_feed(p["url"]) for p in pubs} if args.check else None
    print(f"# {len(pubs)} Substack subscriptions. Paste into config.yaml, then delete the ones "
          "you don't want in the paper.")
    print(to_yaml(pubs, args.cookie_env, statuses))
    return 0


if __name__ == "__main__":
    sys.exit(main())
