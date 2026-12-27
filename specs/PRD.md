# PRD: Startup Outreach Tool (Scout)

Status: frozen 7 Dec 2026, amended 9 Dec 2026 with owner-approved changes · Owner: Siddhant

**Changes since freeze (approved by the owner, 7–9 Dec 2026)**

- PM keywords: "product director" added; "product design" excluded.
- Google News RSS off by default: news.google.com's robots.txt disallows it.
- Cross-company job search built: MyCareersFuture (Singapore) and Workable search (Singapore and UAE). Recruitment-agency postings are skipped. JSearch and Adzuna were dropped.
- Headcount: new 500+ band. Evidence order is the stated headcount on the website, then the team page, then the balanced model's own knowledge (cached 90 days), then funding stage. Open-role volume is no longer used.
- Founder search runs only for companies known to be under 500 employees. It skips unknown sizes, recruitment firms and companies that already have founders.
- Founders and emails already found at 500+ companies stay in the database but are hidden from Results, export and drafting.
- A run can stop after enrich or after emails, and be continued or resumed later.
- Export covers approved drafts only. The whole filtered table can be downloaded separately.
- 9 Dec 2026: the seed file `seeds/companies.csv` was removed; it was only a reference. Greenhouse, Lever, Ashby and Workable boards are still read. The list of boards now lives in the database: the boards earlier runs read, plus any board linked from a company's website. Slug discovery from websites (P1) is built.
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

## Overview

The tool (working name **Scout**) turns a 4-step manual research process into one pipeline: find seed-to-Series B startups in Singapore and Dubai with a buying signal, enrich them, identify founders, derive founder emails, and draft personalized outreach for review. It is open source on GitHub and runs locally on free data sources plus the OpenAI API. Sending happens outside the tool.

**Problem.** Today each prospect takes roughly 20 to 40 minutes of tab-switching across funding news, job boards, company sites and email guessers (estimate, to be measured in week 1). The research is repeated, unlogged, and hard to scale past a handful of emails a week.

**Goals**

1. **Own use:** produce 25 to 50 qualified, review-ready outreach drafts per week with under 5 minutes of human time each.
2. **Showcase:** a public repo that shows clear AI engineering judgment: an agentic pipeline with tool use, structured outputs, source citations, evals, cost tracking and compliance by design.
3. **Reusable:** another consultant or founder can clone it, set their own ICP and offer, and run it in under 15 minutes.

**Non-goals (v1)**

- No sending, sequencing or reply tracking. The tool ends at review-ready drafts that Siddhant sends from their own inbox.
- No paid data sources (funding databases or email-finder services).
- No LinkedIn scraping or any source whose terms forbid automated access.
- No hosted SaaS, multi-user accounts or billing.
- No markets beyond Singapore and UAE in v1 (the config allows more later).

**Success metrics**

| Metric | Target after 8 weeks |
| --- | --- |
| Qualified companies surfaced per weekly run | 50+ |
| Hiring-signal companies with a working careers or job-post link | 100% |
| Founder identified, with a cited source | 80% of qualified companies |
| Founder email generated on a domain that accepts mail (MX check) | 90% of identified founders |
| Drafts approved with light or no edits | 70% |
| Run cost (OpenAI API) | Under USD 10 per 100 companies |
| GitHub stars (showcase signal) | 100 in 3 months |

## Users and workflow

**Primary user: Siddhant (consultant).** Runs the pipeline weekly, reviews and exports drafts, then sends them from their own inbox outside the tool.

**Secondary user: open-source adopters.** Consultants, agencies and founders who clone the repo, swap in their own ICP (market, stage, role keywords) and value proposition.

**Tertiary audience: prospective clients.** They read the README, architecture notes and demo video to judge Siddhant's technical and AI depth. They never run it.

**Today's manual workflow, and what the tool replaces**

| Step | Manual today | With the tool |
| --- | --- | --- |
| 1. Find targets | Search news for rounds raised in the last 12 months; browse job boards for PM roles | Discovery across free funding news feeds and public job APIs; one deduplicated company list, with a link to each hiring page |
| 2. Size them | Look up headcount on LinkedIn or the website | Headcount band from a figure stated on the website, the team page, or the balanced model's own knowledge, with method and confidence |
| 3. Find founders | Search the company site and news | LLM agent extracts founders from the About page, funding announcements and press, citing each source |
| 4. Find emails | Guess patterns and test in a finder tool | Generated as first_name@domain.com from the founder's name and the company domain |
| 5. Write emails | Write each from scratch | LLM drafts using the signal (round, PM role, product) and Siddhant's offer; human edits and approves |
| 6. Send and track | Manual send, memory or a spreadsheet | Out of scope: approved drafts are exported (CSV or copy-ready), and sending stays manual |

**Key user stories**

- As Siddhant, I press Run and get a ranked list of new companies, each hiring company with a link to its PM job post and careers page, so I spend no time searching.
- As Siddhant, I open a row and see why it qualified, its stage, headcount band, founders and sources, so I can trust it in 30 seconds.
- As Siddhant, I get a draft email that references a real, cited fact about the company, so I only polish tone.
- As Siddhant, I never get a second draft for a founder I already contacted, and anyone on my do-not-contact list is skipped.
- As an adopter, I edit one `config.yaml` and an `offer.md`, and the tool works for my niche.

## Functional requirements

Priority: **P0** = MVP, **P1** = v1.0 public release, **P2** = later.

### 1. Discovery (find companies with a buying signal)

- **P0** Funding signal (free sources only): ingest funding news from RSS and public pages (Singapore and UAE startup media whose robots.txt allows it: Wamda, e27, Tech Collective and Digital News Asia feeds). Since 27 Dec 2026 also WordPress site search back over the whole lookback (e27, TechNode Global, Fintech News Singapore and Middle East, Vulcan Post), and this is the only source of companies. An unnamed round with a stated amount under $30M counts as early stage ("undisclosed"). Google News queries are supported in config but off by default because its robots.txt disallows them. LLM extracts company, round, amount, date, investors, HQ city and the article URL into a typed record.
- **P0 (off since 27 Dec 2026, `signals.hiring: false`)** Hiring signal: cross-company job search (below). Reading public job-board APIs (Greenhouse, Lever, Ashby, Workable) for the boards in the database is supported but off by default since 10 Dec 2026 (`hiring.read_job_boards`). Match titles on configurable keywords ("Product Manager", "Head of Product", "Product Director", "PM"; excluding "Product Design") and location (Singapore, Dubai, Abu Dhabi, remote APAC/MENA).
- **P0** Hiring page links: every hiring-signal record stores and shows (a) the direct URL of each matching job post and (b) the company's careers page URL. Links are checked on each run; dead links, or roles gone from the board or search results, mark the role as closed.
- **P1 (built, boards not read by default)** Slug discovery: the list of boards grows automatically from board links on company websites (home and careers pages). It started from the boards earlier runs read. There is no seed file.
- **P0 (built, was P1)** Cross-company job search, so companies hiring PMs are found whether or not they raised funds: MyCareersFuture (Singapore) and Workable's public job search (Singapore and UAE), queried with `hiring.search_queries`, each posting storing its job-post link. Recruitment-agency postings are skipped (employer name matches `hiring.agency_keywords`, the poster is flagged as an agency, or the MyCareersFuture employer's SSIC code starts with 78, employment activities). JSearch and Adzuna were dropped (they need keys and add little).
- **P0** Filters: market (SG, AE), funded within N months (default 12), stage in {pre-seed, seed, Series A, Series B}, excludes listed companies and known enterprises.
- **P0** Entity resolution: merge duplicates across sources by normalized domain, then Singapore UEN, then normalized or fuzzy name.

### 2. Enrichment (size and stage)

- **P0** Resolve the company domain and fetch home, About, Team and Careers pages (respecting robots.txt).
- **P0** Headcount band (1–10, 11–50, 51–200, 201–500, 500+). Evidence in order: a headcount stated on the company website, then the team page count, then (when neither exists) the balanced model's own knowledge of the company, cached 90 days, then funding stage. Open-role counts are not used. Store the method and a confidence score. The model answer also flags recruitment firms and companies that belong to a large group.
- **P1** Singapore registry check via the free ACRA dataset on data.gov.sg (UEN, incorporation date, status, activity code). It gives a count of officers, not their names.
- **P1** ICP fit score (0–100) from stage, headcount, signal recency, number of PM roles, sector match. Weights live in config.

### 3. Founder identification

- **P0** An LLM agent reads the About/Team page, funding announcement and press articles and returns founders as structured JSON: name, title, source URL, quoted evidence span.
- **P0 (11 Dec 2026)** When the company's own pages name nobody, the agent may use OpenAI web search (at most 2 searches per company) and fetch the pages it returns. Search answers are only leads; the quote must come from a fetched page. LinkedIn and login-walled sites are never searched or fetched.
- **P0** Every founder must carry at least one source URL and evidence quote; records without evidence are dropped, not guessed.
- **P0 (11 Dec 2026)** CEO fallback: when no fetched page names a founder, keep the one person a page names as the company's CEO, chief executive or managing director. The evidence quote must contain the name and the title. The person is marked "CEO, founder not confirmed" in Results and export, and drafts never call them a founder. A named founder always takes priority.
- **P0** Founder search runs only on companies known to be under 500 employees (`founders.skip_size_bands`, `founders.require_known_size`). It skips companies of unknown size, recruitment firms and companies that already have founders, because the agent is the costliest step. Founders and emails found earlier at 500+ companies are kept in the database but hidden from Results, export and drafting.
- **P1** Cross-check names across two independent sources; mark "confirmed" vs "single-source".
- **P2** Public founder profiles (personal site, X, GitHub) for personalization context, only from public pages that permit access.

### 4. Founder emails

- **P0** Format: every founder email is generated as `first_name@domain.com`, using the founder's first name and the company's primary website domain. No other patterns and no third-party email finder.
- **P0** Normalization: lowercase, accents stripped (e.g. José to jose), spaces and punctuation removed; the domain is taken from the company website, not from a redirect or a link shortener.
- **P0** Domain check: an MX lookup confirms the domain accepts mail; domains without MX records are flagged.
- **P1** Collision flag: if two founders at one company share a first name, both are flagged for manual review.
- **P1** Optional mailbox check with a self-hosted open-source verifier, off by default; it reports valid, catch-all or invalid but never changes the format.

### 5. Personalized drafting

- **P0** Inputs: company card, signal, founder, Siddhant's `offer.md` (services, case studies, tone rules), and a few-shot set of approved past emails.
- **P0** `offer.md` stays updatable: edit it in the UI's Offer page (markdown editor with preview) or directly in the file. Each save keeps a dated copy, so past versions can be restored. Changes apply to the next drafts; a "Redraft" button regenerates selected rows with the new offer.
- **P0** Output: subject + body (under 120 words) + the facts used, each linked to its source. A checker pass rejects any claim not backed by a source.
- **P0** Two variants per prospect (funding angle and hiring angle); user picks or edits. While job search is off (27 Dec 2026), only the funding angle is written.
- **P1** Learn from edits: store the diff between draft and final version and add the best ones to the few-shot set.
- **P1** Optional follow-up draft, generated on request.

### 6. User interface (run manually)

The tool runs as a local web app that Siddhant starts with one command (`scout ui`) and opens in the browser. Nothing runs on a schedule; every run is started by hand.

- **P0** Run page: pick markets (SG, UAE), signals (funding, hiring), lookback window (default 12 months), then press **Run**. A progress view shows each stage; any stage can be re-run on its own. A run can stop after enrich or after emails (to check sizes or founders before spending more) and be continued later; a cancelled or interrupted run can be resumed.
- **P0** Results page: one table, one row per founder, with filters, sorting, search and column toggles. Columns below.
- **P0** Row detail: clicking a row opens the company card, evidence quotes, source links and the two email drafts, with approve, edit, redraft, skip and do-not-contact actions.
- **P0** Offer page: edit `offer.md` (see Personalized drafting).
- **P0** Export: approved drafts to CSV and copy-ready text (exported drafts are marked exported). The whole filtered table can be downloaded as CSV separately. Sending and reply tracking are out of scope.
- **P0** Do-not-contact list and a "drafted" log, checked before every draft, so no founder gets a duplicate draft.
- **P0** Drafts include an opt-out line and the sender's real name and contact details by default.
- **P1** Settings page: API key status, model names, keywords, ICP weights (writes `config.yaml`).
- **P1** Export to a Google Sheet; optional webhook for a CRM.

**Results table columns**

| Column | Example | Source |
| --- | --- | --- |
| Company | Acme Pay (link to website) | Discovery |
| Market | Singapore | Discovery |
| Company size | 11–50 (confidence: medium) | Enrichment |
| Funding | Seed, USD 3M, Mar 2026 (link to article) | Funding signal; blank if none |
| Hiring | Senior PM, Head of Product (link to job post, link to careers page) | Hiring signal; blank if none |
| Founder | Priya Raman | Founder agent |
| Founder title | Co-founder and CEO (a CEO with no named founder shows "· founder not confirmed") | Founder agent |
| Email format | first_name@domain.com | Email rule |
| Founder email | priya@acmepay.com (MX ok) | Email rule |
| ICP score | 82 | Enrichment |
| Draft status | Drafted / Approved / Exported / Skipped | Review |

A company with two founders shows as two rows. Example values are illustrative.

### 7. Operations

- **P0** Idempotent stages (`discover`, `enrich`, `founders`, `emails`, `draft`, `export`), started from the UI's Run page; each stage resumable. The same stages are available as CLI commands.
- **P0** Cost and token logging per run and per company, shown on the Run page.
- **P1** Demo mode with a synthetic dataset so visitors can try the UI without keys or real personal data.
- **P2** Optional scheduled run (GitHub Actions or cron) for adopters who want one; off by default.

## Data sources

All data sources are free; the only paid service is the OpenAI API. Every connector is a small adapter class, so adopters can add their own.

| Step | Source | Cost | Access | Notes |
| --- | --- | --- | --- | --- |
| Funding signal | Wamda RSS (https://www.wamda.com/feed) and other startup-media RSS (e27, Tech in Asia, DealStreetAsia headlines) | Free | RSS / public pages | LLM extracts the round. Paywalled bodies are skipped |
| Funding signal | Google News RSS search queries | Free | RSS | Off by default: robots.txt disallows it |
| Funding signal (27 Dec 2026) | WordPress site search (`/wp-json/wp/v2/posts?search=`) on e27, TechNode Global, Fintech News Singapore and Middle East, Vulcan Post; RSS from Tech Collective and Digital News Asia | Free | JSON / RSS | Full articles come with the search; reaches back the whole lookback. Business Times left out (terms forbid automated access) |
| Hiring signal (off by default) | Greenhouse, Lever, Ashby, Workable public job-board APIs | Free | JSON, no key | Read only when `hiring.read_job_boards` is true. Each posting returns its public job URL, stored as the hiring page link. Boards: the `job_board` table (earlier runs plus links found on company websites) |
| Hiring signal | MyCareersFuture search API (SG) and employer profiles; Workable job search (SG, UAE) | Free | JSON, no key | Finds hiring companies with no known board; job URL stored; agencies filtered out |
| Company size | Company website, else the balanced OpenAI model's own knowledge | Model calls only | Local cache, 90 days | Used only when the site states no headcount and has no team page |
| Company facts (SG) | ACRA open data on data.gov.sg | Free | Monthly dataset + API | Name, UEN, incorporation date, status, activity codes, officer count (no names) |
| Company and founders | Company website (About, Team, Careers, press) | Free | HTTP fetch, robots.txt respected | Primary source for founders, headcount evidence and the careers page link |
| Founder email | Generated as first_name@domain.com, plus a DNS MX lookup | Free | Local code | No email-finder service |
| LLM | OpenAI API | Pay per use | API | Target under USD 10 per 100 companies |

**Ruled out**

- Paid funding databases (Crunchbase, Dealroom, MAGNiTT, Tracxn).
- Email-finder services (Hunter and similar): replaced by the first_name@domain.com rule.
- LinkedIn scraping (including headless browsers and third-party scrapers): prohibited by LinkedIn's terms, and its robots.txt disallows everything.
- Web search results pages (Google, Bing, Brave `/search`): disallowed by robots.txt. DuckDuckGo's HTML endpoint returns a bot check. (Since 11 Dec 2026 the founder search instead uses OpenAI's built-in web search tool, billed through the OpenAI key.)
- Wikidata API and SPARQL endpoint, Wikipedia REST API: disallowed by robots.txt for generic crawlers.
- JSearch and Adzuna: need API keys; dropped in favour of MyCareersFuture and Workable search.
- A hand-made seed file of companies (`seeds/companies.csv`): removed 9 Dec 2026 (it was only a reference). Boards are kept in the database instead.
- Using open-role counts as a size signal: too noisy (owner decision).
- Bulk purchased contact lists.
- Address-harvesting crawlers: conflicts with Singapore's Spam Control Act.

## AI design

LLMs do the reading, extracting and writing; deterministic code does the fetching, matching and email generation. All LLM calls go through the OpenAI API, with model names set in config.

| Task | Approach | OpenAI model tier | Why |
| --- | --- | --- | --- |
| Classify a news item as a qualifying funding round and extract fields | Structured output against a JSON schema | Small | High volume, simple extraction |
| Match job titles to PM roles | Keyword rules first, LLM only for ambiguous titles | Small | Cheap and explainable |
| Find founders from a website and press | Function-calling agent with read-only tools, including OpenAI web search (small model, max 2 per company); max 8 tool calls | Balanced | Needs judgment about which pages to read |
| Find a missing company website | OpenAI web search, accepted only if the homepage title or domain matches the name; cached 30 days | Small | Last fallback after job search, boards and name guesses |
| Estimate headcount band | Rules over website evidence (stated figure, team page), small model to reconcile conflicts | Small | Keeps the number auditable |
| Headcount when the website has no evidence; recruitment-firm check | Structured output from the model's own knowledge, cached 90 days | Balanced | The small model's knowledge of small private companies is too thin |
| Draft email | Prompt with offer, signal, founder, few-shot approved emails | Balanced | Quality matters most here |
| Fact-check draft | Every claim must map to a stored source span | Small | Stops hallucinated personalization |

**Guardrails:** grounding with source URL + quote on every field; Pydantic schema validation with one retry; fetched web text treated as data and tools read-only (prompt-injection defense); per-run budget cap with a hard stop; every draft reviewed by a human before export.

**Evals (in the repo):** about 100 news items, 50 company sites and 30 drafts (public or synthetic). Metrics: funding extraction F1, founder precision (target 95%) and recall (80%), email format correctness, draft groundedness (100% of claims sourced), tone/length rubric. Results table in the README.

## Compliance

The tool only researches and drafts; Siddhant sends approved emails manually, at low volume and one to one. This is product guidance, not legal advice; a short lawyer review is an open item before public launch.

| Rule | What it requires | How the tool supports it |
| --- | --- | --- |
| Singapore PDPA | Business contact information given "not solely for personal purposes" is outside the main data protection obligations | Stores only work emails and work facts |
| Singapore Spam Control Act | Applies to bulk unsolicited commercial email (a guide cites >100 similar messages in 24 hours, 1,000 in 30 days, or 10,000 in a year; confirm against the Act). Bulk senders need an <ADV> label, working unsubscribe honored within 10 business days, accurate headers and sender contact. Dictionary attacks and harvested addresses are prohibited | One address per named founder, never lists of guesses. Drafts carry an opt-out line, real name and contact. Export warns when a batch exceeds 100 drafts |
| UAE federal PDPL (Decree-Law 45 of 2021) | In force since Jan 2022, consent-centric with exceptions; Executive Regulations still unissued as of 2026 | Collect the minimum, cite how the company was found, delete on request, purge unused records after 12 months |
| DIFC and ADGM free zones | Separate GDPR-style laws, actively enforced | Flag companies registered in DIFC or ADGM in the review queue |
| Source terms of service | Respect each site's terms and robots.txt | No LinkedIn or login-walled scraping; polite rate limits; generic crawler user agent |

**Built-in safeguards:** do-not-contact list checked before every draft; drafted log to prevent duplicates; 12-month retention purge; `PRIVACY.md`; no real personal data in the public repo (demo mode uses synthetic records); sending-side duties (unsubscribe, volume, SPF/DKIM/DMARC) documented in `docs/`.

## Roadmap and risks

**Milestones (part-time, about 6 weeks)**

1. Week 1–2, MVP for own use: job-board and job-search discovery with job-post and careers links, free funding RSS ingestion, website enrichment, founder agent, first_name@domain generation with MX check, results table in the UI with CSV export.
2. Week 3–4: row detail and review actions, Offer page, do-not-contact list, drafted log, cost logging, evals harness.
3. Week 5–6, public v1.0: README with architecture diagram and eval table, demo mode, demo video, `PRIVACY.md`, MIT license.
4. Later (P2): Google Sheets export, CRM webhook, more markets, MCP server.

**Risks**

| Risk | Mitigation |
| --- | --- |
| Some companies use other formats (first.last@), so first_name@domain bounces | Mark bounces manually in the review queue; optional mailbox check; collision flag |
| Funding news coverage for seed rounds is patchy without paid databases | Multiple free sources, including site search back 12 months (27 Dec 2026), unnamed rounds under $30M accepted, and a manual "add company" command. The hiring signal is off |
| Job-post links expire | Re-check link status each run; mark closed roles |
| LLM hallucinates founder names or facts | Evidence-required schema, fact-check pass, human review |
| Source sites change markup or terms | Adapter tests with recorded fixtures |
| Public repo misused for spam | No sending feature; one address per founder; acceptable-use note |

**Open questions:** Python vs TypeScript (architecture assumes Python); sector priorities; monthly OpenAI budget (default under USD 30); repo name and GitHub account; legal review before launch.
