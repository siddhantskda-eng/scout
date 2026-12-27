# Scout

Startup outreach research, run locally. Scout finds seed-to-Series B startups in Singapore and the UAE that recently raised funding, identifies founders with cited sources, derives `first_name@domain` emails and drafts outreach for human review. It never sends email.

> Status: steps 1–7 of the build order in `specs/ARCHITECTURE.md` are built; step 8 (evals, demo mode, v1.0) is next.
>
> - **Discover (funded companies only):** funding rounds come from startup media: WordPress site search back 12 months on e27, TechNode Global, Fintech News Singapore and Middle East, and Vulcan Post, plus RSS from Wamda, e27, Tech Collective and Digital News Asia. The small model extracts each round. Pre-seed to Series B count, as do unnamed rounds with a stated amount under $30M ("undisclosed"). Job search (MyCareersFuture, Workable) and companies' own job boards are built but off (`signals.hiring: false`, `hiring.read_job_boards: false`); companies found only through job listings are hidden.
> - **Enrich:** domain (with OpenAI web search as the last fallback, cached 30 days), careers page, ICP score and size band (1–10 up to 500+). Size comes from the headcount stated on the company's website, else its team page, else the balanced model's own knowledge (cached 90 days), else funding stage.
> - **Founders:** an LLM agent with cited evidence. It reads the company's site and stored news and, when those name nobody, uses OpenAI web search (at most 2 searches per company, LinkedIn blocked) to find articles it then fetches and quotes. When no founder is named, it keeps the company's named CEO instead, labelled "founder not confirmed". It runs only for companies known to be under 500 employees. It skips unknown sizes, recruitment firms and companies that already have founders. Founders found earlier at 500+ companies are hidden from Results, export and drafting.
> - **Emails:** `first_name@domain` with an MX check.
> - **Drafts:** a fact-checked funding-angle email written from your `offer.md` (the hiring angle returns if job search is switched back on). Review actions: approve, edit, redraft, skip, do not contact.
> - **Export:** approved drafts go to `data/exports/` as CSV plus copy-ready text.
> - **Run page:** live progress, Re-run, Cancel, Resume, and "Stop after enrich / emails" with Continue. It shows OpenAI cost per run, stage and company against the per-run budget (`limits.max_usd_per_run`).
>
> Set `sender.name` and `sender.contact` in `config.yaml`: they form every draft's signature.

## Quick start

```
uv sync
uv run playwright install chromium   # renders pages built by JavaScript
cp config.example.yaml config.yaml
echo OPENAI_API_KEY=... > .env      # needed for size estimates, founders and drafts
uv run scout doctor                  # check setup
uv run scout ui                      # http://localhost:8501
```

## Commands

| Command | What it does |
| --- | --- |
| `scout doctor` | Checks Python, DB, API key, sender details, DNS and each source |
| `scout run [--market SG] [--signal hiring] [--lookback 12] [--stop-after enrich\|emails]` | Runs every stage in the foreground, or stops after enrich or emails |
| `scout continue [--run-id N] [--stop-after emails]` | Runs the stages a `--stop-after` run left out, or resumes a cancelled run |
| `scout stage <name> [--run-id N]` | Re-runs one stage (discover, enrich, founders, emails, draft) |
| `scout export [--market SG] [--signal hiring]` | Writes approved drafts to `data/exports/` |
| `scout ui [--port 8501]` | Opens the Run, Results and Offer pages |

Specs live in [`specs/`](specs/); each lists its changes since the 7 Dec 2026 freeze at the top. Licence: MIT.
