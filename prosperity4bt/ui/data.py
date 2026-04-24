import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Optional, Union

import pandas as pd

RUN_COLUMNS = [
    "id",
    "started_at",
    "finished_at",
    "label",
    "n_algos",
    "n_workers",
    "status",
    "n_ok",
    "n_error",
    "duration_s",
]

ALGO_RUN_COLUMNS = [
    "id",
    "algo_name",
    "final_pnl",
    "duration_s",
    "exit_status",
    "error",
    "log_path",
]


def _empty_frame(columns: list[str]) -> pd.DataFrame:
    return pd.DataFrame(columns=columns)


def load_runs(db_path: Path) -> pd.DataFrame:
    if not db_path.exists():
        return _empty_frame(RUN_COLUMNS)

    query = """
        SELECT
            runs.id,
            runs.started_at,
            runs.finished_at,
            runs.label,
            runs.n_algos,
            runs.n_workers,
            runs.status,
            COALESCE(SUM(CASE WHEN algo_runs.exit_status = 'ok' THEN 1 ELSE 0 END), 0) AS n_ok,
            COALESCE(SUM(CASE WHEN algo_runs.exit_status = 'error' THEN 1 ELSE 0 END), 0) AS n_error
        FROM runs
        LEFT JOIN algo_runs ON algo_runs.run_id = runs.id
        GROUP BY
            runs.id,
            runs.started_at,
            runs.finished_at,
            runs.label,
            runs.n_algos,
            runs.n_workers,
            runs.status
        ORDER BY runs.id DESC
    """

    with closing(sqlite3.connect(db_path)) as connection:
        runs = pd.read_sql_query(query, connection)

    if runs.empty:
        return _empty_frame(RUN_COLUMNS)

    started_at = pd.to_datetime(runs["started_at"], utc=True, errors="coerce")
    finished_at = pd.to_datetime(runs["finished_at"], utc=True, errors="coerce")
    runs["duration_s"] = (finished_at - started_at).dt.total_seconds()
    return runs[RUN_COLUMNS]


def load_algo_runs(db_path: Path, run_id: int) -> pd.DataFrame:
    if not db_path.exists():
        return _empty_frame(ALGO_RUN_COLUMNS)

    query = """
        SELECT
            id,
            algo_name,
            final_pnl,
            duration_s,
            exit_status,
            error,
            log_path
        FROM algo_runs
        WHERE run_id = ?
        ORDER BY
            CASE WHEN exit_status = 'ok' THEN 0 ELSE 1 END,
            CASE WHEN exit_status = 'ok' THEN final_pnl END DESC,
            algo_name ASC
    """

    with closing(sqlite3.connect(db_path)) as connection:
        algo_runs = pd.read_sql_query(query, connection, params=(run_id,))

    if algo_runs.empty:
        return _empty_frame(ALGO_RUN_COLUMNS)

    return algo_runs[ALGO_RUN_COLUMNS]


def load_pnl_series(db_path: Path, run_id: int) -> pd.DataFrame:
    if not db_path.exists():
        return pd.DataFrame()

    query = """
        SELECT
            pnl_points.timestamp,
            algo_runs.algo_name,
            pnl_points.total_pnl
        FROM pnl_points
        INNER JOIN algo_runs ON algo_runs.id = pnl_points.algo_run_id
        WHERE algo_runs.run_id = ?
          AND algo_runs.exit_status = 'ok'
        ORDER BY pnl_points.timestamp ASC, algo_runs.algo_name ASC
    """

    with closing(sqlite3.connect(db_path)) as connection:
        pnl_points = pd.read_sql_query(query, connection, params=(run_id,))

    if pnl_points.empty:
        return pd.DataFrame()

    series = pnl_points.pivot(index="timestamp", columns="algo_name", values="total_pnl").sort_index()
    series.columns.name = None
    return series


def load_all_ok_algos(db_path: Path) -> pd.DataFrame:
    columns = ["id", "run_id", "label", "algo_name", "final_pnl", "started_at"]
    if not db_path.exists():
        return _empty_frame(columns)

    query = """
        SELECT
            algo_runs.id,
            algo_runs.run_id,
            runs.label,
            algo_runs.algo_name,
            algo_runs.final_pnl,
            runs.started_at
        FROM algo_runs
        INNER JOIN runs ON runs.id = algo_runs.run_id
        WHERE algo_runs.exit_status = 'ok'
        ORDER BY algo_runs.run_id DESC, algo_runs.algo_name ASC
    """

    with closing(sqlite3.connect(db_path)) as connection:
        df = pd.read_sql_query(query, connection)

    if df.empty:
        return _empty_frame(columns)
    return df[columns]


def load_pnl_series_for_algo_runs(db_path: Path, algo_run_ids: list[int]) -> pd.DataFrame:
    if not db_path.exists() or not algo_run_ids:
        return pd.DataFrame()

    placeholders = ",".join("?" * len(algo_run_ids))
    query = f"""
        SELECT
            pnl_points.algo_run_id,
            pnl_points.timestamp,
            algo_runs.run_id,
            algo_runs.algo_name,
            pnl_points.total_pnl
        FROM pnl_points
        INNER JOIN algo_runs ON algo_runs.id = pnl_points.algo_run_id
        WHERE pnl_points.algo_run_id IN ({placeholders})
        ORDER BY pnl_points.timestamp ASC
    """

    with closing(sqlite3.connect(db_path)) as connection:
        df = pd.read_sql_query(query, connection, params=algo_run_ids)

    if df.empty:
        return pd.DataFrame()

    df["series"] = "b" + df["run_id"].astype(str) + ": " + df["algo_name"]
    series = df.pivot_table(index="timestamp", columns="series", values="total_pnl", aggfunc="last").sort_index()
    series.columns.name = None
    return series


def load_log_text(log_path: Optional[Union[Path, str]]) -> str:
    if log_path is None:
        return "(log file not found)"

    path = Path(log_path)
    if not path.exists():
        return "(log file not found)"

    return path.read_text(encoding="utf-8")
