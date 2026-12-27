"""Results page: one row per founder (one row per company until founders are found)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import streamlit as st

from scout.db import repo
from scout.stages import export
from scout.ui import state
from scout.ui.components import detail_panel, table

engine = state.engine()
settings = state.settings()
# Job search off (signals.hiring: false): only funded companies are shown; companies found
# only through job listings stay in the database, hidden.
FUNDING_ONLY = not settings.signals.hiring

MARKETS = {"All": None, "Singapore": "SG", "UAE": "AE"}
SIGNALS = {"All": None, "Funding": "funding", "Hiring": "hiring"}

ss = st.session_state
ss.setdefault("results_table_key", 0)


def _close_detail() -> None:
    ss.results_table_key += 1  # new key clears the table selection


def _fmt_ts(iso: str | None) -> str:
    if not iso:
        return ""
    dt = datetime.fromisoformat(iso).replace(tzinfo=UTC).astimezone()
    return dt.strftime("%-d %b %Y, %H:%M")


# Header + controls -------------------------------------------------------
left, right = st.columns([2, 3], vertical_alignment="bottom")
with left:
    st.title("Results")
    founders, companies = repo.results_summary(engine, funding_only=FUNDING_ONLY)
    last = repo.latest_run(engine)
    last_txt = f" · last run {_fmt_ts(last.started_at)}" if last else " · no runs yet"
    st.markdown(
        f'<p class="scout-sub">{founders} founders at {companies} companies{last_txt}</p>',
        unsafe_allow_html=True,
    )
with right:
    c1, c2, c3 = st.columns([3, 3, 2], vertical_alignment="bottom")
    market = c1.segmented_control("Market", list(MARKETS), default="All", key="f_market")
    signal = (None if FUNDING_ONLY else
              c2.segmented_control("Signal", list(SIGNALS), default="All", key="f_signal"))
    export_slot = c3.empty()

search = st.text_input("Search", placeholder="Search company, role, founder or email",
                       label_visibility="collapsed", key="f_search")

filters = repo.ResultFilters(
    market=MARKETS.get(market or "All"), signal=SIGNALS.get(signal or "All"), search=search,
    funding_only=FUNDING_ONLY,
)
sig = (filters.market, filters.signal, filters.search)
if ss.get("results_filter_sig") != sig:  # filters changed: row indexes no longer line up
    ss.results_filter_sig = sig
    _close_detail()
raw = repo.results(engine, filters)
display = table.to_display(raw)

n_approved = len(export.approved_rows(engine, filters))
if export_slot.button(
    "Export CSV", type="primary", disabled=n_approved == 0, use_container_width=True,
    help=(f"Export {n_approved} approved draft(s) in this filter and mark them exported"
          if n_approved else "Approve drafts in the detail panel first"),
):
    ss.last_export = export.write_csv(engine, settings.data_dir, filters)
    st.rerun()

done = ss.get("last_export")
if done is not None and done.csv_path is not None:
    with st.container(border=True, key="card_export"):
        st.success(f"Exported {done.count} draft(s) to {done.csv_path}")
        if done.warning:
            st.warning(done.warning)
        d1, d2, d3 = st.columns([2, 2, 1])
        csv_path, txt_path = Path(done.csv_path), Path(done.txt_path)
        d1.download_button("Download CSV", data=csv_path.read_bytes(), file_name=csv_path.name,
                           mime="text/csv", use_container_width=True)
        d2.download_button("Download copy-ready text", data=txt_path.read_bytes(),
                           file_name=txt_path.name, mime="text/plain",
                           use_container_width=True)
        if d3.button("Dismiss", type="tertiary", use_container_width=True):
            ss.last_export = None
            st.rerun()

if raw.empty:
    if last is None:
        st.info("No results yet. Go to **Run** and press Run to search funding news and "
                "job listings.")
    else:
        st.info("No rows match these filters.")
    st.stop()

# Table + detail panel ------------------------------------------------------
selected: int | None = None
key = f"results_table_{ss.results_table_key}"
prev = ss.get(key)
if prev is not None and prev.selection.rows:
    selected = prev.selection.rows[0]

detail_col = None
if selected is not None and selected < len(raw):
    table_col, detail_col = st.columns([7, 3], gap="medium")
else:
    table_col = st.container()

with table_col:
    st.download_button(
        "Download table", data=display.to_csv(index=False).encode("utf-8"),
        file_name=f"scout-results-{datetime.now():%Y%m%d-%H%M}.csv", mime="text/csv",
        type="tertiary", help="The table as filtered, without drafts",
    )
    st.dataframe(
        display,
        key=key,
        hide_index=True,
        column_config=table.column_config(),
        on_select="rerun",
        selection_mode="single-row",
        height=min(38 + 35 * len(display), 720),
    )

if detail_col is not None and selected is not None:
    with detail_col:
        detail_panel.render(raw.iloc[selected], on_close=_close_detail)
