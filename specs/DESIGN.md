# Scout: UI Design Spec

Status: frozen 7 Dec 2026, amended 9 Dec 2026 with owner-approved changes.

**Changes since freeze (approved by the owner, 7–9 Dec 2026)**

- Run page: a "Stop after" choice (every stage, enrich or emails), **Resume** and **Continue** buttons, cost per stage and by company, and the budget in the footer line.
- Stage descriptions: Discover covers funding news and job search (company job boards are off by default since 10 Dec 2026); Enrich sizes from the website or the model; Find founders runs only for companies under 500 employees.
- Results: **Export CSV** exports approved drafts only (CSV and copy-ready text downloads). A separate "Download table" link saves the filtered table. Founders at 500+ companies are hidden.
- Company size: a 500+ band and a "model estimate" method.
- Status badge: one status per founder, by priority Exported > Approved > Drafted > Skipped. A founder has at most one approved draft.
- Founder and Title: a named CEO stands in when no founder is named; their Title shows "<title> · founder not confirmed" and the detail panel says so (11 Dec 2026).
- Run page (11 Dec 2026): the founders line adds "N web searches" and the enrich line adds "N websites found by web search".
- 27 Dec 2026, funded companies only: the Run page hides the "Hiring PM roles" checkbox while `signals.hiring` is false and says job search is off. Results hides the Signal filter and shows only funded companies. The Funding column can read "Undisclosed round, $4M, Dec 2026".

Source prototype: `design-reference/prototype.dc.html` (a clickable mock-up; its sample companies and people are fictional). Build the real UI in Streamlit per ARCHITECTURE.md; match this layout, copy and behaviour as closely as Streamlit allows.

## Layout

- Left sidebar (about 220 px, dark `#111827`): app name **Scout**, subtitle "Startup outreach", nav items **Run**, **Results**, **Offer**. Active item has a lighter background (`#1F2937`) and bold white text.
- Main area: light background `#F6F7F9`, content padding 28–32 px, white cards with 1 px border `#E2E5EA` and 10 px radius.
- Font: Inter (fallback system-ui). Page titles 24 px bold, body 13–14 px.
- Accent (primary buttons, links, "Drafted" badge): `#3A4FD6`. Text `#1B1F27`, secondary text `#5B6270`.
- Default landing page: Results.

## Page 1: Run

Title "Run a search", subtitle "Pick what to look for, then press Run. Nothing runs on a schedule."

Three cards in a row:
1. **Markets**: checkboxes "Singapore", "UAE (Dubai, Abu Dhabi)" (both on by default).
2. **Signals**: checkboxes "Raised funds", "Hiring PM roles" (both on). Since 27 Dec 2026, with `signals.hiring: false`, only "Raised funds" is shown, with the note "Job search is off".
3. **Funded within**: select with 12 months (default), 6 months, 3 months; helper text "Stages: pre-seed to Series B".

Under the cards, a horizontal radio **Stop after**: "Run every stage" (default), "Stop after enrich", "Stop after emails". It applies to Run, Continue and Resume.

Primary button **Run** (label becomes "Run again" after a run). Next to it:
- **Resume** when the last run was cancelled, interrupted or stopped by the budget. Finished items are not redone.
- **Continue** when the last run stopped after enrich or emails. It runs the remaining stages, up to the Stop after choice.

**Pipeline stages** card: one row per stage with a status dot (green when done, grey when not run), bold name, grey description, result count on the right, the stage's OpenAI cost, and a small "Re-run" button. When the latest run skipped a stage, the row shows the result of the last run that did it.

| Stage | Description | Example result |
| --- | --- | --- |
| Discover | funding news and job search | 14 companies |
| Enrich | size (website, else model), stage, ICP score | 14 sized |
| Find founders | under 500 employees; cited from website and press | 11 founders |
| Find emails | first_name@domain + MX check | 10 emails, 1 no MX |
| Draft emails | two angles per founder | 20 drafts |
| Review | approve, skip, export | 8 waiting |

Footer line: "Last run: <date, time> · <duration> · OpenAI cost USD <x.xx> of <limit> budget" or "No runs yet". A run that hit the budget gets a note saying so. In the real app, show live progress (done/total per stage), failures per stage, and a Cancel button while running. A "Cost by company" expander lists the run's OpenAI cost per company.

## Page 2: Results

Header: title "Results", count line "<n> founders at <m> companies · last run <date, time>".

Controls on the right: segmented market filter (All, Singapore, UAE), segmented signal filter (All, Funding, Hiring), and an **Export CSV** button. Add a search box in the real app.

**Export CSV** exports approved drafts only (disabled when there are none), then offers CSV and copy-ready text downloads and warns when the batch exceeds 100 drafts. A "Download table" link under the table saves the filtered table as CSV.

**Table**: one row per founder (a company with two founders shows twice; a company with no founder yet shows once), horizontally scrollable, sticky header. Founders at companies sized 500+ are not shown. Columns in this order:

| Column | Content |
| --- | --- |
| Company | Bold name, domain underneath in grey (links to website) |
| Market | Singapore / UAE |
| Company size | Band (1–10, 11–50, 51–200, 201–500, 500+), method underneath in grey (e.g. "from team page", "model estimate") |
| Funding | e.g. "Seed, USD 3M, Mar 2026" + "Article" link; "—" if none |
| Hiring | PM role titles + "Job post" and "Careers page" links; "—" if none |
| Founder | Full name (the named CEO when no founder is named) |
| Title | e.g. Co-founder & CEO; "Chief Executive Officer · founder not confirmed" for a CEO stand-in |
| Email format | `first_name@domain` (code style) |
| Founder email | Address, with "MX ok" in green or "No MX record" in red underneath |
| ICP | Score 0–100, bold |
| Status | Pill badge: Drafted (blue), Approved (green), Exported, Skipped (grey), Do not contact (red). When a founder has several drafts, the badge shows the highest of Exported > Approved > Drafted > Skipped |

Clicking a row highlights it and opens the **detail panel** to the right of the table (about 340–420 px wide):

- Founder name (large), "<title>, <company>", close button (×).
- Evidence box: `Evidence: "<quote>"` and a "Source: <domain>/about" link.
- Two tabs: **Funding angle** and **Hiring angle**.
- "To: <email>", subject in bold, body in a bordered box (preserve line breaks).
- Buttons: **Approve** (primary), Edit, Redraft, Skip, **Do not contact** (red outline). Each updates the row's Status badge. A founder has at most one approved draft: approving one angle returns any other approved draft to Drafted. Skip skips all of the founder's drafts that are not yet exported.

Example draft (funding angle) shape: greeting with first name; one sentence referencing the cited round; one sentence on the offer; a placeholder for a case study; "Worth a 20-minute call next week?"; sender name; opt-out line "Not relevant? Reply "no" and I won't follow up."

## Page 3: Offer

Title "Your offer", subtitle "Saved to offer.md. Every new draft uses the latest version."

- Left: labelled monospace text area "offer.md" (about 420 px tall) with buttons **Save** (primary) and "Save and redraft open rows", plus a green confirmation note ("Saved").
- Right: "Saved versions" card listing save timestamps, each with a "Restore" link.

Default `offer.md` template:

```markdown
# My offer

## Who I help
Seed to Series B startups in Singapore and Dubai building their product function.

## What I do
- Fractional product leadership while you hire
- PM hiring: role scoping, interview loops, onboarding
- Discovery and roadmap resets after a raise

## Proof
- [YOUR CASE STUDY 1]
- [YOUR CASE STUDY 2]

## Tone rules
- Under 120 words, one clear ask (a 20-minute call)
- Mention one real, cited fact about the company
- No buzzwords, no flattery
```

## Responsive and accessibility

- Sidebar stacks above content on narrow screens; table scrolls horizontally.
- Buttons at least 44 px tall; real buttons, links and labelled inputs; icon-only close button has an aria-label.
- Text contrast at least 4.5:1.
