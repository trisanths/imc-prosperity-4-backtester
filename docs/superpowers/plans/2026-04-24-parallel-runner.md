# Parallel Multi-Algo Runner Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a `prosperity4bt-batch` CLI that runs many algorithms in parallel across CPU cores and persists results to SQLite for a later frontend to consume.

**Architecture:** New `prosperity4bt/batch/` sub-package with its own typer entry point. Uses `multiprocessing.Pool` with spawn start-method. Each worker runs one `(algo, round, day)` triple via the existing `run_backtest()`. Main process is the sole SQLite writer.

**Tech Stack:** Python 3.9+, `multiprocessing`, `sqlite3` (stdlib), `typer`, `pytest` (new dev dep).

**Companion spec:** [2026-04-24-parallel-runner-design.md](../specs/2026-04-24-parallel-runner-design.md)

**Precondition:** Spec A (P4 migration) is merged. This plan assumes the package is named `prosperity4bt` and lives at `prosperity4bt/` with `data.py`, `runner.py`, `models.py`, `__main__.py`, etc. **Start by rebasing/merging onto the post-Spec-A branch.**

---

## File Map

**Created (new source):**
- `prosperity4bt/batch/__init__.py` — empty marker
- `prosperity4bt/batch/discovery.py` — `AlgoSpec`, `discover_algos()`
- `prosperity4bt/batch/worker.py` — `Task`, `WorkerResult`, `run_one()`
- `prosperity4bt/batch/db.py` — schema, connection helpers, insert functions
- `prosperity4bt/batch/pnl.py` — `extract_pnl_points()` helper
- `prosperity4bt/batch/runner.py` — orchestrator
- `prosperity4bt/batch/cli.py` — typer app + `main()` entry point
- `prosperity4bt/output.py` — factored-out `merge_results()` + `write_output()`

**Created (tests + fixtures):**
- `tests/__init__.py` — empty
- `tests/conftest.py` — shared fixtures
- `tests/fixtures/noop_trader.py`
- `tests/fixtures/crash_trader.py`
- `tests/test_discovery.py`
- `tests/test_db.py`
- `tests/test_pnl.py`
- `tests/test_batch_smoke.py`

**Modified:**
- `prosperity4bt/__main__.py` — import `merge_results`/`write_output` from `output.py`
- `pyproject.toml` — add `prosperity4bt-batch` script, add `pytest` to dev deps

---

## Task 1: Add pytest dev dep + empty tests scaffold

**Files:**
- Modify: `pyproject.toml`
- Create: `tests/__init__.py`
- Create: `tests/conftest.py`

- [ ] **Step 1: Add pytest to dev deps**

In `pyproject.toml`, update the `[tool.uv]` dev-dependencies block:

```toml
# Before
[tool.uv]
dev-dependencies = [
    "mypy>=1.15.0",
    "ruff>=0.9.7",
]

# After
[tool.uv]
dev-dependencies = [
    "mypy>=1.15.0",
    "ruff>=0.9.7",
    "pytest>=8.0.0",
]
```

- [ ] **Step 2: Create an empty `tests/__init__.py`**

```bash
mkdir -p tests
touch tests/__init__.py
```

- [ ] **Step 3: Create `tests/conftest.py` with a shared tmp-db fixture**

```python
from pathlib import Path

import pytest


@pytest.fixture()
def tmp_db_path(tmp_path: Path) -> Path:
    return tmp_path / "runs.db"
```

- [ ] **Step 4: Sync and run pytest to verify it discovers nothing**

```bash
uv sync
uv run pytest -q
```

Expected: exit 5 ("no tests ran") or exit 0 with "no tests collected". Either is fine.

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml uv.lock tests/
git commit -m "Add pytest dev dep and tests/ scaffold"
```

---

## Task 2: Extract `merge_results` and `write_output` into `output.py`

**Files:**
- Create: `prosperity4bt/output.py`
- Modify: `prosperity4bt/__main__.py:94-143` (remove defs), `prosperity4bt/__main__.py:1-16` (update imports)

- [ ] **Step 1: Create `prosperity4bt/output.py`**

```python
from collections import defaultdict
from pathlib import Path

from prosperity4bt.models import BacktestResult


def merge_results(
    a: BacktestResult, b: BacktestResult, merge_profit_loss: bool, merge_timestamps: bool
) -> BacktestResult:
    sandbox_logs = a.sandbox_logs[:]
    activity_logs = a.activity_logs[:]
    trades = a.trades[:]

    if merge_timestamps:
        a_last_timestamp = a.activity_logs[-1].timestamp
        timestamp_offset = a_last_timestamp + 100
    else:
        timestamp_offset = 0

    sandbox_logs.extend([row.with_offset(timestamp_offset) for row in b.sandbox_logs])
    trades.extend([row.with_offset(timestamp_offset) for row in b.trades])

    if merge_profit_loss:
        profit_loss_offsets: dict[str, float] = defaultdict(float)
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


def write_output(output_file: Path, merged_results: BacktestResult) -> None:
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with output_file.open("w+", encoding="utf-8") as file:
        file.write("Sandbox logs:\n")
        for row in merged_results.sandbox_logs:
            file.write(str(row))

        file.write("\n\n\nActivities log:\n")
        file.write(
            "day;timestamp;product;bid_price_1;bid_volume_1;bid_price_2;bid_volume_2;bid_price_3;bid_volume_3;ask_price_1;ask_volume_1;ask_price_2;ask_volume_2;ask_price_3;ask_volume_3;mid_price;profit_and_loss\n"
        )
        file.write("\n".join(map(str, merged_results.activity_logs)))

        file.write("\n\n\n\n\nTrade History:\n")
        file.write("[\n")
        file.write(",\n".join(map(str, merged_results.trades)))
        file.write("]")
```

- [ ] **Step 2: Delete the `merge_results` and `write_output` function bodies from `__main__.py`**

In `prosperity4bt/__main__.py`, delete lines 94–143 (the two function definitions, from `def merge_results(` through the close of `write_output`). Also delete the now-unused `from collections import defaultdict` import at the top.

- [ ] **Step 3: Add an import from `output.py` at the top of `__main__.py`**

Near the existing `from prosperity4bt.runner import run_backtest` line, add:

```python
from prosperity4bt.output import merge_results, write_output
```

- [ ] **Step 4: Verify the single-algo CLI still works**

```bash
uv run prosperity4bt --help
```

Expected: help output, no import errors.

```bash
cat > /tmp/noop.py <<'EOF'
from prosperity4bt.datamodel import TradingState


class Trader:
    def run(self, state: TradingState):
        return {}, 0, ""
EOF
uv run prosperity4bt /tmp/noop.py 1-0 --no-out --no-progress
```

Expected: backtest completes, PnL summary printed, exit 0.

- [ ] **Step 5: Commit**

```bash
git add prosperity4bt/output.py prosperity4bt/__main__.py
git commit -m "Extract merge_results and write_output into output.py"
```

---

## Task 3: Implement `discovery.py` with tests

**Files:**
- Create: `prosperity4bt/batch/__init__.py`
- Create: `prosperity4bt/batch/discovery.py`
- Create: `tests/test_discovery.py`

- [ ] **Step 1: Create the empty sub-package marker**

```bash
mkdir -p prosperity4bt/batch
touch prosperity4bt/batch/__init__.py
```

- [ ] **Step 2: Write the failing tests**

Create `tests/test_discovery.py`:

```python
import hashlib
from pathlib import Path

import pytest

from prosperity4bt.batch.discovery import AlgoSpec, discover_algos


def _write_trader(path: Path, marker: str) -> Path:
    path.write_text(f"# {marker}\nclass Trader: pass\n")
    return path


def test_discover_single_file(tmp_path: Path) -> None:
    f = _write_trader(tmp_path / "v1.py", "v1")

    specs = discover_algos([f])

    assert len(specs) == 1
    assert specs[0].name == "v1"
    assert specs[0].path == f.resolve()
    assert specs[0].content_hash == hashlib.sha1(f.read_bytes()).hexdigest()


def test_discover_directory_expands_to_all_py_files(tmp_path: Path) -> None:
    _write_trader(tmp_path / "v1.py", "v1")
    _write_trader(tmp_path / "v2.py", "v2")
    (tmp_path / "notes.txt").write_text("ignore me")

    specs = discover_algos([tmp_path])

    assert sorted(s.name for s in specs) == ["v1", "v2"]


def test_discover_directory_non_recursive(tmp_path: Path) -> None:
    _write_trader(tmp_path / "top.py", "top")
    nested = tmp_path / "nested"
    nested.mkdir()
    _write_trader(nested / "deep.py", "deep")

    specs = discover_algos([tmp_path])

    assert [s.name for s in specs] == ["top"]


def test_discover_mix_of_directory_and_files(tmp_path: Path) -> None:
    d = tmp_path / "algos"
    d.mkdir()
    _write_trader(d / "a.py", "a")
    _write_trader(d / "b.py", "b")
    extra = _write_trader(tmp_path / "extra.py", "extra")

    specs = discover_algos([d, extra])

    assert [s.name for s in specs] == ["a", "b", "extra"]


def test_discover_empty_directory_raises(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no .py files"):
        discover_algos([tmp_path])


def test_discover_rejects_duplicate_names(tmp_path: Path) -> None:
    d1 = tmp_path / "d1"
    d2 = tmp_path / "d2"
    d1.mkdir()
    d2.mkdir()
    _write_trader(d1 / "v1.py", "one")
    _write_trader(d2 / "v1.py", "two")

    with pytest.raises(ValueError, match="duplicate algo name 'v1'"):
        discover_algos([d1, d2])


def test_discover_rejects_missing_file(tmp_path: Path) -> None:
    missing = tmp_path / "nope.py"

    with pytest.raises(FileNotFoundError):
        discover_algos([missing])


def test_discover_rejects_non_py_file(tmp_path: Path) -> None:
    f = tmp_path / "notes.txt"
    f.write_text("not python")

    with pytest.raises(ValueError, match="not a .py file"):
        discover_algos([f])
```

- [ ] **Step 3: Run tests to confirm they fail**

```bash
uv run pytest tests/test_discovery.py -v
```

Expected: `ModuleNotFoundError: No module named 'prosperity4bt.batch.discovery'`.

- [ ] **Step 4: Implement `discovery.py`**

Create `prosperity4bt/batch/discovery.py`:

```python
import hashlib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AlgoSpec:
    name: str
    path: Path
    content_hash: str


def _spec_for_file(file: Path) -> AlgoSpec:
    resolved = file.resolve()
    return AlgoSpec(
        name=resolved.stem,
        path=resolved,
        content_hash=hashlib.sha1(resolved.read_bytes()).hexdigest(),
    )


def discover_algos(paths: list[Path]) -> list[AlgoSpec]:
    specs: list[AlgoSpec] = []

    for path in paths:
        if not path.exists():
            raise FileNotFoundError(f"{path} does not exist")

        if path.is_dir():
            py_files = sorted(p for p in path.iterdir() if p.is_file() and p.suffix == ".py")
            if not py_files:
                raise ValueError(f"{path} contains no .py files")
            specs.extend(_spec_for_file(p) for p in py_files)
        elif path.is_file():
            if path.suffix != ".py":
                raise ValueError(f"{path} is not a .py file")
            specs.append(_spec_for_file(path))
        else:
            raise ValueError(f"{path} is neither a file nor a directory")

    seen: dict[str, Path] = {}
    for spec in specs:
        if spec.name in seen:
            raise ValueError(
                f"duplicate algo name '{spec.name}' — {seen[spec.name]} and {spec.path}"
            )
        seen[spec.name] = spec.path

    return specs
```

- [ ] **Step 5: Run tests to confirm they pass**

```bash
uv run pytest tests/test_discovery.py -v
```

Expected: 8 passed.

- [ ] **Step 6: Commit**

```bash
git add prosperity4bt/batch/__init__.py prosperity4bt/batch/discovery.py tests/test_discovery.py
git commit -m "Add batch.discovery with AlgoSpec and discover_algos"
```

---

## Task 4: Implement `db.py` schema + helpers with tests

**Files:**
- Create: `prosperity4bt/batch/db.py`
- Create: `tests/test_db.py`

- [ ] **Step 1: Write failing tests**

Create `tests/test_db.py`:

```python
import sqlite3
from pathlib import Path

from prosperity4bt.batch.db import (
    finalize_run,
    init_db,
    insert_algo_run,
    insert_pnl_points,
    insert_run,
)


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def test_init_db_creates_schema(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)

    conn = sqlite3.connect(tmp_db_path)
    try:
        assert set(_columns(conn, "runs")) == {
            "id", "started_at", "finished_at", "label", "rounds_spec",
            "n_algos", "n_workers", "status",
        }
        assert set(_columns(conn, "algo_runs")) == {
            "id", "run_id", "algo_name", "algo_path", "algo_hash",
            "log_path", "final_pnl", "duration_s", "exit_status", "error",
        }
        assert set(_columns(conn, "pnl_points")) == {
            "algo_run_id", "timestamp", "total_pnl",
        }
    finally:
        conn.close()


def test_init_db_is_idempotent(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    init_db(tmp_db_path)  # must not raise


def test_insert_run_returns_id_and_writes_row(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)

    run_id = insert_run(
        tmp_db_path,
        started_at="2026-04-24T12:00:00Z",
        label="tuning",
        rounds_spec="1 2",
        n_algos=3,
        n_workers=4,
    )

    assert run_id == 1
    conn = sqlite3.connect(tmp_db_path)
    try:
        row = conn.execute("SELECT label, status, n_algos FROM runs WHERE id = ?", (run_id,)).fetchone()
        assert row == ("tuning", "running", 3)
    finally:
        conn.close()


def test_insert_algo_run_ok(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    run_id = insert_run(tmp_db_path, started_at="t", label=None, rounds_spec="1", n_algos=1, n_workers=1)

    algo_id = insert_algo_run(
        tmp_db_path,
        run_id=run_id,
        algo_name="v1",
        algo_path="/tmp/v1.py",
        algo_hash="abc",
        log_path="backtests/batch_1/v1.log",
        final_pnl=72149.0,
        duration_s=6.2,
        exit_status="ok",
        error=None,
    )

    conn = sqlite3.connect(tmp_db_path)
    try:
        row = conn.execute(
            "SELECT algo_name, final_pnl, exit_status, error FROM algo_runs WHERE id = ?",
            (algo_id,),
        ).fetchone()
        assert row == ("v1", 72149.0, "ok", None)
    finally:
        conn.close()


def test_insert_pnl_points_batch(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    run_id = insert_run(tmp_db_path, started_at="t", label=None, rounds_spec="1", n_algos=1, n_workers=1)
    algo_id = insert_algo_run(
        tmp_db_path, run_id=run_id, algo_name="v1", algo_path="/x",
        algo_hash="h", log_path=None, final_pnl=0.0, duration_s=0.0,
        exit_status="ok", error=None,
    )

    points = [(0, 0.0), (100, 1.5), (200, 3.0)]
    insert_pnl_points(tmp_db_path, algo_run_id=algo_id, points=points)

    conn = sqlite3.connect(tmp_db_path)
    try:
        rows = conn.execute(
            "SELECT timestamp, total_pnl FROM pnl_points WHERE algo_run_id = ? ORDER BY timestamp",
            (algo_id,),
        ).fetchall()
        assert rows == [(0, 0.0), (100, 1.5), (200, 3.0)]
    finally:
        conn.close()


def test_finalize_run_sets_status_and_finished_at(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    run_id = insert_run(tmp_db_path, started_at="t", label=None, rounds_spec="1", n_algos=1, n_workers=1)

    finalize_run(tmp_db_path, run_id=run_id, finished_at="2026-04-24T12:05:00Z", status="complete")

    conn = sqlite3.connect(tmp_db_path)
    try:
        row = conn.execute(
            "SELECT status, finished_at FROM runs WHERE id = ?", (run_id,)
        ).fetchone()
        assert row == ("complete", "2026-04-24T12:05:00Z")
    finally:
        conn.close()
```

- [ ] **Step 2: Run tests to confirm they fail**

```bash
uv run pytest tests/test_db.py -v
```

Expected: `ModuleNotFoundError: No module named 'prosperity4bt.batch.db'`.

- [ ] **Step 3: Implement `db.py`**

Create `prosperity4bt/batch/db.py`:

```python
import sqlite3
from pathlib import Path
from typing import Iterable, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    label        TEXT,
    rounds_spec  TEXT NOT NULL,
    n_algos      INTEGER NOT NULL,
    n_workers    INTEGER NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('running', 'complete', 'aborted'))
);

CREATE TABLE IF NOT EXISTS algo_runs (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id         INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    algo_name      TEXT NOT NULL,
    algo_path      TEXT NOT NULL,
    algo_hash      TEXT NOT NULL,
    log_path       TEXT,
    final_pnl      REAL,
    duration_s     REAL,
    exit_status    TEXT NOT NULL CHECK (exit_status IN ('ok', 'error')),
    error          TEXT
);

CREATE TABLE IF NOT EXISTS pnl_points (
    algo_run_id    INTEGER NOT NULL REFERENCES algo_runs(id) ON DELETE CASCADE,
    timestamp      INTEGER NOT NULL,
    total_pnl      REAL NOT NULL,
    PRIMARY KEY (algo_run_id, timestamp)
);

CREATE INDEX IF NOT EXISTS idx_algo_runs_run_id ON algo_runs(run_id);
"""


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path) -> None:
    with _connect(db_path) as conn:
        conn.executescript(SCHEMA)


def insert_run(
    db_path: Path,
    *,
    started_at: str,
    label: Optional[str],
    rounds_spec: str,
    n_algos: int,
    n_workers: int,
) -> int:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO runs (started_at, label, rounds_spec, n_algos, n_workers, status) "
            "VALUES (?, ?, ?, ?, ?, 'running')",
            (started_at, label, rounds_spec, n_algos, n_workers),
        )
        return cur.lastrowid


def insert_algo_run(
    db_path: Path,
    *,
    run_id: int,
    algo_name: str,
    algo_path: str,
    algo_hash: str,
    log_path: Optional[str],
    final_pnl: Optional[float],
    duration_s: Optional[float],
    exit_status: str,
    error: Optional[str],
) -> int:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO algo_runs "
            "(run_id, algo_name, algo_path, algo_hash, log_path, final_pnl, duration_s, exit_status, error) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, algo_name, algo_path, algo_hash, log_path, final_pnl, duration_s, exit_status, error),
        )
        return cur.lastrowid


def insert_pnl_points(
    db_path: Path,
    *,
    algo_run_id: int,
    points: Iterable[tuple[int, float]],
) -> None:
    rows = [(algo_run_id, ts, pnl) for ts, pnl in points]
    if not rows:
        return
    with _connect(db_path) as conn:
        conn.executemany(
            "INSERT INTO pnl_points (algo_run_id, timestamp, total_pnl) VALUES (?, ?, ?)",
            rows,
        )


def finalize_run(db_path: Path, *, run_id: int, finished_at: str, status: str) -> None:
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE runs SET finished_at = ?, status = ? WHERE id = ?",
            (finished_at, status, run_id),
        )
```

- [ ] **Step 4: Run tests to confirm they pass**

```bash
uv run pytest tests/test_db.py -v
```

Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add prosperity4bt/batch/db.py tests/test_db.py
git commit -m "Add batch.db with schema and insert helpers"
```

---

## Task 5: Implement `pnl.py` extractor with tests

**Files:**
- Create: `prosperity4bt/batch/pnl.py`
- Create: `tests/test_pnl.py`

- [ ] **Step 1: Write failing tests**

Create `tests/test_pnl.py`:

```python
from prosperity4bt.batch.pnl import extract_pnl_points
from prosperity4bt.models import ActivityLogRow, BacktestResult


def _row(day: int, ts: int, product: str, pnl: float) -> ActivityLogRow:
    # columns: day, timestamp, product, b1p, b1v, b2p, b2v, b3p, b3v,
    #          a1p, a1v, a2p, a2v, a3p, a3v, mid, pnl
    cols = [day, ts, product, "", "", "", "", "", "", "", "", "", "", "", "", 0.0, pnl]
    return ActivityLogRow(cols)


def test_extract_sums_products_per_timestamp() -> None:
    result = BacktestResult(
        round_num=1,
        day_num=0,
        sandbox_logs=[],
        activity_logs=[
            _row(0, 0, "A", 1.0),
            _row(0, 0, "B", 2.0),
            _row(0, 100, "A", 1.5),
            _row(0, 100, "B", 2.5),
        ],
        trades=[],
    )

    points = extract_pnl_points(result)

    assert points == [(0, 3.0), (100, 4.0)]


def test_extract_empty_activity_logs() -> None:
    result = BacktestResult(
        round_num=1, day_num=0, sandbox_logs=[], activity_logs=[], trades=[]
    )

    assert extract_pnl_points(result) == []


def test_extract_preserves_timestamp_order() -> None:
    # activity logs may not be sorted; extractor must return sorted points.
    result = BacktestResult(
        round_num=1,
        day_num=0,
        sandbox_logs=[],
        activity_logs=[
            _row(0, 200, "A", 5.0),
            _row(0, 0, "A", 0.0),
            _row(0, 100, "A", 1.0),
        ],
        trades=[],
    )

    points = extract_pnl_points(result)

    assert [p[0] for p in points] == [0, 100, 200]
```

- [ ] **Step 2: Run tests to confirm they fail**

```bash
uv run pytest tests/test_pnl.py -v
```

Expected: `ModuleNotFoundError: No module named 'prosperity4bt.batch.pnl'`.

- [ ] **Step 3: Implement `pnl.py`**

Create `prosperity4bt/batch/pnl.py`:

```python
from collections import defaultdict

from prosperity4bt.models import BacktestResult


def extract_pnl_points(result: BacktestResult) -> list[tuple[int, float]]:
    """Return a sorted list of (timestamp, total_pnl_across_products)."""
    totals: dict[int, float] = defaultdict(float)
    for row in result.activity_logs:
        ts = int(row.columns[1])
        pnl = float(row.columns[-1])
        totals[ts] += pnl

    return sorted(totals.items())
```

- [ ] **Step 4: Run tests to confirm they pass**

```bash
uv run pytest tests/test_pnl.py -v
```

Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add prosperity4bt/batch/pnl.py tests/test_pnl.py
git commit -m "Add batch.pnl extractor"
```

---

## Task 6: Implement `worker.py` (no test — exercised end-to-end in Task 9)

**Files:**
- Create: `prosperity4bt/batch/worker.py`

- [ ] **Step 1: Create `prosperity4bt/batch/worker.py`**

```python
import importlib
import sys
import time
import traceback
from dataclasses import dataclass
from typing import Optional

from prosperity4bt.batch.discovery import AlgoSpec
from prosperity4bt.file_reader import PackageResourcesReader
from prosperity4bt.models import BacktestResult, TradeMatchingMode
from prosperity4bt.runner import run_backtest


@dataclass(frozen=True)
class Task:
    algo_spec: AlgoSpec
    round_num: int
    day_num: int
    match_trades: TradeMatchingMode


@dataclass
class WorkerResult:
    algo_name: str
    round_num: int
    day_num: int
    duration_s: float
    result: Optional[BacktestResult]
    error: Optional[str]


def run_one(task: Task) -> WorkerResult:
    start = time.monotonic()

    try:
        parent = str(task.algo_spec.path.parent)
        if parent not in sys.path:
            sys.path.insert(0, parent)

        module = importlib.import_module(task.algo_spec.path.stem)

        if not hasattr(module, "Trader"):
            raise RuntimeError(f"{task.algo_spec.path} does not expose a Trader class")

        trader = module.Trader()

        result = run_backtest(
            trader,
            PackageResourcesReader(),
            task.round_num,
            task.day_num,
            print_output=False,
            trade_matching_mode=task.match_trades,
            no_names=True,
            show_progress_bar=False,
        )

        return WorkerResult(
            algo_name=task.algo_spec.name,
            round_num=task.round_num,
            day_num=task.day_num,
            duration_s=time.monotonic() - start,
            result=result,
            error=None,
        )
    except Exception:
        return WorkerResult(
            algo_name=task.algo_spec.name,
            round_num=task.round_num,
            day_num=task.day_num,
            duration_s=time.monotonic() - start,
            result=None,
            error=traceback.format_exc(),
        )
```

- [ ] **Step 2: Quick import smoke**

```bash
uv run python -c "from prosperity4bt.batch.worker import run_one, Task, WorkerResult; print('ok')"
```

Expected: `ok`.

- [ ] **Step 3: Commit**

```bash
git add prosperity4bt/batch/worker.py
git commit -m "Add batch.worker for per-task backtest execution"
```

---

## Task 7: Implement `runner.py` orchestrator

**Files:**
- Create: `prosperity4bt/batch/runner.py`

- [ ] **Step 1: Create `prosperity4bt/batch/runner.py`**

```python
import multiprocessing
from collections import defaultdict
from datetime import datetime, timezone
from functools import reduce
from pathlib import Path
from typing import Optional

from prosperity4bt.batch.db import (
    finalize_run,
    init_db,
    insert_algo_run,
    insert_pnl_points,
    insert_run,
)
from prosperity4bt.batch.discovery import AlgoSpec
from prosperity4bt.batch.pnl import extract_pnl_points
from prosperity4bt.batch.worker import Task, WorkerResult, run_one
from prosperity4bt.models import BacktestResult, TradeMatchingMode
from prosperity4bt.output import merge_results, write_output


def _now() -> str:
    return datetime.now(tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _format_pnl(pnl: Optional[float]) -> str:
    if pnl is None:
        return "—"
    return f"{pnl:,.0f}"


def _final_pnl(result: BacktestResult) -> float:
    last_ts = result.activity_logs[-1].timestamp
    total = 0.0
    for row in reversed(result.activity_logs):
        if row.timestamp != last_ts:
            break
        total += float(row.columns[-1])
    return total


def _merge_all(results: list[BacktestResult]) -> BacktestResult:
    return reduce(lambda a, b: merge_results(a, b, merge_profit_loss=True, merge_timestamps=True), results)


def run_batch(
    algos: list[AlgoSpec],
    days: list[tuple[int, int]],
    *,
    workers: int,
    match_trades: TradeMatchingMode,
    db_path: Path,
    label: Optional[str],
    rounds_spec: str,
    show_progress: bool,
) -> int:
    init_db(db_path)

    run_id = insert_run(
        db_path,
        started_at=_now(),
        label=label,
        rounds_spec=rounds_spec,
        n_algos=len(algos),
        n_workers=workers,
    )

    logs_dir = Path("backtests") / f"batch_{run_id}"
    logs_dir.mkdir(parents=True, exist_ok=True)

    tasks = [
        Task(algo_spec=spec, round_num=r, day_num=d, match_trades=match_trades)
        for spec in algos
        for (r, d) in days
    ]

    # algo_name -> list[WorkerResult] (one per day)
    buffered: dict[str, list[WorkerResult]] = defaultdict(list)
    expected_per_algo = len(days)

    aborted = False

    try:
        ctx = multiprocessing.get_context("spawn")
        with ctx.Pool(processes=workers) as pool:
            for wr in pool.imap_unordered(run_one, tasks):
                buffered[wr.algo_name].append(wr)

                if len(buffered[wr.algo_name]) == expected_per_algo:
                    _finalize_algo(
                        db_path=db_path,
                        run_id=run_id,
                        algos=algos,
                        algo_name=wr.algo_name,
                        worker_results=buffered[wr.algo_name],
                        logs_dir=logs_dir,
                        show_progress=show_progress,
                    )
                    del buffered[wr.algo_name]
    except KeyboardInterrupt:
        aborted = True
        print("\nInterrupted — aborting batch")

    finalize_run(
        db_path,
        run_id=run_id,
        finished_at=_now(),
        status="aborted" if aborted else "complete",
    )

    return run_id


def _finalize_algo(
    *,
    db_path: Path,
    run_id: int,
    algos: list[AlgoSpec],
    algo_name: str,
    worker_results: list[WorkerResult],
    logs_dir: Path,
    show_progress: bool,
) -> None:
    spec = next(s for s in algos if s.name == algo_name)
    total_duration = sum(wr.duration_s for wr in worker_results)

    errored = [wr for wr in worker_results if wr.error is not None]

    if errored:
        combined_error = "\n\n".join(
            f"[round {wr.round_num} day {wr.day_num}]\n{wr.error}" for wr in errored
        )
        algo_run_id = insert_algo_run(
            db_path,
            run_id=run_id,
            algo_name=algo_name,
            algo_path=str(spec.path),
            algo_hash=spec.content_hash,
            log_path=None,
            final_pnl=None,
            duration_s=total_duration,
            exit_status="error",
            error=combined_error,
        )
        if show_progress:
            first_line = errored[0].error.strip().splitlines()[-1] if errored[0].error else "error"
            print(f"  {algo_name:<12} {'—':>12}    error ({first_line})")
        return

    ordered = sorted(worker_results, key=lambda wr: (wr.round_num, wr.day_num))
    results = [wr.result for wr in ordered if wr.result is not None]
    merged = _merge_all(results)

    log_path = logs_dir / f"{algo_name}.log"
    write_output(log_path, merged)

    final_pnl = _final_pnl(merged)
    algo_run_id = insert_algo_run(
        db_path,
        run_id=run_id,
        algo_name=algo_name,
        algo_path=str(spec.path),
        algo_hash=spec.content_hash,
        log_path=str(log_path),
        final_pnl=final_pnl,
        duration_s=total_duration,
        exit_status="ok",
        error=None,
    )

    pnl_points = extract_pnl_points(merged)
    insert_pnl_points(db_path, algo_run_id=algo_run_id, points=pnl_points)

    if show_progress:
        print(f"  {algo_name:<12} {_format_pnl(final_pnl):>12}    ok    ({total_duration:.1f}s)")
```

- [ ] **Step 2: Import smoke**

```bash
uv run python -c "from prosperity4bt.batch.runner import run_batch; print('ok')"
```

Expected: `ok`.

- [ ] **Step 3: Commit**

```bash
git add prosperity4bt/batch/runner.py
git commit -m "Add batch.runner orchestrator"
```

---

## Task 8: Implement `cli.py` and register `prosperity4bt-batch` script

**Files:**
- Create: `prosperity4bt/batch/cli.py`
- Modify: `pyproject.toml`

- [ ] **Step 1: Create `prosperity4bt/batch/cli.py`**

```python
import os
import sys
from pathlib import Path
from typing import Annotated, Optional

from typer import Argument, Option, Typer

from prosperity4bt.batch.discovery import discover_algos
from prosperity4bt.batch.runner import run_batch
from prosperity4bt.data import has_day_data
from prosperity4bt.file_reader import PackageResourcesReader
from prosperity4bt.models import TradeMatchingMode


def _default_workers() -> int:
    return max(1, (os.cpu_count() or 2) - 1)


def _parse_args(args: list[str]) -> tuple[list[Path], list[str]]:
    """Split positional args into (algo_paths, day_specs).

    Day specs match either "<int>" or "<int>-<int>" (with negative day numbers
    written as "1--1"). Everything else is treated as a path.
    """
    algo_paths: list[Path] = []
    day_specs: list[str] = []

    for arg in args:
        if _looks_like_day_spec(arg):
            day_specs.append(arg)
        else:
            algo_paths.append(Path(arg))

    return algo_paths, day_specs


def _looks_like_day_spec(s: str) -> bool:
    if s.isdigit():
        return True
    # <round>-<day>, day may be negative: e.g. "1-0", "1--1"
    if "-" in s:
        head, _, tail = s.partition("-")
        if head.isdigit() and (tail.lstrip("-").isdigit()):
            return True
    return False


def _expand_days(day_specs: list[str]) -> list[tuple[int, int]]:
    file_reader = PackageResourcesReader()
    parsed: list[tuple[int, int]] = []

    for arg in day_specs:
        if "-" in arg and not arg.isdigit():
            round_num, day_num = map(int, arg.split("-", 1))
            if not has_day_data(file_reader, round_num, day_num):
                print(f"Warning: no data found for round {round_num} day {day_num}")
                continue
            parsed.append((round_num, day_num))
        else:
            round_num = int(arg)
            found = False
            for day_num in range(-5, 100):
                if has_day_data(file_reader, round_num, day_num):
                    parsed.append((round_num, day_num))
                    found = True
            if not found:
                print(f"Warning: no data found for round {round_num}")

    return parsed


app = Typer(context_settings={"help_option_names": ["--help", "-h"]})


@app.command()
def cli(
    args: Annotated[list[str], Argument(help="Algo paths (files or directories) and day specs, e.g. 'algos/ 1 2-0'.", show_default=False)],
    workers: Annotated[int, Option(help="Number of worker processes.")] = _default_workers(),
    label: Annotated[Optional[str], Option(help="Free-text tag stored with the run.")] = None,
    match_trades: Annotated[TradeMatchingMode, Option(help="How to match orders against market trades.")] = TradeMatchingMode.all,
    db: Annotated[Path, Option(help="SQLite database path.")] = Path("backtests/runs.db"),
    no_progress: Annotated[bool, Option("--no-progress", help="Suppress per-algo completion lines.")] = False,
) -> None:  # fmt: skip
    algo_paths, day_specs = _parse_args(args)

    if not algo_paths:
        print("Error: no algorithm paths provided")
        sys.exit(1)
    if not day_specs:
        print("Error: no day specs provided (e.g. '1', '2-0')")
        sys.exit(1)

    try:
        algos = discover_algos(algo_paths)
    except (FileNotFoundError, ValueError) as e:
        print(f"Error: {e}")
        sys.exit(1)

    days = _expand_days(day_specs)
    if not days:
        print("Error: did not find data for any requested round/day")
        sys.exit(1)

    rounds_spec = " ".join(day_specs)

    if not no_progress:
        print(f"Running {len(algos)} algos × {len(days)} days on {workers} workers\n")
        print(f"  {'ALGO':<12} {'FINAL PNL':>12}    STATUS")

    import time as _time
    start = _time.monotonic()

    run_id = run_batch(
        algos=algos,
        days=days,
        workers=workers,
        match_trades=match_trades,
        db_path=db,
        label=label,
        rounds_spec=rounds_spec,
        show_progress=not no_progress,
    )

    elapsed = _time.monotonic() - start

    if not no_progress:
        print(f"\nBatch {run_id} complete ({len(algos)} algos × {len(days)} days, {elapsed:.1f}s, {workers} workers)")
        print(f"DB: {db}")
        print(f"Logs: backtests/batch_{run_id}/")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: Register the new script in `pyproject.toml`**

Update the `[project.scripts]` block:

```toml
# Before
[project.scripts]
prosperity4bt = "prosperity4bt.__main__:main"

# After
[project.scripts]
prosperity4bt = "prosperity4bt.__main__:main"
prosperity4bt-batch = "prosperity4bt.batch.cli:main"
```

- [ ] **Step 3: Re-sync**

```bash
uv sync
```

- [ ] **Step 4: Verify the new CLI is installed**

```bash
uv run prosperity4bt-batch --help
```

Expected: typer help output. Exits 0. Contains `--workers`, `--label`, `--db`, `--match-trades`, `--no-progress`.

- [ ] **Step 5: Commit**

```bash
git add prosperity4bt/batch/cli.py pyproject.toml uv.lock
git commit -m "Add prosperity4bt-batch CLI entry point"
```

---

## Task 9: Integration smoke test

**Files:**
- Create: `tests/fixtures/noop_trader.py`
- Create: `tests/fixtures/crash_trader.py`
- Create: `tests/test_batch_smoke.py`

- [ ] **Step 1: Create trader fixtures**

```bash
mkdir -p tests/fixtures
```

Create `tests/fixtures/noop_trader.py`:

```python
from prosperity4bt.datamodel import TradingState


class Trader:
    def run(self, state: TradingState):
        return {}, 0, ""
```

Create `tests/fixtures/crash_trader.py`:

```python
from prosperity4bt.datamodel import TradingState


class Trader:
    def run(self, state: TradingState):
        raise NameError("intentional test failure")
```

- [ ] **Step 2: Write the integration test**

Create `tests/test_batch_smoke.py`:

```python
import sqlite3
from pathlib import Path

from prosperity4bt.batch.discovery import discover_algos
from prosperity4bt.batch.runner import run_batch
from prosperity4bt.models import TradeMatchingMode

FIXTURES = Path(__file__).parent / "fixtures"


def test_batch_runs_ok_and_error_algos(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)

    algos = discover_algos([
        FIXTURES / "noop_trader.py",
        FIXTURES / "crash_trader.py",
    ])

    db_path = tmp_path / "runs.db"

    run_id = run_batch(
        algos=algos,
        days=[(1, 0)],
        workers=2,
        match_trades=TradeMatchingMode.all,
        db_path=db_path,
        label="smoke",
        rounds_spec="1-0",
        show_progress=False,
    )

    assert run_id == 1
    assert db_path.exists()

    conn = sqlite3.connect(db_path)
    try:
        runs = conn.execute("SELECT status, label, n_algos FROM runs").fetchall()
        assert runs == [("complete", "smoke", 2)]

        algo_rows = conn.execute(
            "SELECT algo_name, exit_status, final_pnl, log_path FROM algo_runs ORDER BY algo_name"
        ).fetchall()
        assert len(algo_rows) == 2

        noop = next(r for r in algo_rows if r[0] == "noop_trader")
        assert noop[1] == "ok"
        assert noop[2] == 0.0
        assert noop[3] is not None
        assert Path(noop[3]).exists()

        crash = next(r for r in algo_rows if r[0] == "crash_trader")
        assert crash[1] == "error"
        assert crash[2] is None
        assert crash[3] is None

        error = conn.execute(
            "SELECT error FROM algo_runs WHERE algo_name = 'crash_trader'"
        ).fetchone()[0]
        assert "NameError" in error
        assert "intentional test failure" in error

        pnl_rows = conn.execute(
            "SELECT COUNT(*) FROM pnl_points p "
            "JOIN algo_runs a ON a.id = p.algo_run_id "
            "WHERE a.algo_name = 'crash_trader'"
        ).fetchone()[0]
        assert pnl_rows == 0

        noop_pnl_rows = conn.execute(
            "SELECT COUNT(*) FROM pnl_points p "
            "JOIN algo_runs a ON a.id = p.algo_run_id "
            "WHERE a.algo_name = 'noop_trader'"
        ).fetchone()[0]
        assert noop_pnl_rows > 0
    finally:
        conn.close()
```

- [ ] **Step 3: Run the test**

```bash
uv run pytest tests/test_batch_smoke.py -v
```

Expected: 1 passed. May take 10–30 seconds (spawns workers, runs a full backtest day).

If it fails with pickle errors on Windows about `Trader` not being importable from worker processes: the fixtures must be importable by path. The `run_one` function does `sys.path.insert(0, str(parent))` before `importlib.import_module(stem)`, which handles this. If pytest's own `sys.path` contaminates imports, make sure the fixtures are NOT inside a `tests.fixtures` package — i.e., `tests/fixtures/` must NOT have an `__init__.py`. Verify:

```bash
ls tests/fixtures/
```

Expected: only `noop_trader.py` and `crash_trader.py`, no `__init__.py`.

- [ ] **Step 4: Commit**

```bash
git add tests/fixtures/ tests/test_batch_smoke.py
git commit -m "Add batch runner integration smoke test"
```

---

## Task 10: Full test suite + lint + manual smoke

**Files:** none (verification only)

- [ ] **Step 1: Run the full test suite**

```bash
uv run pytest -v
```

Expected: all tests pass (discovery ~8, db ~6, pnl ~3, smoke ~1 = ~18 tests).

- [ ] **Step 2: Ruff**

```bash
uv run ruff check
```

Expected: clean.

- [ ] **Step 3: Mypy**

```bash
uv run mypy prosperity4bt
```

Expected: clean or only pre-existing warnings.

- [ ] **Step 4: Real CLI smoke — single-algo run still works**

```bash
cat > /tmp/v1.py <<'EOF'
from prosperity4bt.datamodel import TradingState


class Trader:
    def run(self, state: TradingState):
        return {}, 0, ""
EOF
uv run prosperity4bt /tmp/v1.py 1-0 --no-out --no-progress
```

Expected: single-algo backtest completes, prints PnL summary. Exit 0.

- [ ] **Step 5: Real CLI smoke — batch run on a directory**

```bash
mkdir -p /tmp/algos
cp /tmp/v1.py /tmp/algos/v1.py
cat > /tmp/algos/v2.py <<'EOF'
from prosperity4bt.datamodel import TradingState


class Trader:
    def run(self, state: TradingState):
        return {}, 0, ""
EOF

cd $(mktemp -d)
uv --project "$OLDPWD" run prosperity4bt-batch /tmp/algos 1-0 --workers 2
```

(Running in a tmp dir because batch writes to `backtests/` in CWD.)

Expected output shape:
```
Running 2 algos × 1 days on 2 workers
  v1                 0    ok    (N.Ns)
  v2                 0    ok    (N.Ns)

DB: backtests/runs.db
Logs: backtests/batch_1/
```

Then:

```bash
ls backtests/batch_1/
```

Expected: `v1.log`, `v2.log`.

```bash
sqlite3 backtests/runs.db "SELECT id, status, n_algos FROM runs;"
```

Expected: `1|complete|2`.

- [ ] **Step 6: Manual SIGINT test (optional — flaky in CI)**

Run a batch with several slow algos, Ctrl-C partway through:

```bash
uv --project "$OLDPWD" run prosperity4bt-batch /tmp/algos 1 2 3 --workers 1
# press Ctrl-C after ~2 seconds
```

Expected: prints "Interrupted — aborting batch", exits 0 or 130. Check DB:

```bash
sqlite3 backtests/runs.db "SELECT id, status FROM runs ORDER BY id DESC LIMIT 1;"
```

Expected: most recent run has `status = 'aborted'`.

If this step misbehaves, that's acceptable to defer — the unit/integration tests cover the happy path. Note any issue and move on.

- [ ] **Step 7: Clean up scratch files**

```bash
rm -rf /tmp/v1.py /tmp/algos
```

- [ ] **Step 8: Final status**

```bash
git log --oneline
git status
```

Expected: ~8 commits on top of the Spec A tip, working tree clean.

---

## Done

The parallel runner is complete when:

- `uv run pytest` — all green.
- `uv run prosperity4bt-batch /tmp/algos 1-0 --workers 2` writes a new run to `backtests/runs.db` and `.log` files under `backtests/batch_<run_id>/`.
- Crashing algo is recorded with `exit_status='error'` and a traceback.
- No-op algo is recorded with `exit_status='ok'` and non-empty `pnl_points`.
- Single-algo `prosperity4bt` CLI is unaffected.

Follow-up: Spec C (frontend) reads from `backtests/runs.db` + the `.log` files.
