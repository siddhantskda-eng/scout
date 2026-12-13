"""Local news store: every news item read, with the extracted FundingEvent and verdict.

One JSON file per article under data/cache/news/. It saves re-extracting the same article
on every run (keyed by prompt version) and feeds the founder agent's `search_news` tool.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from scout.connectors.base import NewsItem
from scout.entities import same_company


class NewsStore:
    def __init__(self, data_dir: Path) -> None:
        self.dir = data_dir / "cache" / "news"
        self.dir.mkdir(parents=True, exist_ok=True)

    def _path(self, url: str) -> Path:
        return self.dir / f"{hashlib.sha256(url.encode()).hexdigest()[:32]}.json"

    def get(self, url: str, prompt_version: str) -> dict[str, Any] | None:
        p = self._path(url)
        if not p.exists():
            return None
        rec: dict[str, Any] = json.loads(p.read_text())
        return rec if rec.get("prompt_version") == prompt_version else None

    def put(self, item: NewsItem, *, prompt_version: str, article_text: str,
            text_source: str, event: dict[str, Any] | None, verdict: str) -> None:
        rec = {"item": asdict(item), "prompt_version": prompt_version,
               "article_text": article_text, "text_source": text_source,
               "event": event, "verdict": verdict}
        p = self._path(item.url)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False))
        tmp.replace(p)

    def search(self, company: str, limit: int = 10) -> list[dict[str, Any]]:
        """Stored items whose extracted company matches, or whose title names it."""
        hits = []
        for p in sorted(self.dir.glob("*.json")):
            try:
                rec = json.loads(p.read_text())
            except ValueError:
                continue
            event = rec.get("event") or {}
            title = rec["item"]["title"]
            if (event.get("company") and same_company(event["company"], company)) or \
                    company.lower() in title.lower():
                hits.append({"title": title, "url": rec["item"]["url"],
                             "date": rec["item"]["published_at"],
                             "summary": rec["item"]["text"][:500]})
        return hits[:limit]
