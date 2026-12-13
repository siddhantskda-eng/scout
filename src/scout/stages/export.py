"""Export: approved drafts in the current filter -> data/exports/scout-<timestamp>.csv (+ .txt).

Only drafts a person approved are exported (every draft is reviewed before export).
Do-not-contact addresses and domains are excluded. Exported drafts move to `exported`.
A copy-ready .txt (To / Subject / Body blocks) is written next to the CSV.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
from sqlalchemy.engine import Engine
from sqlmodel import Session, col, select

from scout.db import repo
from scout.db.models import Draft, utcnow

BULK_WARNING_AT = 100  # PRD: Spam Control Act guide cites >100 similar messages in 24 hours

EXPORT_COLUMNS = [
    "company", "domain", "market", "hq_city", "company_stage", "size_band", "icp_score",
    "funding_round", "funding_amount_usd", "funding_date", "funding_url",
    "pm_role_count", "pm_titles", "job_url", "careers_url",
    "founder", "founder_title", "founder_role", "founder_source_url", "evidence_quote",
    "founder_email", "email_rule", "mx_ok",
]


@dataclass
class ExportResult:
    csv_path: Path | None
    txt_path: Path | None
    count: int
    warning: str | None = None


def approved_rows(engine: Engine, filters: repo.ResultFilters | None = None) -> pd.DataFrame:
    """Results rows (current filter) joined to their approved draft, one row per draft."""
    df = repo.results(engine, filters)
    df = df[df["person_id"].notna() & (df["draft_status"] == "approved")]
    if df.empty:
        return df.assign(draft_id=[], variant=[], subject=[], body=[])
    ids = [int(p) for p in df["person_id"]]
    with Session(engine) as s:
        drafts = s.exec(select(Draft).where(col(Draft.person_id).in_(ids),
                                            Draft.status == "approved")).all()
    d = pd.DataFrame([{"person_id": x.person_id, "draft_id": x.id, "variant": x.variant,
                       "subject": x.subject, "body": x.edited_body or x.body} for x in drafts])
    if d.empty:
        return df.assign(draft_id=[], variant=[], subject=[], body=[]).iloc[0:0]
    df = df.assign(person_id=df["person_id"].astype(int))
    return df.merge(d, on="person_id", how="inner")


def bulk_warning(n: int) -> str | None:
    if n <= BULK_WARNING_AT:
        return None
    return (f"{n} drafts in one batch. Singapore's Spam Control Act treats more than "
            f"{BULK_WARNING_AT} similar messages in 24 hours as bulk: spread sending out.")


def write_csv(engine: Engine, data_dir: Path,
              filters: repo.ResultFilters | None = None) -> ExportResult:
    rows = approved_rows(engine, filters)
    if rows.empty:
        return ExportResult(None, None, 0)
    out_dir = data_dir / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    csv_path, txt_path = out_dir / f"scout-{stamp}.csv", out_dir / f"scout-{stamp}.txt"

    rows[[*EXPORT_COLUMNS, "variant", "subject", "body"]].to_csv(csv_path, index=False)
    blocks = [f"To: {r.founder_email}\nSubject: {r.subject}\n\n{r.body}\n"
              for r in rows.itertuples()]
    txt_path.write_text(("\n" + "-" * 60 + "\n\n").join(blocks), encoding="utf-8")

    with Session(engine) as s:
        for draft_id in rows["draft_id"]:
            d = s.get(Draft, int(draft_id))
            if d is not None:
                d.status, d.updated_at = "exported", utcnow()
                s.add(d)
        s.commit()
    return ExportResult(csv_path, txt_path, len(rows), bulk_warning(len(rows)))
