# Scout: Engineering Architecture

Status: frozen 7 Dec 2026, amended 9 Dec 2026 with owner-approved changes · Implements PRD.md and DESIGN.md

**Changes since freeze (approved by the owner, 7–9 Dec 2026)**

- New connector `connectors/jobs/search.py` and stage helper `stages/job_search.py`: MyCareersFuture and Workable cross-company search, with an agency filter. Discover items gain `search:<source>` keys.
- New `stages/company_size.py`: a balanced-model size estimate, cached in `data/cache/company_size.json` for 90 days. Enrich uses it only when the website gives no headcount. Open-role counts are no longer a size input. There is a new 500+ band.
- Founders stage: skips size bands in `founders.skip_size_bands` (any confidence), unknown sizes (`founders.require_known_size`), recruitment firms, and companies that already have founders. Emails and drafts also skip those bands.
- `v_results` hides people at 500+ companies (migration 0007). Draft status uses a priority order (0005). `llm_call.item_key` records cost per company (0006).
- Runner: `RunParams.stop_after` (enrich or emails), `continue_run`, `resume_run`, `redraft(person_ids)`. CLI gains `continue` and `run --stop-after`.
- Export writes approved drafts only. The UI downloads the filtered table separately.
- Entity resolution: domain, then UEN, then name. A domain held by another company is never reassigned.
- 9 Dec 2026: the seed file `seeds/companies.csv` was removed (it was only a reference) and `settings.seeds_path` with it. The per-company job-board connectors (Greenhouse, Lever, Ashby, Workable) stay. The boards they read now live in a new `job_board` table (migration 0008). It was filled from the boards earlier runs read, and enrich adds any board linked from a company's website.
- 10 Dec 2026: reading jobs from companies' own Greenhouse, Lever, Ashby and Workable boards is switched off (`hiring.read_job_boards: false`). The boards stayed separate from the news and job-search companies, so hiring now comes from MyCareersFuture and Workable search only. The board code and the `job_board` table are kept, and enrich still records board links; set the switch to true to read boards again.
- 11 Dec 2026: CEO fallback. When no fetched page names a founder, the founder search keeps the one person a page names as the company's CEO, chief executive or managing director. The quote must contain the name and that title. The person is stored with `role = ceo`, shown as "founder not confirmed", and drafts never call them a founder. A named founder always wins over a CEO.
- 11 Dec 2026: OpenAI web search, plus three smaller fixes. Most small companies' own websites name nobody, and companies from job search have no stored news.
  - The founder agent can now use OpenAI's built-in web search through the same OpenAI key (`web_search.founders`, at most 2 searches per company). It may fetch the pages the search returns. Search answers are only leads: the evidence quote must still come from a page Scout fetched itself, with robots.txt respected. LinkedIn and other login-walled or social sites are blocked.
  - Long pages reach the model as their start plus the passages that mention founders or a CEO.
  - The agent's tool-call cap rises from 6 to 8 (`founders.max_tool_calls`).
  - The agent is told the brand name the website uses when it differs from the stored name, for example Svava Technologies → Syfe.
  - Pages whose plain HTML has almost no text are rendered with Playwright (`fetch.render_js_when_empty`).
  - When enrich finds no website, web search is the last fallback (`web_search.find_websites`). A result is accepted only if the homepage title or the domain matches the company name, and answers are cached for 30 days.
  - Search fees go in `tool_prices_usd_per_1k_calls`: $10 per 1,000 searches, confirmed 11 Dec 2026. They count toward run cost and the budget.
- 27 Dec 2026: funded companies only.
  - Job search (MyCareersFuture, Workable) is switched off with `signals.hiring: false`. The code stays and can be switched back on. Discover, enrich, founders and drafts then work only on companies with a funding round. Drafts use only the funding angle.
  - Companies found only through job listings stay in the database but are hidden from Results, drafts to review and export.
  - New funding sources, checked 27 Dec 2026: robots.txt allows each one, and no terms forbidding automated reading were found. e27's terms forbid republishing its content elsewhere; Scout only reads it.
    - WordPress site search over the whole lookback (`news.search_sites`): e27, TechNode Global, Fintech News Singapore, Fintech News Middle East and Vulcan Post.
    - RSS feeds: Tech Collective and Digital News Asia.
    - Business Times is left out: SPH Media's terms forbid any automated access.
  - Full posts from site search that name no Singapore or UAE place are skipped before the model reads them. A 12-month live check found ~1,800 articles for the model on the first run (about $0.75 once, then cached).
  - An unnamed round (no seed or Series label) counts as stage `undisclosed` when its stated amount is under `signals.undisclosed_round_max_usd` ($30M). Rounds with no amount, or named as late stage (pre-IPO, growth, Series C+), stay out.
- Google News queries are off by default (robots.txt). Not used: Wikidata API and SPARQL, Wikipedia REST, search-engine results pages, LinkedIn, all disallowed by robots.txt.

## Overview

Scout is a single-user, local-first Python app: a Streamlit UI on top of a six-stage pipeline that writes to one SQLite file. It has no server, no queue and no cloud database, so a user can clone it and run it in minutes.

**Scope.** Discover companies (free funding news, public job boards and cross-company job search), enrich them, find founders with an LLM agent, generate `first_name@domain` emails, draft two outreach emails per founder, and show everything in a table for review and CSV export. Sending, reply tracking and paid data sources are out of scope.

**Principles**

1. **Deterministic first, LLM second.** Code fetches, parses, matches and builds emails; the LLM only reads unstructured text and writes drafts.
2. **Every fact has a source.** Any field derived from the web stores its source URL and, for LLM output, the quoted evidence span.
3. **Stages are idempotent and resumable.** Re-running a stage never duplicates rows; a crash resumes from the last finished item.
4. **One core, two front ends.** The UI and the CLI call the same `pipeline` service; neither contains business logic.
5. **Adapters at the edges.** Each data source and the LLM provider sit behind a small interface, so they can be swapped or mocked in tests.

**Key decisions**

| Decision | Choice | Alternatives considered |
| --- | --- | --- |
| Language | Python 3.12 | TypeScript (weaker scraping and data tooling) |
| UI | Streamlit, multipage | FastAPI + HTMX (more code), React (overkill for one user) |
| Storage | SQLite via SQLModel, WAL mode | Postgres (needs a server), CSV files (no integrity) |
| Background runs | One worker thread per run, progress in the DB | Celery or RQ (needs Redis) |
| HTTP | httpx (async) with per-host rate limits | requests (no async) |
| HTML parsing | selectolax; trafilatura for article text | BeautifulSoup (slower) |
| LLM | OpenAI Responses API via the official Python SDK, Pydantic structured outputs | Raw JSON prompting (fragile) |
| Packaging | uv, `pyproject.toml`, single `scout` entry point | Poetry |

## System diagram

```mermaid
flowchart TB
  CLI["CLI (Typer)<br/>run, continue, stage, export, eval, demo"] --> R
  UI["Streamlit UI<br/>Run, Results, Offer pages"] --> R
  UI --> DB
  R["Pipeline runner<br/>worker thread, progress rows, resume, budget guard"] --> S1
  R --> DB
  subgraph Stages
    S1[Discover] --> S2[Enrich] --> S3[Founders] --> S4[Emails] --> S5[Draft] --> S6[Export]
  end
  Stages --> C[Connectors<br/>jobs, RSS, web]
  Stages --> L[LLM client<br/>schemas, agent]
  Stages --> E[Email rule<br/>first_name + MX]
  Stages --> D[Drafting<br/>writer, checker]
  Stages --> DB[(SQLite<br/>data/scout.db, WAL, v_results)]
  C -.-> W[Public web: ATS APIs, job search, news, ACRA]
  L -.-> O[OpenAI API]
  E -.-> N[DNS MX lookups]
  D -.-> F[offer.md, local, versioned]
```

The UI and CLI both start runs through the pipeline runner; stages call shared services, and only connectors, the LLM client and the email rule reach the network.

## Repository layout

One package, `scout`, with layers that only import downward: `ui` and `cli` call `pipeline`; `pipeline` calls `stages`; stages call `connectors`, `llm`, `emails`, `drafting` and `db`.

```
scout/
  pyproject.toml            # uv project, entry point: scout = scout.cli:app
  config.example.yaml       # markets, keywords, ICP weights, models, limits
  offer.example.md          # template for the user's offer
  .env.example              # OPENAI_API_KEY only
  src/scout/
    cli.py                  # Typer: run, continue, stage, ui, export, eval, demo, doctor, purge
    settings.py             # Pydantic Settings: config.yaml + env
    pipeline/
      runner.py             # runs stages, writes run + progress rows
      registry.py           # ordered stage list and dependencies
    stages/
      discover.py  enrich.py  founders.py  emails.py  draft.py  export.py
      funding.py            # funding-news items for discover
      job_search.py         # cross-company job search items for discover, agency filter
      company_size.py       # balanced-model size estimate, cached 90 days
    connectors/
      base.py               # Source protocols, records, rate limiter
      jobs/greenhouse.py  lever.py  ashby.py  workable.py   # per-company boards
      jobs/__init__.py      # job_sources(), board_from_url(): spot a board link
      jobs/search.py        # MyCareersFuture search + employer profiles, Workable job search
      news/rss.py  google_news.py
      registry/acra.py      # data.gov.sg ACRA dataset
      web/fetcher.py  robots.py  extract.py
    llm/
      client.py             # OpenAI wrapper: parse(), agent(), cost meter
      schemas.py            # Pydantic output models
      prompts/              # versioned .md prompt files
      agent.py              # founder agent loop and tools
    emails/
      generate.py           # first_name@domain rule
      mx.py                 # dnspython MX lookup with cache
    drafting/
      offer.py              # load, save, version offer.md
      writer.py  checker.py # draft + fact-check
    db/
      models.py             # SQLModel tables
      session.py            # engine, WAL, migrations bootstrap
      repo.py               # upserts and queries used by stages and UI
    ui/
      app.py                # Streamlit entry, sidebar nav
      pages/run.py  results.py  offer.py
      components/table.py  detail_panel.py
  data/                     # gitignored: scout.db, offer.md, offers/, cache/, exports/, logs/
  evals/                    # labeled sets + eval runner
  tests/                    # unit, connector fixtures, end-to-end
  docs/                     # architecture, compliance, setup
```

## Pipeline runner and stage contracts

A run is a row in `run`; each stage processes only the items that are not yet done for its current version, so any stage can be re-run alone from the UI's Re-run button.

**Stage interface**

```python
class Stage(Protocol):
    name: str                 # "discover", "enrich", ...
    version: str              # bump to force reprocessing
    depends_on: list[str]
    def pending(self, db, run) -> Iterable[ItemKey]: ...
    async def process(self, item: ItemKey, ctx: StageContext) -> StageResult: ...
```

`StageContext` carries the settings, an `httpx.AsyncClient`, the LLM client, the DB session factory, a cost meter and a progress callback. `StageResult` is `ok | skipped | failed` plus counts and an error message.

**Runner behaviour**

1. `pipeline.start_run(params)` inserts a `run` row (markets, signals, lookback, status `running`) and starts one worker thread with its own asyncio loop.
2. Stages run in registry order. Inside a stage, items run concurrently with an `asyncio.Semaphore` (default 8) and per-host rate limits.
3. After each item the stage upserts its output and a `stage_item` row (`run_id, stage, item_key, status, version, error`). This is the resume point.
4. Progress (`done / total`, counts, cost so far) is written to `run_stage` every second; the UI polls it.
5. A failed item is retried twice with exponential backoff, then marked `failed` and skipped; the run continues. The UI lists failures per stage.
6. Cancel sets `run.cancel_requested`; stages check it between items.
7. Budget guard: if the run's OpenAI cost passes `limits.max_usd_per_run`, LLM stages stop and the run ends `stopped_budget`.
8. Stop after: `RunParams.stop_after` (`enrich` or `emails`) ends the run after that stage. `continue_run(run_id, stop_after)` runs the stages it left out. `resume_run(run_id, stop_after)` restarts a cancelled, interrupted or budget-stopped run (`RESUMABLE`) from its `stage_item` rows.
9. Each LLM call is tagged with the current item key (a `ContextVar`), so `llm_call.item_key` gives cost per company.

**Stage contracts**

| Stage | Reads | Writes | Item key | LLM |
| --- | --- | --- | --- | --- |
| discover | config (markets, signals, lookback), `job_board`, connectors | `company`, `signal`, `job_posting`, `job_board` (status, company link) | `news:<feed>`, `wp:<site>`, `search:<source>` (only while `signals.hiring` is true) or, with `hiring.read_job_boards`, `<ats>:<slug>` (one per board) | Small model: classify and extract funding news; ambiguous PM titles |
| enrich | `company`, `job_board` | `company` (domain, careers_url, size band, ICP score), `job_board` (boards linked from the site), `page_cache` | company id | Small model when website size evidence conflicts; balanced model for size when the website has none (cached) |
| founders | `company`, cached pages, news | `person` (with evidence) | company id; only companies known to be under 500, not recruiters, without founders | Balanced model agent |
| emails | `person`, `company.domain` | `email_address` | person id; skips companies in `founders.skip_size_bands` | None |
| draft | `person`, `signal`, `offer_version` | `draft` (2 variants) | `<person id>:<offer version id>`; skips do-not-contact, decided founders and skipped size bands | Balanced model to write, small model to fact-check |
| export | approved `draft` rows via `v_results` | CSV + text file in `data/exports/` | none (not a pipeline stage; run from Results or `scout export`) | None |

The draft stage keys on the offer version, so saving a new `offer.md` makes rows eligible for redrafting without touching other stages.

## Data model

One SQLite file, `data/scout.db`, in WAL mode so the UI can read while a run writes. Tables are SQLModel classes; schema changes go through Alembic. Timestamps are UTC ISO strings.

| Table | Key columns | Unique / indexes | Notes |
| --- | --- | --- | --- |
| `company` | id, name, domain, market (SG, AE), hq_city, stage, last_round_date, size_band (1–10 … 201–500, 500+), size_method, size_confidence, careers_url, icp_score, freezone (DIFC, ADGM, null), acra_uen | unique(domain); index(market, icp_score) | Domain is the merge key across sources, then UEN (from MyCareersFuture), then name |
| `signal` | id, company_id, type (funding, hiring), date, summary, round, amount_usd, source_url | unique(company_id, type, source_url) | Funding rows come from news; hiring rows summarise postings |
| `job_board` | id, ats (greenhouse, lever, ashby, workable), slug, company_id (null until linked), name, found_via (earlier runs, website), found_url, status (unchecked, ok, not_found), added_at, last_checked_at | unique(ats, slug); index(company_id) | The boards discover reads; replaces `seeds/companies.csv`. A 404 sets `not_found` and the board is skipped from then on |
| `job_posting` | id, company_id, source (greenhouse, lever, ashby, workable, mycareersfuture, workable_search), external_id, title, location, job_url, posted_at, is_pm, last_seen_at, link_status, closed_at | unique(source, external_id) | `job_url` is the hiring page link shown in the table |
| `person` | id, company_id, full_name, first_name, title, evidence_quote, source_url, confirmed (bool), confidence, role (founder, ceo) | unique(company_id, lower(full_name)) | Dropped if no evidence quote. `ceo` = named CEO kept because no founder was named |
| `email_address` | id, person_id, address, rule ("first_name@domain"), mx_ok, collision_flag, generated_at | unique(address) | One per person |
| `offer_version` | id, sha256, path, saved_at | unique(sha256) | Every save of `offer.md` is a version |
| `draft` | id, person_id, offer_version_id, variant (funding, hiring), subject, body, facts_json, check_passed, status (drafted, approved, skipped, exported), edited_body, updated_at | unique(person_id, offer_version_id, variant) | `facts_json` maps each claim to a source URL |
| `do_not_contact` | id, address or domain, reason, added_at | unique(address), unique(domain) | Checked before drafting and export |
| `run`, `run_stage`, `stage_item` | params, status, cost_usd, tokens, counts, errors | index(run_id, stage) | Progress, resume and cost |
| `page_cache` | url, fetched_at, status, etag, text_path | unique(url) | Text stored on disk under `data/cache/` |
| `llm_call` | id, run_id, stage, item_key, model, prompt_version, input_tokens, output_tokens, cost_usd, latency_ms | index(run_id) | Feeds the cost line, cost per stage and cost by company on the Run page |

**Results view.** The UI table reads one SQL view, `v_results`, with one row per person (or one per company with no founder yet): company, market, size band, latest funding signal, PM job titles with `job_url` and `careers_url`, founder, title, email rule, address, MX flag, ICP score and draft status. Draft status takes the highest of exported > approved > drafted > skipped. People at companies sized 500+ are left out of the view (and so out of Results, export and redraft) but stay in `person`.

**Migrations** (Alembic): 0001 schema, 0002–0005 `v_results` revisions (0005 status priority), 0006 `llm_call.item_key`, 0007 hide people at 500+ companies, 0008 `job_board` (filled from the boards earlier runs read; boards with no company yet get a name from the slug), 0009 `person.role` and `v_results.founder_role`.

**File caches** under `data/cache/`: page text, `company_size.json` (model size answers, 90 days), `mcf_companies.json` (MyCareersFuture employer profiles, 30 days).

## Source connectors

Every connector implements one protocol and returns normalized records, so stages never see a source's raw format.

```python
class JobSource(Protocol):      # one company's board
    name: str
    async def list_jobs(self, slug: str) -> list[JobRecord]: ...   # title, location, job_url, posted_at, external_id
    def careers_url(self, slug: str) -> str: ...
    async def website_hints(self, slug: str) -> list[WebsiteHint]: ...  # company website named on the board

class SearchSource(Protocol):   # connectors/jobs/search.py
    name: str
    async def search(self, query: str, location: str | None) -> list[SearchJob]: ...  # title, company, uen, website, locations, job_url, external_id

class NewsSource(Protocol):
    name: str
    async def items(self, since: date) -> list[NewsItem]: ...      # title, url, published_at, text
```

**Company job boards (hiring signal, off by default).** All free, no key. When `hiring.read_job_boards` is true, discover reads every board in the `job_board` table (one item `<ats>:<slug>` per board). Default false since 10 Dec 2026: boards are recorded but not read. The URL field becomes `job_posting.job_url`, the hiring page link in the UI.

| Source | Endpoint | Job page link field |
| --- | --- | --- |
| Greenhouse | `GET https://boards-api.greenhouse.io/v1/boards/{slug}/jobs` | `absolute_url` |
| Lever | `GET https://api.lever.co/v0/postings/{slug}?mode=json` | `hostedUrl` |
| Ashby | `GET https://api.ashbyhq.com/posting-api/job-board/{name}` (docs: https://developers.ashbyhq.com/docs/public-job-posting-api) | `jobUrl` |
| Workable | `GET https://www.workable.com/api/accounts/{slug}?details=true` (may redirect to `apply.workable.com/api/v1/widget/accounts/{slug}`) | `url`, fallback `shortlink` |

Where boards come from (no seed file):
1. **Earlier runs:** migration 0008 copied the boards earlier runs read into `job_board`.
2. **Company websites:** enrich scans the homepage and careers page for board links (`board_from_url`): `boards.greenhouse.io/{slug}` (including `job-boards.` and the embed `?for={slug}`), `jobs.lever.co/{slug}`, `jobs.ashbyhq.com/{slug}`, `apply.workable.com/{slug}`, `{slug}.workable.com`. A new board is read from the next run on.

When a board lists jobs for a company not yet in the DB, the company is created under the board's `name`. A board that returns 404 is marked `not_found` and skipped from then on.

**Cross-company job search (hiring signal, `connectors/jobs/search.py`).** Finds companies hiring PMs that have no known board. All free, no key. One discover item per source (`search:<source>`), which runs every query in `hiring.search_queries`, at most 10 pages each. Each posting's URL becomes `job_posting.job_url`, the hiring page link in the UI.

| Source | Endpoint | Markets |
| --- | --- | --- |
| MyCareersFuture | `POST https://api.mycareersfuture.gov.sg/v2/search`; employer profile `GET /v2/companies/{uen}` (SSIC code, website), cached 30 days | SG |
| Workable job search | `GET https://jobs.workable.com/api/v1/jobs?query=&location=&pageToken=` | SG, AE |

- Agency filter: a posting is skipped when the employer name matches `hiring.agency_keywords`, the source marks it as posted by an agency or hides the employer, or the MyCareersFuture employer's SSIC code starts with `78` (employment activities).
- When boards are read, a company with open roles from its own board is skipped by search: its board is authoritative, so roles are not counted twice. With boards off, search covers every company.
- Postings are deduplicated by title across sources. Roles are closed only when every query for the source succeeded.
- Company matching: the employer website's domain, then UEN (`acra_uen`), then normalized name. A domain already held by another company is never assigned. All-caps registry names are shown in readable case.

PM matching: lowercase the title, match `config.hiring.include` ("product manager", "head of product", "product director", "product lead", "product owner", "vp product", "pm") as whole words, minus `exclude` ("marketing", "project", "intern", "product design"); location must match `config.markets[*].locations`. Ambiguous titles go to the small model with a yes/no schema.

Closing roles: each discover run sends `HEAD` (fallback `GET`) to every open board `job_url`; 404/410 or a job missing from its board marks it `closed_at` and `link_status = dead`. Search roles that no longer appear in the results are closed the same way (only when every query for that source succeeded).

Careers page: taken from the board's public page (`boards.greenhouse.io/{slug}`, `jobs.lever.co/{slug}`, `jobs.ashbyhq.com/{name}`, `apply.workable.com/{slug}`) or the job-search company page; if the company site links its own careers page, that link wins.

**News (funding signal).** `feedparser` reads the RSS feeds in `config.news.feeds` (Wamda, e27) and, if configured, Google News RSS search queries. `news.google_news_queries` is empty by default because news.google.com's robots.txt disallows `/rss/`. `trafilatura` extracts article text; paywalled pages fall back to the RSS summary. The small model returns a `FundingEvent`. Rounds outside pre-seed to Series B or outside the lookback are dropped.

Since 27 Dec 2026:
- **Site search:** `connectors/news/wordpress.py` searches each site in `news.search_sites` with `/wp-json/wp/v2/posts?search=<q>&after=<lookback start>`, for every query in `news.search_queries`. It reads 100 posts per page, at most 10 pages per query. Discover item key: `wp:<site>`.
- **No refetch:** posts carry their full content (`NewsItem.html`), so the article is not fetched again.
- **Market filter:** a full post that names no place in the selected markets is skipped before the model (count `outside_markets`).
- **Undisclosed rounds:** an unnamed round (`other` or no round) whose stated amount converts to under `signals.undisclosed_round_max_usd` ($30M) is kept as stage `undisclosed` (count `undisclosed_rounds`). For scoring it counts as an early round (0.6), and drafts call it "funding".

**ACRA (Singapore registry, P1).** The monthly ACRA datasets on data.gov.sg are downloaded once a month into `data/cache/acra/` and matched by normalized company name to fill `acra_uen`, incorporation date and status. They hold no officer names, so they never feed founders.

**Website fetcher.** One `fetcher.get(url)` used by enrich and the founder agent:

- checks `robots.txt` (cached per host) and skips disallowed paths;
- per-host limit of 1 request per second, global concurrency 8, 15 s timeout;
- generic user agent `ScoutBot/1.0 (+repo URL)`, no personal details;
- stores text in `page_cache` for 14 days, honours ETag;
- renders with Playwright for hosts listed in `config.fetch.js_hosts`, and (since 11 Dec 2026, `fetch.render_js_when_empty`) for any page whose plain HTML has under 200 characters of text but has scripts. It waits for DOM ready plus up to 6 s of network idle. Run `uv run playwright install chromium` once.

Website: a domain from job search is kept; otherwise the company's board names it (`website_hints`: a hint whose domain matches the company name wins, else the board's logo link); otherwise a name guess confirmed by the homepage title; otherwise (11 Dec 2026, `web_search.find_websites`) OpenAI web search, accepted only if the homepage title names the company or the domain matches the name, cached in `data/cache/website_search.json` for 30 days, "not found" included.

Entity resolution: the company's domain is the key, then the Singapore UEN. Names are normalized (lowercase, strip parentheticals, "Pte Ltd", "LLC", "FZ-LLC", punctuation) and fuzzy matched with `rapidfuzz` (score at least 92) only when neither is known.

**Company size (enrich).** First match wins:

1. Headcount stated on the company website.
2. Team-page count.
3. The balanced model's own knowledge (`stages/company_size.py`, schema `CompanySizeGuess`). The answer is cached 90 days in `data/cache/company_size.json`. It also says whether the company is a recruitment firm or part of a large group. If the call fails, enrich moves to the next step.
4. Funding stage.

When the stated figure and the team count conflict, the small model reconciles them. Open-role counts are not used. Each run overwrites the size, so stale sizes are cleared.

**Not used (robots.txt, access or terms):** Business Times / SPH Media (terms forbid automated access), Arabian Business, MAGNiTT and Tech in Asia (403), LinkedIn (`Disallow: /`), Google, Bing and Brave `/search`, Wikidata `api.php` and `query.wikidata.org/sparql`, Wikipedia `rest.php`, Google News RSS. DuckDuckGo's HTML endpoint returns a bot check.

## LLM layer

All model calls go through `llm/client.py`, a thin wrapper on the official OpenAI Python SDK and the Responses API. Nothing else imports `openai`.

```python
class LLM:
    def parse(self, *, tier: Tier, prompt: str, input: str, schema: type[T]) -> T: ...
    def agent(self, *, tier: Tier, prompt: str, input: str, tools: list[Tool],
              schema: type[T], max_steps: int = 6) -> T: ...
```

- `parse` calls `client.responses.parse(model=..., input=[system, user], text_format=schema)` and returns `response.output_parsed` (guide: https://developers.openai.com/api/docs/guides/structured-outputs). A refusal or an incomplete response raises `LLMRefusal` / `LLMIncomplete`; the stage marks the item failed.
- `tier` maps to a model name in config: `models.small` and `models.balanced`. Confirm current model IDs on https://developers.openai.com/api/docs/models at build time.
- Every call writes an `llm_call` row. Cost = tokens x the per-model price table in `config.yaml` (kept in config because prices change).
- Retries: 3 attempts with jittered backoff on 429 and 5xx; `max_output_tokens` set per prompt.
- Prompt caching: system prompts and the offer text come first and stay byte-identical across calls.

**Output schemas (`llm/schemas.py`)**

| Schema | Fields | Used by |
| --- | --- | --- |
| `FundingEvent` | is_funding_round, company, website, round, amount, currency, announced_on, city, investors, evidence_quote | discover |
| `PMRoleCheck` | is_product_management_role, reason | discover |
| `SizeEstimate` | band, method, confidence, evidence_quote | enrich (reconcile conflicting website evidence, small model) |
| `CompanySizeGuess` | known, size_band (incl. 500+, unknown), part_of_large_group, parent_or_group, is_recruitment_firm, confidence, reason | enrich (no website evidence, balanced model) |
| `FounderList` | founders[] {full_name, given_name, title, is_founder, is_ceo, evidence_quote, source_url} | founders |
| `EmailDraft` | subject, body, facts[] {claim, source_url} | draft |
| `FactCheck` | passed, unsupported_claims[] | draft |

**Founder agent (`llm/agent.py`).** A function-calling loop with read-only tools, capped at `founders.max_tool_calls` (8; 6 before 11 Dec 2026) per company. Its input gives the company name, website and, when different, the brand the website uses (`og:site_name` or the shortest part of the title). The founders stage runs it only for companies whose size band is known and not in `founders.skip_size_bands` (default `["500+"]`), that are not recruitment firms (from the size cache) and that have no founders yet.

| Tool | What it does |
| --- | --- |
| `fetch_page(url)` | Fetcher text for a URL on the company's own domain, a known news domain or a domain web search returned for this company (never `web_search.blocked_domains`); the model sees up to 8,000 characters (a long page's start plus the passages mentioning founders or a CEO), and the quote check uses the full text |
| `list_site_pages()` | Homepage links that look like about, team, company, leadership, press |
| `search_news(company)` | Matching items already in the local news store |
| `web_search(query)` | OpenAI's built-in `web_search` tool on the small model (`LLM.web_search`, prompt `web-search-1`), at most `web_search.max_per_company` (2) per company; returns a short answer and source URLs, which become fetchable. Answers are leads, never evidence |
| `submit_founders(FounderList)` | Ends the loop |

Guards after the loop: each `evidence_quote` must appear verbatim (after whitespace normalization) in a fetched page, and the person's name must appear in the quote. Failing entries are dropped. Two independent sources set `confirmed = true`. Prompt `founders-3` (web search) keeps the `founders-2` CEO fallback: an entry with `is_ceo` and not `is_founder` is kept only if its quote also contains "CEO", "chief executive" or "managing director", only when no founder was kept, and at most one per company (`person.role = ceo`). The draft writer gets the role and never calls a CEO a founder (`draft-writer-2`).

**Prompt-injection handling.** Fetched text is passed inside `<page url="...">` delimiters with an instruction that page content is data. Web search answers are treated the same way. Tools cannot write or send; they reach only the company's domain, known news domains and domains web search returned for that company.

**Prompts** live in `llm/prompts/*.md` with a version header; the version is stored on each `llm_call` and `draft`.

## Email generation and drafting

**Email rule (`emails/generate.py`).** Pure functions, no network except the MX lookup, fully unit-tested.

1. `first_name` = the first token of `person.full_name`, or the LLM-returned `given_name` when the name order is family-first (e.g. Tan Wei Ming); multi-part given names are joined (Wei Ling to weiling).
2. Normalize: Unicode NFKD, drop accents, lowercase, keep `[a-z0-9]` only.
3. Domain = registrable domain of `company.domain` via `tldextract` (`www.acme.sg` to `acme.sg`).
4. Address = `f"{first_name}@{domain}"`.
5. `mx.py` resolves MX with `dnspython` (cached 7 days, 5 s timeout); no MX sets `mx_ok = false` and the UI shows "No MX record".
6. Two people at one company with the same address set `collision_flag` on both.
7. Addresses on the do-not-contact list are marked and excluded from drafting and export.

**Offer (`drafting/offer.py`).** `offer.md` lives at `data/offer.md`. `save(text)` writes it atomically, copies it to `data/offers/offer-<UTC timestamp>.md`, and inserts an `offer_version` row keyed by SHA-256 (identical saves are no-ops). `restore(version_id)` copies an old version back as a new save. `current()` returns text and version id.

**Writer (`drafting/writer.py`).** Builds one context block per person: company facts with source URLs, funding signal, PM job titles, founder name and title, current offer, and up to 3 approved past drafts as few-shot examples. Requests two `EmailDraft` outputs, `variant = funding` and `variant = hiring` (a variant is skipped when its signal is missing). Prompt rules: under 120 words, one ask, a plain opt-out line, sender name and contact from config.

**Checker (`drafting/checker.py`).** A small-model `FactCheck` compares every claim against the context block. Any unsupported claim sets `check_passed = false`; the writer retries once with feedback, then the draft is saved and flagged.

**Redraft.** The Results panel's Redraft button and the Offer page's "Save and redraft" enqueue the draft stage for the selected person ids with the current offer version; earlier drafts stay in history.

**Export (`stages/export.py`).** `write_csv` writes `data/exports/scout-<timestamp>.csv` and a copy-ready `.txt` with the results-table columns plus subject and body (edited body if present), for approved drafts within the current filter. It warns when a batch exceeds 100 drafts. Exported drafts move to status `exported`. The Results page's "Download table" saves the filtered table without touching drafts. A founder has at most one approved draft.

## UI

`scout ui` runs `streamlit run src/scout/ui/app.py` on `localhost:8501`. The UI only calls `pipeline` and `db/repo.py`. Pages match DESIGN.md one to one.

| Page | Streamlit pieces | Calls |
| --- | --- | --- |
| Run | `st.checkbox` for markets and signals, `st.selectbox` for lookback, "Stop after" radio, Run / Resume / Continue buttons, stage list with Re-run buttons and cost per stage, cost and budget line, "Cost by company" expander | `pipeline.start_run(params)`, `pipeline.rerun_stage(run_id, stage)`, `pipeline.resume_run`, `pipeline.continue_run`; `repo.stage_overview`, `repo.cost_by_company`; polls `repo.run_progress(run_id)` with `st.fragment(run_every=1)` |
| Results | Market and signal segmented controls, search box, `st.dataframe` with `column_config.LinkColumn` for website, article, job post and careers page; row selection opens the detail panel; Export CSV (approved drafts) and "Download table" | `repo.results(filters)` reads `v_results`; `export.write_csv(...)` |
| Row detail | Right column: evidence quote and source link, tabs for the two drafts, `st.text_area` for edits, Approve, Redraft, Skip, Do not contact | `repo.set_draft_status`, `repo.save_edit`, `pipeline.redraft([person_id])`, `repo.add_dnc` |
| Offer | `st.text_area` (markdown), preview, Save and "Save and redraft", version list with Restore | `offer.save`, `offer.restore`, `pipeline.redraft(open_ids)` |
| Settings (P1) | API key status, model names, keywords, ICP weights | writes `config.yaml` |

**Background runs.** Streamlit reruns the script on every interaction, so `pipeline.start_run` starts a daemon thread with its own event loop and returns a `run_id` kept in `st.session_state`. Progress lives only in the DB, so reopening the tab shows the live run. One run at a time.

**Table performance.** `v_results` is limited to the current filters and at most 2,000 rows; columns are typed so sorting is client-side.

## Config, errors and operations

`settings.py` loads `config.yaml` into typed Pydantic Settings, overridable by `SCOUT_`-prefixed env vars. The only secret is `OPENAI_API_KEY`, read from `.env` (gitignored) or the environment; never written to the DB, logs or exports.

```yaml
markets:
  SG: {locations: [Singapore]}
  AE: {locations: [Dubai, Abu Dhabi, United Arab Emirates]}
signals: {funding: true, hiring: false, lookback_months: 12, undisclosed_round_max_usd: 30000000}   # hiring off since 27 Dec 2026
stages: [pre-seed, seed, series-a, series-b]
hiring:
  include: [product manager, head of product, product director, product lead, product owner, vp product, pm]
  exclude: [marketing, project, intern, product design]
  read_job_boards: false   # companies' own Greenhouse/Lever/Ashby/Workable boards
  search_sources: [mycareersfuture, workable]
  search_queries: [product manager, head of product, product director, product lead, product owner, vp product]
  agency_keywords: [recruitment, staffing, manpower, executive search, ...]
news:
  feeds: [https://www.wamda.com/feed, https://e27.co/feed/, https://www.techcollectivesea.com/feed/, https://www.digitalnewsasia.com/rss.xml]
  google_news_queries: []   # robots.txt disallows Google News RSS
  search_sites: [e27.co, technode.global, fintechnews.sg, fintechnews.ae, vulcanpost.com]
  search_queries: [raises, funding, seed round, series a, series b]
founders: {skip_size_bands: ["500+"], require_known_size: true, max_tool_calls: 8}
web_search: {founders: true, max_per_company: 2, find_websites: true, blocked_domains: [linkedin.com, facebook.com, instagram.com, x.com, twitter.com, tiktok.com, glassdoor.com]}
tool_prices_usd_per_1k_calls: {web_search: 10.00}   # confirmed 11 Dec 2026
icp_weights: {stage: 0.3, size: 0.2, recency: 0.2, pm_roles: 0.2, sector: 0.1}
models: {small: <openai-small-model-id>, balanced: <openai-balanced-model-id>}   # gpt-6-luna, gpt-6.2-sol as of 7 Dec 2026
prices_usd_per_1m_tokens: {}   # fill from OpenAI's pricing page; config.example.yaml has 7 Dec 2026 prices
limits: {max_usd_per_run: 5, concurrency: 8, per_host_rps: 1}
fetch: {js_hosts: [], render_js_when_empty: true}
sender: {name: Siddhant, contact: <email or site>}
```

**Error handling**

| Failure | Handling |
| --- | --- |
| HTTP 429 / 5xx / timeout | 3 retries, exponential backoff with jitter; then item `failed` |
| HTTP 404 / 410 on a job URL | Job marked closed, not an error |
| robots.txt disallows | Page skipped, logged at info |
| OpenAI refusal or incomplete output | Item `failed` with reason; no retry on refusal |
| Schema validation error | One retry with the validation error appended; then `failed` |
| Budget reached | LLM stages stop; run ends `stopped_budget` |
| Crash or app closed mid-run | Run marked `interrupted` on next start; Re-run resumes from `stage_item` |

**Logging.** `structlog` JSON logs to `data/logs/scout-<date>.log` with run_id, stage and item_key. `scout doctor` checks Python version, DB, API key presence, sender details, DNS, and reachability of each source (Workable job search, MyCareersFuture, RSS feeds; the four board APIs only when `hiring.read_job_boards` is on), and counts the boards in `job_board`.

**Privacy and security.** Only work emails and public business facts are stored. `scout purge --older-than 12m` deletes inactive personal rows. The repo ships no real personal data; `scout demo` loads a synthetic DB. Dependencies pinned in `uv.lock`; `pip-audit` in CI.

## Testing, CI and build order

| Layer | What | How |
| --- | --- | --- |
| Unit | Email rule, name normalization, domain extraction, PM title matching, ICP score, entity resolution | Table-driven cases (Wei Ling, José, family-first names) |
| Connectors | Each job board, board-link detection, job search parsers, agency filter, RSS, ACRA parser | Recorded responses with `respx` / VCR cassettes; no live network in CI |
| LLM | Schemas and agent loop | Fake LLM returning fixtures; opt-in live smoke test (`-m live`) |
| Pipeline | Resume, idempotency, cancel, budget stop | Temp SQLite DB, fake connectors, kill mid-stage then re-run |
| UI | Pages load and call the right services | Streamlit `AppTest` |

**Evals (`scout eval`).** About 100 news items, 50 company sites, 30 drafts. Metrics: funding F1, founder precision (95%) and recall (80%), share of draft claims with a source (100%). Results to `evals/results.md` and the README; run manually, not on every push.

**CI (GitHub Actions).** On push and PR: `uv sync`, `ruff`, `mypy --strict` on `src/`, `pytest` (no live tests), `pip-audit`.

**Running it**

```
uv sync
cp config.example.yaml config.yaml && cp offer.example.md data/offer.md
echo OPENAI_API_KEY=... > .env
uv run scout ui          # opens http://localhost:8501
uv run scout demo        # synthetic data, no key needed
```

**Build order**

1. Skeleton: package, settings, DB models and migrations, `scout doctor`.
2. Job-board connectors + discover (hiring) + Results table with job and careers links. First usable slice. (Boards first came from `seeds/companies.csv`; since 9 Dec 2026 they live in `job_board`.)
3. Website fetcher + enrich (domain, careers page, size band, ICP).
4. LLM client + founder agent + email rule with MX check.
5. News connectors + funding extraction.
6. Offer page + writer + checker + row detail actions + CSV export.
7. Run page with progress, re-run, cancel, budget guard.
8. Evals, demo mode, README with diagram and eval table, v1.0 tag.
