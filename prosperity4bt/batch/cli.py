import os
import sys
from pathlib import Path
from typing import Annotated, Optional

import typer
from typer import Argument, Option, Typer

from prosperity4bt.batch.discovery import discover_algos
from prosperity4bt.batch.runner import parse_days, resolve_file_reader, run_batch
from prosperity4bt.models import TradeMatchingMode

app = Typer(context_settings={"help_option_names": ["--help", "-h"]})


@app.command()
def cli(
    paths: Annotated[
        list[Path],
        Argument(help="Algorithm files and/or directories, followed by round/day tokens (e.g. `1`, `2-0`)."),
    ],
    workers: Annotated[int, Option("--workers", help="Worker pool size.")] = max(1, (os.cpu_count() or 2) - 1),
    label: Annotated[Optional[str], Option("--label", help="Free-text label stored with the run.")] = None,
    match_trades: Annotated[
        TradeMatchingMode, Option("--match-trades", help="How to match orders against market trades.")
    ] = TradeMatchingMode.all,
    db: Annotated[Path, Option("--db", help="SQLite database path.")] = Path("backtests/runs.db"),
    data: Annotated[
        Optional[Path],
        Option("--data", help="Custom data directory (same structure as prosperity4bt/resources)."),
    ] = None,
    merge_pnl: Annotated[bool, Option("--merge-pnl", help="Merge PnL across days.")] = True,
    no_progress: Annotated[bool, Option("--no-progress", help="Suppress per-algo completion lines.")] = False,
) -> None:
    day_tokens: list[str] = []
    algo_paths: list[Path] = []
    for item in paths:
        s = str(item)
        if s and s[0].isdigit():
            day_tokens.append(s)
        else:
            algo_paths.append(item)

    if not algo_paths:
        typer.echo("Error: provide at least one algorithm file or directory.", err=True)
        raise typer.Exit(1)
    if not day_tokens:
        typer.echo("Error: provide at least one round/day token (e.g. `1` or `2-0`).", err=True)
        raise typer.Exit(1)

    try:
        specs = discover_algos(algo_paths)
    except ValueError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1) from None

    file_reader = resolve_file_reader(data)
    try:
        parsed_days = parse_days(file_reader, day_tokens)
    except ValueError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1) from None

    effective_workers = max(1, min(workers, len(specs) * len(parsed_days)))
    days_spec = " ".join(day_tokens)

    def progress(name: str, ok: int, err: int) -> None:
        if no_progress:
            return
        status = "ok" if ok else "error"
        print(f"  {name:<20} {status}", flush=True)

    try:
        summary = run_batch(
            db_path=db,
            specs=specs,
            days_spec=days_spec,
            parsed_days=parsed_days,
            workers=effective_workers,
            label=label,
            match_trades=match_trades,
            data_root=data,
            merge_pnl=merge_pnl,
            backtests_dir=Path.cwd() / "backtests",
            progress_callback=progress,
        )
    except KeyboardInterrupt:
        typer.echo("Aborted.", err=True)
        raise typer.Exit(130) from None

    print()
    print(f"Batch {summary.run_id} complete: {summary.n_ok} ok, {summary.n_error} error ({summary.duration_s:.1f}s)")
    print(f"DB:   {db}")
    print(f"Logs: {summary.logs_dir}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
