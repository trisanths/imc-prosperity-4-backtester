import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from typing import Optional

import pandas as pd

from prosperity3bt.ui.data import load_algo_runs, load_log_text, load_pnl_series, load_runs


class UiDataTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp_dir.name)
        self.db_path = self.tmp_path / "runs.db"
        self.log_path = self.tmp_path / "winner.log"
        self.log_path.write_text("expected log contents", encoding="utf-8")
        self._build_db()

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _build_db(self) -> None:
        with closing(sqlite3.connect(self.db_path)) as connection:
            connection.executescript(
                """
                CREATE TABLE runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    label TEXT,
                    rounds_spec TEXT NOT NULL,
                    n_algos INTEGER NOT NULL,
                    n_workers INTEGER NOT NULL,
                    status TEXT NOT NULL
                );

                CREATE TABLE algo_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id INTEGER NOT NULL,
                    algo_name TEXT NOT NULL,
                    algo_path TEXT NOT NULL,
                    algo_hash TEXT NOT NULL,
                    log_path TEXT,
                    final_pnl REAL,
                    duration_s REAL,
                    exit_status TEXT NOT NULL,
                    error TEXT
                );

                CREATE TABLE pnl_points (
                    algo_run_id INTEGER NOT NULL,
                    timestamp INTEGER NOT NULL,
                    total_pnl REAL NOT NULL,
                    PRIMARY KEY (algo_run_id, timestamp)
                );
                """
            )

            connection.execute(
                """
                INSERT INTO runs (started_at, finished_at, label, rounds_spec, n_algos, n_workers, status)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                ("2026-04-24T10:00:00+00:00", "2026-04-24T10:00:10+00:00", "older", "1-0", 2, 1, "complete"),
            )
            older_run_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]

            connection.execute(
                """
                INSERT INTO runs (started_at, finished_at, label, rounds_spec, n_algos, n_workers, status)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                ("2026-04-24T11:00:00+00:00", "2026-04-24T11:00:20+00:00", "newer", "1-0", 2, 2, "complete"),
            )
            newer_run_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]

            self._insert_algo_run(connection, older_run_id, "steady", "ok", 10.0, str(self.log_path), None)
            self._insert_algo_run(connection, older_run_id, "broken", "error", None, None, "NameError")
            winner_id = self._insert_algo_run(
                connection,
                newer_run_id,
                "winner",
                "ok",
                42.0,
                str(self.log_path),
                None,
            )
            broken_id = self._insert_algo_run(connection, newer_run_id, "broken", "error", None, None, "Traceback")

            connection.executemany(
                "INSERT INTO pnl_points (algo_run_id, timestamp, total_pnl) VALUES (?, ?, ?)",
                [
                    (winner_id, 0, 0.0),
                    (winner_id, 100, 42.0),
                    (broken_id, 0, -99.0),
                ],
            )
            connection.commit()

    def _insert_algo_run(
        self,
        connection: sqlite3.Connection,
        run_id: int,
        algo_name: str,
        exit_status: str,
        final_pnl: Optional[float],
        log_path: Optional[str],
        error: Optional[str],
    ) -> int:
        connection.execute(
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
            (run_id, algo_name, f"{algo_name}.py", "abc123", log_path, final_pnl, 1.5, exit_status, error),
        )
        return connection.execute("SELECT last_insert_rowid()").fetchone()[0]

    def test_load_runs_returns_newest_first_with_counts_and_duration(self) -> None:
        runs = load_runs(self.db_path)

        self.assertEqual(runs["id"].tolist(), [2, 1])
        self.assertEqual(runs["n_ok"].tolist(), [1, 1])
        self.assertEqual(runs["n_error"].tolist(), [1, 1])
        self.assertEqual(runs.loc[0, "duration_s"], 20.0)

    def test_load_algo_runs_sorts_ok_before_errors(self) -> None:
        algo_runs = load_algo_runs(self.db_path, 1)

        self.assertEqual(algo_runs["exit_status"].tolist(), ["ok", "error"])
        self.assertEqual(algo_runs.loc[0, "final_pnl"], 10.0)
        self.assertTrue(pd.isna(algo_runs.loc[1, "final_pnl"]))

    def test_load_pnl_series_includes_only_successful_algos(self) -> None:
        pnl_series = load_pnl_series(self.db_path, 2)

        self.assertEqual(pnl_series.index.tolist(), [0, 100])
        self.assertEqual(pnl_series.columns.tolist(), ["winner"])
        self.assertEqual(pnl_series["winner"].tolist(), [0.0, 42.0])

    def test_load_log_text_returns_file_contents_or_missing_message(self) -> None:
        self.assertEqual(load_log_text(self.log_path), "expected log contents")
        self.assertEqual(load_log_text(self.tmp_path / "missing.log"), "(log file not found)")


if __name__ == "__main__":
    unittest.main()
