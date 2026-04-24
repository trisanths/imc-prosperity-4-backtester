import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from prosperity3bt.models import ActivityLogRow, BacktestResult
from prosperity3bt.ui.run import _load_algorithm_module, ensure_schema, final_total_pnl, pnl_points


class UiRunTests(unittest.TestCase):
    def test_ensure_schema_creates_expected_tables(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = Path(tmp_dir) / "runs.db"
            ensure_schema(db_path)

            with closing(sqlite3.connect(db_path)) as connection:
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                    )
                }

        self.assertEqual(tables, {"runs", "algo_runs", "pnl_points"})

    def test_pnl_helpers_sum_each_timestamp_and_final_timestamp(self) -> None:
        result = BacktestResult(
            round_num=1,
            day_num=0,
            sandbox_logs=[],
            activity_logs=[
                ActivityLogRow([0, 0, "A", "", "", "", "", "", "", "", "", "", "", "", "", 10.0, 1.0]),
                ActivityLogRow([0, 0, "B", "", "", "", "", "", "", "", "", "", "", "", "", 10.0, 2.0]),
                ActivityLogRow([0, 100, "A", "", "", "", "", "", "", "", "", "", "", "", "", 10.0, 3.0]),
                ActivityLogRow([0, 100, "B", "", "", "", "", "", "", "", "", "", "", "", "", 10.0, 4.0]),
            ],
            trades=[],
        )

        self.assertEqual(pnl_points(result), [(0, 3.0), (100, 7.0)])
        self.assertEqual(final_total_pnl(result), 7.0)

    def test_uploaded_algorithm_can_import_template_datamodel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            algo_path = Path(tmp_dir) / "uses_datamodel.py"
            algo_path.write_text(
                "from datamodel import Order, TradingState\n\n"
                "class Trader:\n"
                "    def run(self, state: TradingState):\n"
                "        return {'KELP': [Order('KELP', 1, 1)]}, 0, state.traderData\n",
                encoding="utf-8",
            )

            module = _load_algorithm_module(algo_path)

        self.assertTrue(hasattr(module, "Trader"))


if __name__ == "__main__":
    unittest.main()
