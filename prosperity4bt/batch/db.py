import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

SCHEMA = """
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


def ensure_schema(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(SCHEMA)
        conn.commit()


def insert_run(
    db_path: Path,
    label: Optional[str],
    rounds_spec: str,
    n_algos: int,
    n_workers: int,
) -> int:
    with closing(sqlite3.connect(db_path)) as conn:
        cur = conn.execute(
            """
            INSERT INTO runs (started_at, finished_at, label, rounds_spec, n_algos, n_workers, status)
            VALUES (?, NULL, ?, ?, ?, ?, 'running')
            """,
            (datetime.now(timezone.utc).isoformat(), label, rounds_spec, n_algos, n_workers),
        )
        conn.commit()
        return int(cur.lastrowid)


def finish_run(db_path: Path, run_id: int, status: str) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "UPDATE runs SET finished_at = ?, status = ? WHERE id = ?",
            (datetime.now(timezone.utc).isoformat(), status, run_id),
        )
        conn.commit()


def insert_algo_run(
    db_path: Path,
    run_id: int,
    algo_name: str,
    algo_path: str,
    algo_hash: str,
    exit_status: str,
    duration_s: float,
    log_path: Optional[str],
    final_pnl: Optional[float],
    error: Optional[str],
    points: list[tuple[int, float]],
) -> int:
    with closing(sqlite3.connect(db_path)) as conn:
        cur = conn.execute(
            """
            INSERT INTO algo_runs (
                run_id, algo_name, algo_path, algo_hash,
                log_path, final_pnl, duration_s, exit_status, error
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (run_id, algo_name, algo_path, algo_hash, log_path, final_pnl, duration_s, exit_status, error),
        )
        algo_run_id = int(cur.lastrowid)
        if points:
            conn.executemany(
                "INSERT INTO pnl_points (algo_run_id, timestamp, total_pnl) VALUES (?, ?, ?)",
                [(algo_run_id, ts, pnl) for ts, pnl in points],
            )
        conn.commit()
        return algo_run_id
