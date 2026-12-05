"""Remembers which articles already went out, so nothing appears twice."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

KEEP_DAYS = 30


class State:
    def __init__(self, path: Path):
        self.path = path
        data = json.loads(path.read_text()) if path.exists() else {}
        self.seen: dict[str, str] = data.get("seen", {})
        self.edition: int = data.get("edition", 0)

    def seen_urls(self) -> set[str]:
        return set(self.seen)

    def mark(self, urls: list[str], when: datetime) -> None:
        for u in urls:
            self.seen[u] = when.astimezone(timezone.utc).isoformat()

    def next_edition(self) -> int:
        return self.edition + 1

    def save(self, edition: int) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)
        self.seen = {u: t for u, t in self.seen.items() if datetime.fromisoformat(t) >= cutoff}
        self.edition = edition
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"edition": self.edition, "seen": self.seen}, indent=1))
        tmp.replace(self.path)
