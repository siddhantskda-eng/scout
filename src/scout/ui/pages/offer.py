"""Offer page: edit offer.md, keep every saved version, restore, and redraft open rows."""

from __future__ import annotations

from datetime import UTC, datetime

import streamlit as st

from scout import pipeline
from scout.db import repo
from scout.drafting import offer as offer_mod
from scout.ui import state

engine = state.engine()
settings = state.settings()
ss = st.session_state

state.page_header("Your offer", "Saved to offer.md. Every new draft uses the latest version.")

current = offer_mod.current(engine, settings.data_dir)
if ss.get("offer_loaded_version") != current.version_id:  # first load, save or restore
    ss.offer_text = current.text
    ss.offer_loaded_version = current.version_id

st.markdown("""<style>
.st-key-offer_text textarea { font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 13px; }
</style>""", unsafe_allow_html=True)


def _fmt(iso: str) -> str:
    dt = datetime.fromisoformat(iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone().strftime("%-d %b %Y, %H:%M:%S")


left, right = st.columns([3, 1], gap="large")
with left:
    st.text_area("offer.md", key="offer_text", height=420)
    b1, b2, note = st.columns([1, 2, 2], vertical_alignment="center")
    save = b1.button("Save", type="primary", use_container_width=True)
    save_redraft = b2.button(
        "Save and redraft open rows", use_container_width=True,
        disabled=pipeline.active_run_id() is not None,
        help="Founders with drafts waiting for review get new drafts with this offer",
    )
    if save or save_redraft:
        saved = offer_mod.save(engine, settings.data_dir, ss.offer_text)
        ss.offer_loaded_version = saved.version_id
        msg = "Saved"
        if save_redraft:
            ids = repo.open_person_ids(engine, funding_only=not settings.signals.hiring)
            if not ids:
                msg = "Saved. No open rows to redraft."
            else:
                try:
                    pipeline.redraft(ids)
                    msg = f"Saved. Redrafting {len(ids)} founder(s); progress is on the Run page."
                except pipeline.RunInProgress:
                    msg = "Saved. A run is in progress, so nothing was redrafted."
        ss.offer_note = msg
        st.rerun()
    if ss.get("offer_note"):
        note.success(ss.pop("offer_note"))
    with st.expander("Preview"):
        st.markdown(ss.offer_text)

with right, st.container(border=True, key="card_versions"):
    st.markdown("**Saved versions**")
    for v in offer_mod.versions(engine)[:20]:
        assert v.id is not None
        is_current = v.id == current.version_id
        t, act = st.columns([3, 2], vertical_alignment="center")
        t.markdown(_fmt(v.saved_at) + (" · **current**" if is_current else ""))
        if not is_current and act.button("Restore", key=f"restore_{v.id}", type="tertiary"):
            offer_mod.restore(engine, settings.data_dir, v.id)
            ss.offer_note = "Restored"
            st.rerun()
