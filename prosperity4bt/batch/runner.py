import multiprocessing
import signal
from collections import defaultdict
from dataclasses import dataclass
from functools import reduce
from pathlib import Path
from typing import Optional

from prosperity4bt.batch.db import ensure_schema, finish_run, insert_algo_run, insert_run
from prosperity4bt.batch.discovery import AlgoSpec
from prosperity4bt.batch.worker import Task, WorkerResult, run_one
from prosperity4bt.data import has_day_data
from prosperity4bt.file_reader import FileReader, FileSystemReader, PackageResourcesReader
from prosperity4bt.models import BacktestResult, TradeMatchingMode
from prosperity4bt.output import final_total_pnl, merge_results, pnl_points, write_output


def _ignore_sigint() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)


@dataclass
class BatchSummary:
    run_id: int
    n_ok: int
    n_error: int
    duration_s: float
    logs_dir: Path = Path(".")


def parse_days(file_reader: FileReader, tokens: list[str]) -> list[tuple[int, int]]:
    if not tokens:
        raise ValueError("Provide at least one round or day token.")
    parsed: list[tuple[int, int]] = []
    for token in tokens:
        token = token.strip()
        if not token:
            continue
        if "-" in token:
            round_text, day_text = token.split("-", 1)
            round_num = int(round_text)
            day_num = int(day_text)
            if not has_day_data(file_reader, round_num, day_num):
                raise ValueError(f"No data found for round {round_num} day {day_num}.")
            parsed.append((round_num, day_num))
        else:
            round_num = int(token)
            found = [(round_num, d) for d in range(-5, 100) if has_day_data(file_reader, round_num, d)]
            if not found:
                raise ValueError(f"No data found for round {round_num}.")
            parsed.extend(found)
    return parsed


def _merge_days(results: list[BacktestResult], merge_pnl: bool) -> BacktestResult:
    return reduce(lambda a, b: merge_results(a, b, merge_pnl, True), results)


def run_batch(
    db_path: Path,
    specs: list[AlgoSpec],
    days_spec: str,
    parsed_days: list[tuple[int, int]],
    workers: int,
    label: Optional[str],
    match_trades: TradeMatchingMode,
    data_root: Optional[Path],
    merge_pnl: bool,
    backtests_dir: Path,
    progress_callback=None,
) -> BatchSummary:
    ensure_schema(db_path)
    run_id = insert_run(db_path, label, days_spec, len(specs), workers)
    logs_dir = backtests_dir / f"batch_{run_id}"
    logs_dir.mkdir(parents=True, exist_ok=True)

    tasks: list[Task] = [
        Task(algo_spec=s, round_num=r, day_num=d, match_trades=match_trades, data_root=data_root)
        for s in specs for r, d in parsed_days
    ]

    buckets: dict[str, list[WorkerResult]] = defaultdict(list)
    expected_per_algo = len(parsed_days)
    n_ok = 0
    n_error = 0
    total_start = __import__("time").monotonic()

    status = "complete"
    try:
        ctx = multiprocessing.get_context("spawn")
        with ctx.Pool(processes=workers, initializer=_ignore_sigint) as pool:
            try:
                for wr in pool.imap_unordered(run_one, tasks):
                    buckets[wr.algo_spec.name].append(wr)
                    if len(buckets[wr.algo_spec.name]) == expected_per_algo:
                        ok, err = _finalize_algo(
                            db_path, run_id, wr.algo_spec, buckets[wr.algo_spec.name],
                            logs_dir, merge_pnl,
                        )
                        n_ok += ok
                        n_error += err
                        if progress_callback is not None:
                            progress_callback(wr.algo_spec.name, ok, err)
            except KeyboardInterrupt:
                pool.terminate()
                pool.join()
                status = "aborted"
                raise
    finally:
        finish_run(db_path, run_id, status)

    return BatchSummary(
        run_id=run_id,
        n_ok=n_ok,
        n_error=n_error,
        duration_s=__import__("time").monotonic() - total_start,
        logs_dir=logs_dir,
    )


def _finalize_algo(
    db_path: Path,
    run_id: int,
    spec: AlgoSpec,
    worker_results: list[WorkerResult],
    logs_dir: Path,
    merge_pnl: bool,
) -> tuple[int, int]:
    errors = [wr for wr in worker_results if wr.error is not None]
    total_duration = sum(wr.duration_s for wr in worker_results)

    if errors:
        error_text = "\n\n---\n\n".join(
            f"[round {wr.round_num} day {wr.day_num}]\n{wr.error}" for wr in errors
        )
        insert_algo_run(
            db_path=db_path,
            run_id=run_id,
            algo_name=spec.name,
            algo_path=str(spec.path),
            algo_hash=spec.content_hash,
            exit_status="error",
            duration_s=total_duration,
            log_path=None,
            final_pnl=None,
            error=error_text,
            points=[],
        )
        return 0, 1

    worker_results_sorted = sorted(worker_results, key=lambda wr: (wr.round_num, wr.day_num))
    merged = _merge_days([wr.result for wr in worker_results_sorted], merge_pnl)  # type: ignore[arg-type]

    log_path = logs_dir / f"{spec.name}.log"
    write_output(log_path, merged)

    try:
        log_path_str = str(log_path.relative_to(Path.cwd()))
    except ValueError:
        log_path_str = str(log_path)

    insert_algo_run(
        db_path=db_path,
        run_id=run_id,
        algo_name=spec.name,
        algo_path=str(spec.path),
        algo_hash=spec.content_hash,
        exit_status="ok",
        duration_s=total_duration,
        log_path=log_path_str,
        final_pnl=final_total_pnl(merged),
        error=None,
        points=pnl_points(merged),
    )
    return 1, 0


def resolve_file_reader(data_root: Optional[Path]) -> FileReader:
    return FileSystemReader(data_root) if data_root is not None else PackageResourcesReader()
