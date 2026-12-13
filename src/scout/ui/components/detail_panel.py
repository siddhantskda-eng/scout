"""Row detail panel: company facts, founder evidence, hiring, funding, and the two drafts."""

from __future__ import annotations

import json
from collections.abc import Callable

import pandas as pd
import streamlit as st

from scout import pipeline
from scout.db import repo
from scout.db.models import Draft
from scout.drafting.checker import word_count
from scout.settings import MARKET_NAMES
from scout.ui import state
from scout.ui.components.table import _blank, fmt_funding, fmt_size

ss = st.session_state


def render(row: pd.Series, on_close: Callable[[], None]) -> None:
    with st.container(border=True, key="card_detail"):
        head, close = st.columns([5, 1], vertical_alignment="top")
        with head:
            if not _blank(row.get("founder")):
                st.subheader(str(row["founder"]))
                st.caption(f"{row.get('founder_title') or ''}, {row['company']}")
                if row.get("founder_role") == "ceo":
                    st.caption("CEO, founder not confirmed: no page named a founder, so the "
                               "named chief executive is shown instead.")
            else:
                st.subheader(str(row["company"]))
                market = str(row.get("market") or "")
                st.caption(MARKET_NAMES.get(market, market))
        with close:
            st.button("×", key="detail_close", on_click=on_close, help="Close details",
                      type="tertiary")

        # Company facts
        facts = []
        if not _blank(row.get("domain")):
            facts.append(f"[{row['domain']}](https://{row['domain']})")
        size = fmt_size(row)
        if size:
            facts.append(f"Size {size}")
        if not _blank(row.get("icp_score")):
            facts.append(f"ICP **{int(row['icp_score'])}**")
        if facts:
            st.markdown(" · ".join(facts))
        if not _blank(row.get("freezone")):
            st.warning(
                f"Registered in {row['freezone']}: its own GDPR-style data law applies. "
                "Review before contacting."
            )

        # Founder evidence and email
        if not _blank(row.get("evidence_quote")):
            src = str(row["founder_source_url"])
            label = src.split("://", 1)[-1].removeprefix("www.").rstrip("/")
            with st.container(border=True):
                st.markdown(f'Evidence: "{row["evidence_quote"]}"')
                st.markdown(f"Source: [{label}]({src})")
                st.caption("Confirmed by two independent sources"
                           if row.get("founder_confirmed") else "Single source")
            if not _blank(row.get("founder_email")):
                mx = row.get("mx_ok")
                mx_txt = ("MX ok" if mx else "No MX record") if not _blank(mx) else "MX unknown"
                st.markdown(f"To: `{row['founder_email']}` · {mx_txt}")
                if row.get("collision_flag"):
                    st.warning("Another founder here has the same first name: check the "
                               "address manually.")
        else:
            st.markdown(
                '<span class="scout-muted">No founder with cited evidence found yet. '
                "Run the founder stage, or check the company's About page.</span>",
                unsafe_allow_html=True,
            )

        st.markdown("**Hiring**")
        jobs = json.loads(row["pm_jobs_json"]) if not _blank(row.get("pm_jobs_json")) else []
        if jobs:
            for j in jobs:
                loc = f" · {j['location']}" if j.get("location") else ""
                st.markdown(f"- [{j['title']}]({j['job_url']}){loc}")
            if not _blank(row.get("careers_url")):
                st.markdown(f"[Careers page]({row['careers_url']})")
        else:
            st.markdown("—")

        st.markdown("**Funding**")
        funding = fmt_funding(row)
        if funding != "—" and not _blank(row.get("funding_url")):
            st.markdown(f"{funding} · [Article]({row['funding_url']})")
        else:
            st.markdown(funding)

        drafts_section(row)


def drafts_section(row: pd.Series) -> None:
    tabs = st.tabs(["Funding angle", "Hiring angle"])
    if _blank(row.get("person_id")):
        for tab in tabs:
            tab.markdown('<span class="scout-muted">Drafts need a founder with an email.</span>',
                         unsafe_allow_html=True)
        return
    engine = state.engine()
    person_id = int(row["person_id"])
    drafts = repo.person_drafts(engine, person_id)
    dnc = row.get("draft_status") == "do_not_contact"
    for tab, variant in zip(tabs, ("funding", "hiring"), strict=True):
        with tab:
            d = drafts.get(variant)
            if d is None:
                possible = bool(row.get("has_funding" if variant == "funding" else "has_hiring"))
                why = ("Not drafted yet. Run the Draft stage, or press Redraft." if possible else
                       "No funding round to cite." if variant == "funding" else
                       "No open PM role to cite.")
                st.markdown(f'<span class="scout-muted">{why}</span>', unsafe_allow_html=True)
                if possible and not dnc and not _blank(row.get("founder_email")):
                    _redraft_button(person_id, f"redraft_empty_{variant}_{person_id}")
                continue
            _draft_view(row, d, dnc)


def _draft_view(row: pd.Series, d: Draft, dnc: bool) -> None:
    assert d.id is not None
    engine = state.engine()
    body = d.edited_body or d.body
    st.markdown(f"To: `{row.get('founder_email') or ''}`")
    st.markdown(f"**{d.subject}**")
    badge = {"approved": "Approved", "exported": "Exported", "skipped": "Skipped"}
    meta = [badge.get(d.status, "Drafted"), f"{word_count(body)} words"]
    if d.edited_body:
        meta.append("edited")
    st.caption(" · ".join(meta))

    edit_key = f"editing_{d.id}"
    if ss.get(edit_key):
        new = st.text_area("Body", value=body, height=260, key=f"edit_body_{d.id}")
        save, cancel = st.columns(2)
        if save.button("Save edit", type="primary", key=f"save_edit_{d.id}",
                       use_container_width=True):
            repo.save_edit(engine, d.id, new)
            ss[edit_key] = False
            st.rerun()
        if cancel.button("Cancel", key=f"cancel_edit_{d.id}", use_container_width=True):
            ss[edit_key] = False
            st.rerun()
    else:
        with st.container(border=True):
            st.text(body)

    if not d.check_passed:
        st.warning("The fact check did not pass this draft. Check every claim against its "
                   "source before approving.")
    facts = json.loads(d.facts_json or "[]")
    if facts:
        with st.expander(f"Sources ({len(facts)})"):
            for f in facts:
                st.markdown(f"- {f['claim']} ([source]({f['source_url']}))")

    if dnc:
        st.error("On the do-not-contact list: excluded from drafting and export.")
        return
    if d.status == "exported":
        st.caption("Exported. Sending happens outside Scout.")
        return

    a, e, r, k = st.columns(4)
    if a.button("Approve", type="primary", key=f"approve_{d.id}", use_container_width=True,
                disabled=d.status == "approved"):
        repo.set_draft_status(engine, d.id, "approved")
        st.rerun()
    if e.button("Edit", key=f"edit_{d.id}", use_container_width=True):
        ss[edit_key] = True
        st.rerun()
    with r:
        _redraft_button(d.person_id, f"redraft_{d.id}")
    if k.button("Skip", key=f"skip_{d.id}", use_container_width=True,
                disabled=d.status == "skipped"):
        repo.set_draft_status(engine, d.id, "skipped")
        st.rerun()
    with st.container(key=f"dnc_{d.id}"):
        if st.button("Do not contact", key=f"dnc_btn_{d.id}", use_container_width=True,
                     help="Never draft or export to this address again"):
            repo.add_dnc(engine, address=str(row["founder_email"]),
                         reason="marked in review")
            st.rerun()


def _redraft_button(person_id: int, key: str) -> None:
    if st.button("Redraft", key=key, use_container_width=True,
                 help="Write both angles again with the current offer (runs in the background)",
                 disabled=pipeline.active_run_id() is not None):
        try:
            pipeline.redraft([person_id])
        except pipeline.RunInProgress:
            st.warning("A run is in progress. Try again when it finishes.")
            return
        st.toast("Redrafting in the background. Progress is on the Run page.")
