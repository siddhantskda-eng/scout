"""Results table: v_results rows -> display frame + Streamlit column config."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pandas as pd
import streamlit as st

from scout.settings import MARKET_NAMES

STATUS_LABELS = {
    "drafted": "🔵 Drafted",
    "approved": "🟢 Approved",
    "skipped": "⚪ Skipped",
    "exported": "🟢 Exported",
    "do_not_contact": "🔴 Do not contact",
}

COLUMNS = [
    "Company", "Website", "Market", "Company size", "Funding", "Article", "Hiring",
    "Job post", "Careers page", "Founder", "Title", "Email format", "Founder email", "ICP",
    "Status",
]


def _blank(v: Any) -> bool:
    return v is None or (isinstance(v, float) and pd.isna(v)) or v == ""


def fmt_amount(usd: Any) -> str:
    if _blank(usd):
        return ""
    v = float(usd)
    if v >= 1e9:
        return f"USD {v / 1e9:.1f}B".replace(".0B", "B")
    if v >= 1e6:
        return f"USD {v / 1e6:.1f}M".replace(".0M", "M")
    if v >= 1e3:
        return f"USD {v / 1e3:.0f}K"
    return f"USD {v:.0f}"


def fmt_month(iso: Any) -> str:
    if _blank(iso):
        return ""
    try:
        return datetime.fromisoformat(str(iso)[:10]).strftime("%b %Y")
    except ValueError:
        return str(iso)


def fmt_funding(row: pd.Series) -> str:
    if _blank(row.get("funding_round")) and _blank(row.get("funding_url")):
        return "—"
    labels = {"pre-seed": "Pre-seed", "seed": "Seed", "series-a": "Series A",
              "series-b": "Series B", "series-c": "Series C", "other": "Round",
              "undisclosed": "Undisclosed round"}
    rnd = row.get("funding_round")
    parts = [labels.get(str(rnd), str(rnd)) if not _blank(rnd) else "Round"]
    for p in (fmt_amount(row.get("funding_amount_usd")), fmt_month(row.get("funding_date"))):
        if p:
            parts.append(p)
    return ", ".join(parts)


def fmt_size(row: pd.Series) -> str:
    if _blank(row.get("size_band")):
        return ""
    s = str(row["size_band"])
    extra = [str(row[k]) for k in ("size_method", "size_confidence") if not _blank(row.get(k))]
    return f"{s} ({', '.join(extra)})" if extra else s


def fmt_email(row: pd.Series) -> str:
    addr = row.get("founder_email")
    if _blank(addr):
        return ""
    mx = row.get("mx_ok")
    if _blank(mx):
        return str(addr)
    return f"{addr} · {'✓ MX ok' if bool(mx) else '✗ No MX record'}"


def to_display(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=COLUMNS)
    out = pd.DataFrame(index=df.index)
    out["Company"] = df["company"]
    out["Website"] = df["domain"].map(lambda d: None if _blank(d) else f"https://{d}")
    out["Market"] = df["market"].map(lambda m: MARKET_NAMES.get(m, m or ""))
    out["Company size"] = df.apply(fmt_size, axis=1)
    out["Funding"] = df.apply(fmt_funding, axis=1)
    out["Article"] = df["funding_url"]
    out["Hiring"] = df["pm_titles"].map(lambda t: "—" if _blank(t) else t)
    out["Job post"] = df["job_url"]
    out["Careers page"] = df["careers_url"].where(df["has_hiring"].astype(bool), None)
    out["Founder"] = df["founder"].fillna("")
    out["Title"] = [
        f"{t} · founder not confirmed" if role == "ceo" else t
        for t, role in zip(df["founder_title"].fillna(""), df.get("founder_role", [None] * len(df)),
                           strict=True)
    ]
    out["Email format"] = df["email_rule"].fillna("")
    out["Founder email"] = df.apply(fmt_email, axis=1)
    out["ICP"] = pd.to_numeric(df["icp_score"], errors="coerce")
    out["Status"] = df["draft_status"].map(lambda s: STATUS_LABELS.get(s, "") if s else "")
    return out[COLUMNS]


def column_config() -> dict[str, Any]:
    cc = st.column_config
    return {
        "Company": cc.TextColumn("Company", pinned=True, width="medium"),
        "Website": cc.LinkColumn("Website", display_text=r"https://(.*)", width="small"),
        "Market": cc.TextColumn("Market", width="small"),
        "Company size": cc.TextColumn("Company size", width="small"),
        "Funding": cc.TextColumn("Funding", width="medium"),
        "Article": cc.LinkColumn("Article", display_text="Article", width="small"),
        "Hiring": cc.TextColumn("Hiring", width="large", help="Open PM roles in your markets"),
        "Job post": cc.LinkColumn("Job post", display_text="Job post", width="small",
                                  help="Most recent matching job post; open the row for all"),
        "Careers page": cc.LinkColumn("Careers page", display_text="Careers page", width="small"),
        "Founder": cc.TextColumn("Founder", width="medium"),
        "Title": cc.TextColumn("Title", width="medium"),
        "Email format": cc.TextColumn("Email format", width="small"),
        "Founder email": cc.TextColumn("Founder email", width="medium"),
        "ICP": cc.NumberColumn("ICP", format="%d", width="small"),
        "Status": cc.TextColumn("Status", width="small"),
    }
