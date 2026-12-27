"""Run page: pick markets, signals and lookback, press Run, watch stage progress.

Live progress polls the DB once a second while a run is active (progress lives only in the
DB, so a reopened tab sees the live run). Re-run, Cancel, Resume, the budget line and the
cost per stage and per company are all here.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import streamlit as st

from scout import pipeline
from scout.db import repo
from scout.pipeline.registry import STAGE_INFO, build_stages
from scout.pipeline.runner import RESUMABLE
from scout.ui import state

engine = state.engine()
settings = state.settings()
built = build_stages()

state.page_header(
    "Run a search", "Pick what to look for, then press Run. Nothing runs on a schedule."
)

last = repo.latest_run(engine)
last_params = json.loads(last.params_json) if last else {}

c1, c2, c3 = st.columns(3)
with c1, st.container(border=True, key="card_markets"):
    st.markdown("**Markets**")
    sg = st.checkbox("Singapore", value="SG" in last_params.get("markets", ["SG"]))
    ae = st.checkbox("UAE (Dubai, Abu Dhabi)", value="AE" in last_params.get("markets", ["AE"]))
with c2, st.container(border=True, key="card_signals"):
    st.markdown("**Signals**")
    funding = st.checkbox(
        "Raised funds", value="funding" in last_params.get("signals", ["funding"]),
        help="Funding rounds from startup news: RSS feeds and site searches ("
             + ", ".join([*settings.news.feeds, *settings.news.search_sites])
             + "), read by the small model",
    )
    if settings.signals.hiring:
        hiring = st.checkbox(
            "Hiring PM roles", value="hiring" in last_params.get("signals", ["hiring"])
        )
    else:
        hiring = False
        st.caption("Job search is off (signals.hiring: false in config): only funded "
                   "companies are researched.")
with c3, st.container(border=True, key="card_lookback"):
    st.markdown("**Funded within**")
    options = {"12 months": 12, "6 months": 6, "3 months": 3}
    default = next(
        (i for i, v in enumerate(options.values()) if v == last_params.get("lookback_months")), 0
    )
    lookback = st.selectbox("Funded within", list(options), index=default,
                            label_visibility="collapsed")
    st.caption("Stages: pre-seed to Series B")

running_id = pipeline.active_run_id()
markets = [m for m, on in (("SG", sg), ("AE", ae)) if on]
signals = [s for s, on in (("funding", funding), ("hiring", hiring)) if on]

STOP_OPTIONS = {"Run every stage": None,
                "Stop after enrich (review sizes first)": "enrich",
                "Stop after emails (founders and emails, no drafts)": "emails"}
stop_label = st.radio(
    "Stop after", list(STOP_OPTIONS), horizontal=True, label_visibility="collapsed",
    index=list(STOP_OPTIONS.values()).index(last_params.get("stop_after"))
    if last_params.get("stop_after") in STOP_OPTIONS.values() else 0,
    help="Run, Continue and Resume stop after the chosen stage.",
)
stop_after = STOP_OPTIONS[stop_label]
b1, b2, b3 = st.columns([1, 1, 5], vertical_alignment="center")
label = "Run again" if last else "Run"
if b1.button(label, type="primary", disabled=running_id is not None or not markets or not signals,
             use_container_width=True):
    try:
        pipeline.start_run(pipeline.RunParams(
            markets, signals, options[lookback],
            stop_after=stop_after))
    except pipeline.RunInProgress:
        st.warning("A run is already in progress.")
    st.rerun()
if running_id is not None:
    cancelling = bool(last and last.id == running_id and last.cancel_requested)
    if b2.button("Cancel", use_container_width=True, disabled=cancelling):
        pipeline.cancel_run(running_id, engine)
        st.rerun()
    if cancelling:
        b3.caption("Cancelling: items already in progress finish first.")
elif last is not None and last.id is not None and last.status in RESUMABLE:
    if b2.button("Resume", use_container_width=True,
                 help=f"Continue run {last.id} ({last.status}); finished items are not redone"):
        try:
            pipeline.resume_run(last.id, stop_after=stop_after)
        except pipeline.RunInProgress:
            st.warning("A run is already in progress.")
        st.rerun()
    b3.caption(f"The last run was {last.status}. Resume continues where it stopped.")
elif (last is not None and last.id is not None and last.status == "done"
      and last_params.get("stop_after")):
    if b2.button("Continue", use_container_width=True,
                 help="Run the stages after the stop point, up to the stop chosen above"):
        try:
            pipeline.continue_run(last.id, stop_after=stop_after)
        except pipeline.RunInProgress:
            st.warning("A run is already in progress.")
        st.rerun()
    b3.caption(f"Stopped after {last_params['stop_after']}. Review Results, then press "
               "Continue.")
if not markets or not signals:
    st.caption("Pick at least one market and one signal.")


def _fmt_ts(iso: str | None) -> str:
    if not iso:
        return ""
    return datetime.fromisoformat(iso).replace(tzinfo=UTC).astimezone().strftime("%-d %b %Y, %H:%M")


def _duration(start: str | None, end: str | None) -> str:
    if not start:
        return ""
    t0 = datetime.fromisoformat(start)
    t1 = datetime.fromisoformat(end) if end else datetime.now(UTC)
    secs = int((t1 - t0).total_seconds())
    return f"{secs // 60}m {secs % 60:02d}s" if secs >= 60 else f"{secs}s"


def _result_text(name: str, counts: dict[str, int], failed: int) -> str:
    if name == "discover":
        companies, roles = counts.get("companies_hiring", 0), counts.get("pm_roles", 0)
        txt = f"{companies} hiring · {roles} PM roles"
        if "funding_rounds" in counts:
            txt += f" · {counts['funding_rounds']} funding rounds"
        if counts.get("new_companies"):
            txt += f" · {counts['new_companies']} new from job search"
    elif name == "founders":
        txt = f"{counts.get('founders', 0)} founders"
        if counts.get("ceos"):
            txt += f" · {counts['ceos']} CEOs (no founder named)"
        if counts.get("dropped"):
            txt += f" · {counts['dropped']} dropped (no evidence, or not needed)"
        if counts.get("web_searches"):
            txt += f" · {counts['web_searches']} web searches"
        if counts.get("too_large"):
            txt += f" · {counts['too_large']} skipped by company size"
        if counts.get("recruiters"):
            txt += f" · {counts['recruiters']} recruiters skipped"
        if counts.get("unknown_size"):
            txt += f" · {counts['unknown_size']} of unknown size skipped"
    elif name == "emails":
        txt = f"{counts.get('emails', 0)} emails"
        if counts.get("no_mx"):
            txt += f", {counts['no_mx']} no MX"
        if counts.get("collisions"):
            txt += f", {counts['collisions']} collisions"
    elif name == "draft":
        txt = f"{counts.get('drafts', 0)} drafts"
        if counts.get("check_failed"):
            txt += f" · {counts['check_failed']} failed the fact check"
    elif name == "enrich":
        txt = f"{counts.get('sized', 0)} sized · {counts.get('domains', 0)} domains"
        if counts.get("size_by_model"):
            txt += f" ({counts['size_by_model']} sized by the model)"
        if counts.get("websites_by_search"):
            txt += f" · {counts['websites_by_search']} websites found by web search"
    else:
        txt = ", ".join(f"{v} {k}" for k, v in counts.items())
    return txt + (f" · {failed} failed" if failed else "")


def _usd(v: float) -> str:
    return f"USD {v:.2f}" if v >= 0.01 or v == 0 else "USD <0.01"


@st.fragment(run_every=1 if running_id is not None else None)
def stages_card() -> None:
    run = repo.latest_run(engine)
    overview = repo.stage_overview(engine)
    is_running = pipeline.active_run_id() is not None
    if not is_running and st.session_state.get("_was_running"):
        st.session_state["_was_running"] = False
        st.rerun(scope="app")  # refresh buttons once the run ends
    st.session_state["_was_running"] = is_running

    with st.container(border=True, key="card_stages"):
        st.markdown("**Pipeline stages**")
        for info in STAGE_INFO:
            run_id, p = overview.get(info.name, (None, None))
            is_built = info.name in built or not info.pipeline
            if p and p.status == "done":
                colour = "#16A34A"
            elif p and p.status == "running":
                colour = "#3A4FD6"
            elif p and p.status in ("failed", "interrupted", "cancelled", "stopped_budget"):
                colour = "#DC2626"
            else:
                colour = "#9CA3AF"
            dot, name, result, action = st.columns([0.3, 5, 4, 1.3], vertical_alignment="center")
            dot.markdown(f'<span class="scout-dot" style="background:{colour}"></span>',
                         unsafe_allow_html=True)
            desc = info.description
            if not is_built:
                desc += f" (build step {info.build_step})"
            name.markdown(f"**{info.label}** <span class='scout-muted'>{desc}</span>",
                          unsafe_allow_html=True)
            if not info.pipeline:
                waiting = len(repo.open_person_ids(
                    engine, funding_only=not settings.signals.hiring))
                result.markdown(f"{waiting} waiting" if waiting else "nothing waiting")
            elif p and p.status == "running":
                result.progress(p.done / p.total if p.total else 0.0,
                                text=f"{p.done}/{p.total}"
                                     + (f" · {_usd(p.cost_usd)}" if p.cost_usd else ""))
            elif p:
                txt = {"stopped_budget": "Stopped: run budget reached",
                       "cancelled": f"Cancelled at {p.done}/{p.total}",
                       "interrupted": f"Interrupted at {p.done}/{p.total}"}.get(
                    p.status, _result_text(info.name, p.counts, p.failed))
                if p.cost_usd:
                    txt += f" · {_usd(p.cost_usd)}"
                if run is not None and run_id != run.id:
                    txt += f" <span class='scout-muted'>(run {run_id})</span>"
                result.markdown(txt, unsafe_allow_html=True)
            if action.button("Re-run", key=f"rerun_{info.name}",
                             disabled=not info.pipeline or not is_built or is_running
                             or run is None,
                             help="Run this stage again; finished items are not redone",
                             use_container_width=True):
                assert run is not None and run.id is not None
                try:
                    pipeline.rerun_stage(run_id or run.id, info.name)
                except pipeline.RunInProgress:
                    st.warning("A run is already in progress.")
                st.rerun(scope="app")
            if p and p.errors:
                with st.expander(f"{len(p.errors)} failed in {info.label}"):
                    for key, err in p.errors:
                        st.markdown(f"- `{key}`: {err}")

    if run is None:
        st.caption("No runs yet")
        return
    status = "" if run.status == "done" else f" · {run.status.replace('_', ' ')}"
    tokens = run.input_tokens + run.output_tokens
    st.caption(
        f"Last run: {_fmt_ts(run.started_at)} · {_duration(run.started_at, run.finished_at)}"
        f" · OpenAI cost {_usd(run.cost_usd)} of {settings.limits.max_usd_per_run:.2f} budget"
        f" · {tokens:,} tokens{status}"
    )
    if run.status == "stopped_budget":
        st.warning(
            f"This run reached its budget of USD {settings.limits.max_usd_per_run:.2f} and "
            "stopped calling OpenAI. Raise limits.max_usd_per_run in config.yaml and restart "
            "Scout, or start a new run."
        )
    if run.cost_usd and run.id is not None:
        with st.expander("Cost by company"):
            st.dataframe(repo.cost_by_company(engine, run.id), hide_index=True,
                         column_config={"Cost USD": st.column_config.NumberColumn(
                             format="%.4f")})


stages_card()
