"""`scout doctor`: environment and connectivity checks."""

from __future__ import annotations

import sys
from collections.abc import Callable

import dns.exception
import dns.resolver
import httpx
from sqlalchemy import text

OK, WARN, FAIL = "✓", "!", "✗"

BOARD_SOURCES = {  # checked only when hiring.read_job_boards is on
    "Greenhouse API": "https://boards-api.greenhouse.io/v1/boards/okx/jobs?content=false",
    "Lever API": "https://api.lever.co/v0/postings/kpler?mode=json&limit=1",
    "Ashby API": "https://api.ashbyhq.com/posting-api/job-board/pavebank",
    "Workable API": "https://apply.workable.com/api/v1/widget/accounts/the-luxury-closet",
}
SOURCES = {
    "Workable job search": "https://jobs.workable.com/api/v1/jobs?query=product+manager"
                           "&location=Singapore",
    "MyCareersFuture": "https://www.mycareersfuture.gov.sg/",
}


async def run_checks(echo: Callable[[str], None]) -> bool:
    failures = 0

    def report(mark: str, name: str, detail: str = "") -> None:
        nonlocal failures
        failures += mark == FAIL
        echo(f" {mark} {name}{': ' + detail if detail else ''}")

    # Python
    v = sys.version_info
    version = f"{v.major}.{v.minor}.{v.micro}"
    report(OK if (v.major, v.minor) == (3, 12) else FAIL, "Python", version)

    # Config
    from scout.settings import Settings, config_path

    path = config_path()
    try:
        settings = Settings()
        if path.name == "config.yaml" and path.exists():
            report(OK, "Config", str(path))
        elif path.exists():
            report(WARN, "Config", f"using {path}; copy it to config.yaml to customise")
        else:
            report(WARN, "Config", "no config.yaml; using built-in defaults")
    except Exception as exc:
        report(FAIL, "Config", f"{path}: {exc}")
        return False

    # Database
    try:
        from scout.db.session import migrate

        settings.ensure_dirs()
        engine = migrate(settings.db_url)
        with engine.connect() as conn:
            mode = conn.execute(text("PRAGMA journal_mode")).scalar()
            rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        report(OK, "Database", f"{settings.db_path} (schema {rev}, journal {mode})")
        with engine.connect() as conn:
            boards: dict[str, int] = dict(conn.execute(text(
                "SELECT status, COUNT(*) FROM job_board GROUP BY status")).all())
        n = sum(boards.values())
        not_found = boards.get("not_found", 0)
        if not settings.hiring.read_job_boards:
            report(OK, "Job boards", f"{n} recorded, not read (hiring.read_job_boards: false)")
        else:
            report(OK if n else WARN, "Job boards",
                   f"{n} in the database ({not_found} not found)" if n else
                   "none yet: enrich adds boards linked from company websites")
    except Exception as exc:
        report(FAIL, "Database", repr(exc))

    # Sender details for the signature (PRD: drafts carry a real name and contact)
    if settings.sender.name.strip() and settings.sender.contact.strip():
        report(OK, "Sender", f"{settings.sender.name} (contact set)")
    else:
        report(WARN, "Sender", "set sender.name and sender.contact in config.yaml: every "
                              "draft's signature needs your real name and contact")

    # OpenAI key and models (needed from build step 4)
    if settings.openai_api_key and settings.openai_api_key.get_secret_value():
        report(OK, "OpenAI API key", "present")
    else:
        report(WARN, "OpenAI API key", "missing (needed from the founder stage onward)")
    if settings.models.small and settings.models.balanced:
        report(OK, "Models", f"small={settings.models.small}, balanced={settings.models.balanced}")
        missing = [m for m in (settings.models.small, settings.models.balanced)
                   if m not in settings.prices_usd_per_1m_tokens]
        if missing:
            report(WARN, "Prices", f"no price for {', '.join(missing)}: costs would show 0")
        else:
            report(OK, "Prices", "set for both models (check OpenAI's pricing page if stale)")
        ws = settings.web_search
        if ws.founders or ws.find_websites:
            fee = settings.tool_prices_usd_per_1k_calls.get("web_search")
            uses = [u for u, on in (("founders", ws.founders), ("websites", ws.find_websites))
                    if on]
            report(OK if fee else WARN, "Web search",
                   f"on for {' and '.join(uses)}; "
                   + (f"USD {fee:.2f} per 1,000 searches" if fee else
                      "no tool_prices_usd_per_1k_calls.web_search: search fees would show 0"))
        else:
            report(OK, "Web search", "off")
    else:
        report(WARN, "Models", "not set in config.yaml (needed from the founder stage onward)")

    # JavaScript rendering (Playwright) for pages built by scripts
    if settings.fetch.render_js_when_empty or settings.fetch.js_hosts:
        try:
            from playwright.async_api import async_playwright

            async with async_playwright() as p:
                browser = await p.chromium.launch()
                await browser.close()
            report(OK, "JavaScript pages", "Playwright Chromium ready")
        except ImportError:
            report(WARN, "JavaScript pages", "Playwright missing: run `uv sync`")
        except Exception as exc:
            report(WARN, "JavaScript pages", f"{type(exc).__name__}: run "
                                             "`uv run playwright install chromium`")

    # DNS (MX lookups)
    try:
        resolver = dns.resolver.Resolver()
        resolver.lifetime = 5
        answer = resolver.resolve("gmail.com", "MX")
        report(OK, "DNS MX lookup", f"{len(answer)} MX records for gmail.com")
    except (dns.exception.DNSException, OSError) as exc:
        report(FAIL, "DNS MX lookup", type(exc).__name__)

    # Sources, checked through the same robots-aware client the pipeline uses
    from datetime import UTC, datetime, timedelta

    from scout.connectors.base import Http
    from scout.connectors.news.google_news import GoogleNews

    board_checks: dict[str, str] = BOARD_SOURCES if settings.hiring.read_job_boards else {}
    checks = {**board_checks, **SOURCES, **{f"RSS {u}": u for u in settings.news.feeds}}
    since = datetime.now(UTC).date() - timedelta(days=30)
    for q in settings.news.google_news_queries:
        checks[f"Google News '{q}'"] = GoogleNews(Http(), q).url(since)
    http = Http(rps=5, retries=0)
    try:
        for name, url in checks.items():
            try:
                resp = await http.request("GET", url)
            except httpx.HTTPError as exc:
                report(WARN, name, type(exc).__name__)
                continue
            if resp is None:
                report(WARN, name, "disallowed by robots.txt: skipped by the pipeline")
            else:
                report(OK if resp.status_code < 400 else WARN, name, f"HTTP {resp.status_code}")
    finally:
        await http.aclose()

    echo("")
    echo("All required checks passed." if not failures else f"{failures} check(s) failed.")
    return failures == 0
