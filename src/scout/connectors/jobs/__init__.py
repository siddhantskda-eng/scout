"""Job connectors (hiring signal). All free and keyless.

- Per-company job boards (Greenhouse, Lever, Ashby, Workable accounts): read for each
  board in the `job_board` table. `board_from_url` recognises a board link on a website.
- Cross-company job search (MyCareersFuture, Workable search): see `search.py`.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

from scout.connectors.base import Http, JobSource
from scout.connectors.jobs.ashby import Ashby
from scout.connectors.jobs.greenhouse import Greenhouse
from scout.connectors.jobs.lever import Lever
from scout.connectors.jobs.workable import Workable

SOURCES = {cls.name: cls for cls in (Greenhouse, Lever, Ashby, Workable)}

_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_RESERVED = {"embed", "api", "j", "jobs", "job", "v1", "v0", "careers", "search", "static"}


def job_sources(http: Http) -> dict[str, JobSource]:
    return {name: cls(http) for name, cls in SOURCES.items()}


def board_from_url(url: str) -> tuple[str, str] | None:
    """('greenhouse', 'acme') for a link to a supported public job board, else None.

    Recognised: boards.greenhouse.io/{slug} (also job-boards.*, and the embed form
    `?for={slug}`), jobs.lever.co/{slug}, jobs.ashbyhq.com/{slug},
    apply.workable.com/{slug} and {slug}.workable.com.
    """
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    host = parts.netloc.lower().split(":")[0]
    path = [p for p in parts.path.split("/") if p]
    first = path[0] if path else ""

    def ok(slug: str) -> bool:
        return bool(_SLUG.match(slug)) and slug.lower() not in _RESERVED

    if host in ("boards.greenhouse.io", "job-boards.greenhouse.io"):
        embed = parse_qs(parts.query).get("for", [""])[0]
        slug = embed if first == "embed" else first
        return ("greenhouse", slug) if ok(slug) else None
    if host == "jobs.lever.co":
        return ("lever", first) if ok(first) else None
    if host == "jobs.ashbyhq.com":
        return ("ashby", first) if ok(first) else None
    if host == "apply.workable.com":
        return ("workable", first) if ok(first) else None
    if host.endswith(".workable.com") and host.count(".") == 2:
        sub = host.split(".")[0]
        if sub not in ("www", "apply", "jobs", "help", "resources"):
            return ("workable", sub) if ok(sub) else None
    return None
