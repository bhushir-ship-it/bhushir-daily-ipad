from __future__ import annotations

import logging

import requests

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0 Safari/537.36 BhushirDaily/1.0"
)
MAX_IMAGE_BYTES = 8 * 1024 * 1024


def session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
    return s


def make_image_fetcher(s: requests.Session):
    def fetch(url: str) -> bytes | None:
        try:
            r = s.get(url, timeout=20, stream=True)
            r.raise_for_status()
            if not r.headers.get("Content-Type", "image/").startswith("image/"):
                return None
            data = r.raw.read(MAX_IMAGE_BYTES + 1, decode_content=True)
            return None if len(data) > MAX_IMAGE_BYTES else data
        except requests.RequestException as e:
            log.debug("image %s failed: %s", url, e)
            return None

    return fetch
