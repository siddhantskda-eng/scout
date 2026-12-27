# Scout specs: handoff for Claude Code

Build the Scout startup outreach tool from these specs. They were frozen on 7 Dec 2026. Since then they have been amended only with changes the owner approved. Each spec lists its amendments under "Changes since freeze" at the top.

**Changes since freeze (approved by the owner, 7–9 Dec 2026)**

- Hiring discovery uses MyCareersFuture and Workable cross-company search, with recruitment agencies filtered out. Greenhouse, Lever, Ashby and Workable boards are still read. Since 9 Dec 2026 the list of boards lives in the database, and enrich adds boards linked from company websites. The seed file `seeds/companies.csv` was removed: it was only a reference.
- Company size adds a 500+ band. When the website gives no headcount, the balanced OpenAI model's own knowledge is used (cached 90 days). Open-role counts are no longer used.
- Founder search and emails cover only companies known to be under 500 employees. Founders found earlier at 500+ companies are hidden.
- 10 Dec 2026: reading jobs from companies' own Greenhouse, Lever, Ashby and Workable boards is off by default (`hiring.read_job_boards`); hiring comes from MyCareersFuture and Workable search.
- 11 Dec 2026: when no founder is named, the company's named CEO is accepted and labelled "founder not confirmed".
- 11 Dec 2026: the founder search may use OpenAI's built-in web search (billed through the OpenAI key; not a separate data source) to find pages naming founders; quotes must still come from pages Scout fetches. Pages built by JavaScript are rendered with Playwright, and web search is the last fallback for a missing website.
- 27 Dec 2026: only funded companies are researched. Job search is switched off (code kept, `signals.hiring: false`) and hiring-only companies are hidden. Funding news comes from more free sources, including WordPress site search back 12 months. Unnamed rounds under $30M count as early stage (`undisclosed`).
- Runs can stop after enrich or emails, and be continued or resumed.
- Google News RSS is off by default because robots.txt disallows it.
- Rule from now on: any change to behaviour these specs describe is made in the specs in the same step, with a dated line under "Changes since freeze".

| File | What it is | Wins on |
| --- | --- | --- |
| `PRD.md` | Product requirements: scope, features, data sources, compliance | What to build and what is out of scope |
| `DESIGN.md` | UI spec for the three pages and the results table | Layout, copy, columns, interactions |
| `ARCHITECTURE.md` | Engineering architecture: stack, modules, data model, connectors, LLM layer, tests, build order | How to build it |
| `design-reference/prototype.dc.html` | Source of the clickable design prototype (custom runtime; read it for markup and sample copy, don't run it) | Reference only |

## Instructions for Claude Code

1. Read all three docs before writing code. If they conflict, ARCHITECTURE.md decides technical details, PRD.md decides scope, DESIGN.md decides UI.
2. Follow the **Build order** at the end of ARCHITECTURE.md. Stop after step 2 (job boards + Results table) so the owner can try the first usable slice. Steps 1–7 are built (9 Dec 2026); step 8 (evals, demo mode, v1.0) remains.
3. Hard constraints:
   - Python 3.12, uv, Streamlit, SQLite, OpenAI Python SDK (Responses API). No other LLM provider.
   - Runs are started manually from the UI; no scheduler.
   - Founder email is always `first_name@domain`; no email-finder services; no sending or reply tracking.
   - No paid data sources; no LinkedIn or login-walled scraping; respect robots.txt.
   - Every founder and every draft claim must carry a source URL and evidence quote.
4. Confirm current OpenAI model IDs and prices at build time and put them in `config.yaml`; don't hard-code them.
5. Never commit real personal data, `.env`, or `data/`.
