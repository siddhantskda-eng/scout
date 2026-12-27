"""Scout CLI. Same pipeline service as the UI; no business logic here."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import Annotated

import typer

from scout import pipeline
from scout.db import repo
from scout.db.session import migrate
from scout.log import configure
from scout.pipeline.registry import STAGE_INFO, build_stages
from scout.settings import config_path, get_settings

app = typer.Typer(help="Scout: startup outreach research, run locally.", no_args_is_help=True)

MarketOpt = Annotated[
    list[str] | None, typer.Option("--market", "-m", help="SG and/or AE (default: both)")
]
SignalOpt = Annotated[
    list[str] | None, typer.Option("--signal", "-s", help="funding and/or hiring (default: both)")
]


def _boot() -> None:
    s = get_settings()
    s.ensure_dirs()
    configure(s.data_dir / "logs")
    migrate()
    pipeline.mark_interrupted()


def _print_progress(run_id: int) -> None:
    from scout.db.session import get_engine

    engine = get_engine()
    run = repo.get_run(engine, run_id)
    typer.echo(f"Run {run_id}: {run.status if run else '?'}")
    progress = repo.run_progress(engine, run_id)
    order = [s.name for s in STAGE_INFO]
    for name, p in sorted(progress.items(), key=lambda kv: order.index(kv[0])):
        counts = ", ".join(f"{k} {v}" for k, v in p.counts.items())
        typer.echo(
            f"  {name:<9} {p.status:<10} {p.done}/{p.total}  ok {p.ok}  skipped {p.skipped}"
            f"  failed {p.failed}  {counts}"
        )
        for key, err in p.errors:
            typer.echo(f"     ✗ {key}: {err}")
    founders, companies = repo.results_summary(
        engine, funding_only=not get_settings().signals.hiring)
    typer.echo(f"Results: {founders} founders at {companies} companies (see `scout ui`)")


@app.command()
def run(
    market: MarketOpt = None,
    signal: SignalOpt = None,
    lookback: Annotated[int, typer.Option(help="Funded within N months")] = 12,
    stop_after: Annotated[str | None, typer.Option(
        help="enrich or emails: stop there; continue later with `scout continue`")] = None,
) -> None:
    """Run every built stage in the foreground."""
    _boot()
    params = pipeline.RunParams(
        markets=[m.upper() for m in market] if market else ["SG", "AE"],
        signals=get_settings().active_signals(
            [x.lower() for x in signal] if signal else ["funding", "hiring"]),
        lookback_months=lookback,
        stop_after=stop_after,
    )
    run_id = pipeline.start_run(params, background=False)
    _print_progress(run_id)


@app.command(name="continue")
def continue_(
    run_id: Annotated[int | None, typer.Option(help="Run to continue (default: latest)")] = None,
    stop_after: Annotated[str | None, typer.Option(
        help="Stop again after this stage, e.g. emails (default: run to the end)")] = None,
) -> None:
    """Run the stages a `--stop-after` run left out, or resume a cancelled run."""
    _boot()
    from scout.db.session import get_engine

    run = repo.get_run(get_engine(), run_id) if run_id else repo.latest_run(get_engine())
    if run is None or run.id is None:
        typer.echo("No runs yet.")
        raise typer.Exit(1)
    try:
        if run.status in pipeline.RESUMABLE:
            pipeline.resume_run(run.id, stop_after=stop_after, background=False)
        else:
            pipeline.continue_run(run.id, stop_after=stop_after, background=False)
    except ValueError as exc:
        typer.echo(str(exc))
        raise typer.Exit(1) from exc
    _print_progress(run.id)


@app.command()
def stage(
    name: Annotated[str, typer.Argument(help="discover, enrich, founders, emails, draft, export")],
    run_id: Annotated[int | None, typer.Option(help="Run to resume (default: latest)")] = None,
) -> None:
    """Re-run one stage for a run; resumes from items already done."""
    _boot()
    if name == "export":
        typer.echo("Export is a review step: use `scout export` (approved drafts only).")
        raise typer.Exit(1)
    if name not in build_stages():
        built = ", ".join(build_stages())
        step = next((s.build_step for s in STAGE_INFO if s.name == name), None)
        typer.echo(f"Stage '{name}' is not built yet (build step {step}). Built: {built}")
        raise typer.Exit(1)
    from scout.db.session import get_engine

    if run_id is None:
        latest = repo.latest_run(get_engine())
        if latest is None or latest.id is None:
            typer.echo("No runs yet. Use `scout run` first.")
            raise typer.Exit(1)
        run_id = latest.id
    pipeline.rerun_stage(run_id, name, background=False)
    _print_progress(run_id)


@app.command()
def export(market: MarketOpt = None, signal: SignalOpt = None) -> None:
    """Export approved drafts to data/exports/ (CSV + copy-ready text); marks them exported."""
    _boot()
    from scout.db.session import get_engine
    from scout.stages.export import write_csv

    markets = [m.upper() for m in market] if market else []
    signals = [x.lower() for x in signal] if signal else []
    filters = repo.ResultFilters(market=markets[0] if len(markets) == 1 else None,
                                 signal=signals[0] if len(signals) == 1 else None,
                                 funding_only=not get_settings().signals.hiring)
    res = write_csv(get_engine(), get_settings().data_dir, filters)
    if not res.count:
        typer.echo("No approved drafts to export. Approve drafts in the UI first.")
        return
    typer.echo(f"Exported {res.count} draft(s):\n  {res.csv_path}\n  {res.txt_path}")
    if res.warning:
        typer.echo(f"Warning: {res.warning}")


@app.command()
def ui(port: int = 8501) -> None:
    """Open the Streamlit UI at http://localhost:8501."""
    _boot()
    app_path = Path(__file__).parent / "ui" / "app.py"
    cmd = [sys.executable, "-m", "streamlit", "run", str(app_path),
           "--server.port", str(port), "--browser.gatherUsageStats", "false"]
    raise typer.Exit(subprocess.call(cmd))


@app.command()
def doctor() -> None:
    """Check Python, config, database, API key, DNS and source reachability."""
    from scout.doctor import run_checks

    ok = asyncio.run(run_checks(typer.echo))
    raise typer.Exit(0 if ok else 1)


@app.callback()
def _main() -> None:
    if not Path(config_path()).exists():
        typer.echo("Note: no config.yaml found; using built-in defaults.", err=True)


if __name__ == "__main__":
    app()
