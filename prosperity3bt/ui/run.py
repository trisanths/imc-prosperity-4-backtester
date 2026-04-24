import hashlib
import importlib.util
import sqlite3
import sys
import time
import traceback
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from prosperity3bt.data import has_day_data
from prosperity3bt.file_reader import FileReader, FileSystemReader, PackageResourcesReader
from prosperity3bt.models import BacktestResult, TradeMatchingMode
from prosperity3bt.runner import run_backtest

ACTIVITY_LOG_HEADER = (
    "day;timestamp;product;bid_price_1;bid_volume_1;bid_price_2;bid_volume_2;"
    "bid_price_3;bid_volume_3;ask_price_1;ask_volume_1;ask_price_2;ask_volume_2;"
    "ask_price_3;ask_volume_3;mid_price;profit_and_loss\n"
)


@dataclass
class UploadedAlgorithm:
    name: str
    content: bytes


@dataclass
class RunSummary:
    run_id: int
    ok_count: int
    error_count: int


def ensure_schema(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                label TEXT,
                rounds_spec TEXT NOT NULL,
                n_algos INTEGER NOT NULL,
                n_workers INTEGER NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('running', 'complete', 'aborted'))
            );

            CREATE TABLE IF NOT EXISTS algo_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                algo_name TEXT NOT NULL,
                algo_path TEXT NOT NULL,
                algo_hash TEXT NOT NULL,
                log_path TEXT,
                final_pnl REAL,
                duration_s REAL,
                exit_status TEXT NOT NULL CHECK (exit_status IN ('ok', 'error')),
                error TEXT
            );

            CREATE TABLE IF NOT EXISTS pnl_points (
                algo_run_id INTEGER NOT NULL REFERENCES algo_runs(id) ON DELETE CASCADE,
                timestamp INTEGER NOT NULL,
                total_pnl REAL NOT NULL,
                PRIMARY KEY (algo_run_id, timestamp)
            );

            CREATE INDEX IF NOT EXISTS idx_algo_runs_run_id ON algo_runs(run_id);
            """
        )
        connection.commit()


def parse_days(file_reader: FileReader, days_spec: str) -> list[tuple[int, int]]:
    parsed_days: list[tuple[int, int]] = []
    tokens = [token.strip() for token in days_spec.split() if token.strip()]
    if not tokens:
        raise ValueError("Enter at least one round or day, for example `1` or `1-0`.")

    for token in tokens:
        if "-" in token:
            round_text, day_text = token.split("-", 1)
            round_num = int(round_text)
            day_num = int(day_text)

            if not has_day_data(file_reader, round_num, day_num):
                raise ValueError(f"No data found for round {round_num} day {day_num}.")

            parsed_days.append((round_num, day_num))
        else:
            round_num = int(token)
            round_days = []
            for day_num in range(-5, 100):
                if has_day_data(file_reader, round_num, day_num):
                    round_days.append((round_num, day_num))

            if not round_days:
                raise ValueError(f"No data found for round {round_num}.")

            parsed_days.extend(round_days)

    return parsed_days


def run_uploaded_algorithms(
    db_path: Path,
    uploads: list[UploadedAlgorithm],
    days_spec: str,
    label: Optional[str],
    match_trades: TradeMatchingMode,
    merge_pnl: bool,
    data_root: Optional[Path] = None,
) -> RunSummary:
    if not uploads:
        raise ValueError("Upload at least one `.py` file.")

    algo_names = [Path(upload.name).stem for upload in uploads]
    duplicate_names = sorted({name for name in algo_names if algo_names.count(name) > 1})
    if duplicate_names:
        raise ValueError(f"Duplicate algorithm name: {duplicate_names[0]}.")

    file_reader = FileSystemReader(data_root) if data_root is not None else PackageResourcesReader()
    parsed_days = parse_days(file_reader, days_spec)

    ensure_schema(db_path)
    run_id = _insert_run(db_path, label, days_spec, len(uploads))
    uploads_dir = Path.cwd() / "backtests" / "uploads" / f"batch_{run_id}"
    logs_dir = Path.cwd() / "backtests" / f"batch_{run_id}"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)

    ok_count = 0
    error_count = 0
    try:
        for upload in uploads:
            algo_path = _write_upload(uploads_dir, upload)
            duration_start = time.monotonic()
            try:
                results = _run_algorithm(algo_path, file_reader, parsed_days, match_trades)
                merged_result = _merge_all(results, merge_pnl)
                log_path = logs_dir / f"{algo_path.stem}.log"
                write_output(log_path, merged_result)
                duration_s = time.monotonic() - duration_start
                final_pnl = final_total_pnl(merged_result)
                points = pnl_points(merged_result)
                _insert_algo_run(
                    db_path,
                    run_id,
                    algo_path,
                    "ok",
                    duration_s,
                    upload.content,
                    log_path,
                    final_pnl,
                    None,
                    points,
                )
                ok_count += 1
            except Exception:
                duration_s = time.monotonic() - duration_start
                _insert_algo_run(
                    db_path,
                    run_id,
                    algo_path,
                    "error",
                    duration_s,
                    upload.content,
                    None,
                    None,
                    traceback.format_exc(),
                    [],
                )
                error_count += 1

        _finish_run(db_path, run_id, "complete")
    except BaseException:
        _finish_run(db_path, run_id, "aborted")
        raise

    return RunSummary(run_id=run_id, ok_count=ok_count, error_count=error_count)


def _insert_run(db_path: Path, label: Optional[str], rounds_spec: str, n_algos: int) -> int:
    with closing(sqlite3.connect(db_path)) as connection:
        cursor = connection.execute(
            """
            INSERT INTO runs (started_at, finished_at, label, rounds_spec, n_algos, n_workers, status)
            VALUES (?, NULL, ?, ?, ?, ?, 'running')
            """,
            (datetime.now(timezone.utc).isoformat(), label or None, rounds_spec, n_algos, 1),
        )
        connection.commit()
        return int(cursor.lastrowid)


def _finish_run(db_path: Path, run_id: int, status: str) -> None:
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute(
            "UPDATE runs SET finished_at = ?, status = ? WHERE id = ?",
            (datetime.now(timezone.utc).isoformat(), status, run_id),
        )
        connection.commit()


def _write_upload(uploads_dir: Path, upload: UploadedAlgorithm) -> Path:
    filename = Path(upload.name).name
    if not filename.endswith(".py"):
        raise ValueError(f"{filename} is not a Python file.")

    path = uploads_dir / filename
    path.write_bytes(upload.content)
    return path


def _run_algorithm(
    algo_path: Path,
    file_reader: FileReader,
    parsed_days: list[tuple[int, int]],
    match_trades: TradeMatchingMode,
) -> list[BacktestResult]:
    module = _load_algorithm_module(algo_path)
    if not hasattr(module, "Trader"):
        raise ValueError(f"{algo_path.name} does not expose a Trader class.")

    results = []
    for round_num, day_num in parsed_days:
        results.append(
            run_backtest(
                module.Trader(),
                file_reader,
                round_num,
                day_num,
                False,
                match_trades,
                True,
                False,
            )
        )

    return results


def _load_algorithm_module(algo_path: Path) -> Any:
    module_hash = hashlib.sha1(str(algo_path).encode("utf-8")).hexdigest()[:12]
    module_name = f"_prosperity3bt_ui_{algo_path.stem}_{module_hash}"
    spec = importlib.util.spec_from_file_location(module_name, algo_path)
    if spec is None or spec.loader is None:
        raise ValueError(f"Could not import {algo_path.name}.")

    module = importlib.util.module_from_spec(spec)
    sys.modules.pop(module_name, None)
    sys.modules[module_name] = module
    algo_dir = str(algo_path.parent)
    package_dir = str(Path(__file__).parents[1])
    added_paths = []
    for path in [algo_dir, package_dir]:
        if path not in sys.path:
            sys.path.insert(0, path)
            added_paths.append(path)
    try:
        spec.loader.exec_module(module)
    finally:
        for path in added_paths:
            sys.path.remove(path)
    return module


def _merge_all(results: list[BacktestResult], merge_pnl: bool) -> BacktestResult:
    if not results:
        raise ValueError("No backtest results were produced.")

    merged_result = results[0]
    for result in results[1:]:
        merged_result = merge_results(merged_result, result, merge_pnl)

    return merged_result


def merge_results(a: BacktestResult, b: BacktestResult, merge_profit_loss: bool) -> BacktestResult:
    sandbox_logs = a.sandbox_logs[:]
    activity_logs = a.activity_logs[:]
    trades = a.trades[:]

    a_last_timestamp = a.activity_logs[-1].timestamp
    timestamp_offset = a_last_timestamp + 100

    sandbox_logs.extend([row.with_offset(timestamp_offset) for row in b.sandbox_logs])
    trades.extend([row.with_offset(timestamp_offset) for row in b.trades])

    if merge_profit_loss:
        profit_loss_offsets = defaultdict(float)
        for row in reversed(a.activity_logs):
            if row.timestamp != a_last_timestamp:
                break

            profit_loss_offsets[row.columns[2]] = row.columns[-1]

        activity_logs.extend(
            [row.with_offset(timestamp_offset, profit_loss_offsets[row.columns[2]]) for row in b.activity_logs]
        )
    else:
        activity_logs.extend([row.with_offset(timestamp_offset, 0) for row in b.activity_logs])

    return BacktestResult(a.round_num, a.day_num, sandbox_logs, activity_logs, trades)


def write_output(output_file: Path, merged_result: BacktestResult) -> None:
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with output_file.open("w+", encoding="utf-8") as file:
        file.write("Sandbox logs:\n")
        for row in merged_result.sandbox_logs:
            file.write(str(row))

        file.write("\n\n\nActivities log:\n")
        file.write(ACTIVITY_LOG_HEADER)
        file.write("\n".join(map(str, merged_result.activity_logs)))

        file.write("\n\n\n\n\nTrade History:\n")
        file.write("[\n")
        file.write(",\n".join(map(str, merged_result.trades)))
        file.write("]")


def final_total_pnl(result: BacktestResult) -> float:
    last_timestamp = result.activity_logs[-1].timestamp
    total = 0.0
    for row in reversed(result.activity_logs):
        if row.timestamp != last_timestamp:
            break
        total += row.columns[-1]
    return total


def pnl_points(result: BacktestResult) -> list[tuple[int, float]]:
    totals: dict[int, float] = defaultdict(float)
    for row in result.activity_logs:
        totals[row.timestamp] += row.columns[-1]
    return sorted(totals.items())


def _insert_algo_run(
    db_path: Path,
    run_id: int,
    algo_path: Path,
    exit_status: str,
    duration_s: float,
    content: bytes,
    log_path: Optional[Path],
    final_pnl: Optional[float],
    error: Optional[str],
    points: list[tuple[int, float]],
) -> None:
    relative_log_path = None
    if log_path is not None:
        try:
            relative_log_path = str(log_path.relative_to(Path.cwd()))
        except ValueError:
            relative_log_path = str(log_path)

    with closing(sqlite3.connect(db_path)) as connection:
        cursor = connection.execute(
            """
            INSERT INTO algo_runs (
                run_id,
                algo_name,
                algo_path,
                algo_hash,
                log_path,
                final_pnl,
                duration_s,
                exit_status,
                error
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                algo_path.stem,
                str(algo_path),
                hashlib.sha1(content).hexdigest(),
                relative_log_path,
                final_pnl,
                duration_s,
                exit_status,
                error,
            ),
        )
        algo_run_id = int(cursor.lastrowid)
        connection.executemany(
            "INSERT INTO pnl_points (algo_run_id, timestamp, total_pnl) VALUES (?, ?, ?)",
            [(algo_run_id, timestamp, total_pnl) for timestamp, total_pnl in points],
        )
        connection.commit()
