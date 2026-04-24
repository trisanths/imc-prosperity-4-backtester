# Parallel Multi-Algo Runner

**Status:** Approved, ready for implementation plan
**Date:** 2026-04-24
**Scope:** Spec B of a 3-part effort. Builds on Spec A ([2026-04-24-p4-migration-design.md](2026-04-24-p4-migration-design.md)). Feeds Spec C (frontend, TBD).

## Goal

Run many Prosperity 4 algorithms in parallel across CPU cores and persist results to a SQLite database so a later frontend can display run history, per-algo PnL comparisons, and PnL-over-time charts.

## Non-goals

- Day-parallelism within a single algo (each algo's days run sequentially on one worker).
- Distributed/multi-machine execution.
- Live progress UI (rich TUI, web dashboard). Terminal prints one line per algo-completion; the frontend is Spec C.
- Re-running only failed algos as a dedicated subcommand.
- Automatic cleanup of old `backtests/batch_*` directories.
- Changes to the single-algo `prosperity4bt` CLI.

## Context

After Spec A, the backtester core is a pure function: `run_backtest(trader, file_reader, round_num, day_num, …) -> BacktestResult`. It's already stateless across calls aside from the env vars it writes. Each call is a few seconds of CPU-bound Python. Running N algos serially × M days means total time ≈ N × M × per-day-seconds.

The primary use case is iterating on strategy variants: the user has a folder of `v1.py`, `v2.py`, …, wants to see which performs best, and wants the results to stick around in a queryable form for the frontend.

Python's GIL means the only way to get parallel speedup from CPython code is `multiprocessing`. Each worker is a fresh process that imports the algo module fresh — no global-state leaks between algo variants that happen to share a module name.

## Design

### Architecture

New sub-package `prosperity4bt/batch/` with its own typer-based CLI entry point `prosperity4bt-batch`, installed alongside `prosperity4bt` via `pyproject.toml` `[project.scripts]`. The existing single-algo CLI is untouched.

Main process orchestrates. Workers are a `multiprocessing.Pool` of `max(1, os.cpu_count() - 1)` processes (override with `--workers N`). Each task is one `(algo, round, day)` triple; workers call `run_backtest(...)` and return the `BacktestResult` over a queue. The main process is the sole writer to SQLite.

### CLI

```
prosperity4bt-batch <algos>... <days>... [OPTIONS]
```

- **`<algos>`**: mix of directory paths and `.py` file paths.
  - A directory: globbed `dir/*.py` non-recursively. No `.py` files in the directory → error.
  - A file: must end in `.py`, must exist.
  - Directories and files may be intermixed on the command line.
- **`<days>`**: same format as the existing CLI — `1`, `2-0`, `3--1`, etc. At least one required.
- **`--workers N`** *(default: `max(1, os.cpu_count() - 1)`)*: pool size.
- **`--label TEXT`** *(default: none)*: free-text tag stored in the `runs` row.
- **`--match-trades {all,worse,none}`** *(default: `all`)*: passed to every worker.
- **`--db PATH`** *(default: `backtests/runs.db`)*: SQLite file; created with schema on first use.
- **`--no-progress`**: suppress per-algo-completion print lines (useful when piping output).

### Discovery

`batch/discovery.py` exposes `discover_algos(paths: list[Path]) -> list[AlgoSpec]`:

- `AlgoSpec` dataclass: `name: str` (file stem), `path: Path` (absolute), `content_hash: str` (sha1 of file bytes).
- Rejects duplicate names across the input with `ValueError("duplicate algo name 'vX' — <pathA> and <pathB>")`. User must rename or pick one.
- Output order: the order paths were given on the CLI. Directories are sorted alphabetically internally.

### Worker

`batch/worker.py` exposes `run_one(task: Task) -> WorkerResult`:

- `Task`: `(algo_spec: AlgoSpec, round_num: int, day_num: int, match_trades: TradeMatchingMode)`.
- `WorkerResult`: `(algo_spec, round_num, day_num, result: Optional[BacktestResult], error: Optional[str], duration_s: float)`.
- Implementation:
  1. `sys.path.insert(0, str(algo_spec.path.parent))`.
  2. `importlib.import_module(algo_spec.path.stem)` — module is fresh in this process, so no `reload` dance is needed.
  3. Instantiate `Trader()` (bail out with error if the module has no `Trader` class).
  4. Wrap `run_backtest(...)` in `try/except Exception`: on success populate `result`; on failure populate `error` with `traceback.format_exc()`.
  5. Time the call with `time.monotonic()`.
- `run_one` never raises. The pool sees only successful returns; errors are inside the result.

### Database

`batch/db.py` owns schema creation and row inserts. Schema (executed via `CREATE TABLE IF NOT EXISTS`):

```sql
CREATE TABLE runs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at   TEXT NOT NULL,                    -- ISO8601 UTC
    finished_at  TEXT,
    label        TEXT,
    rounds_spec  TEXT NOT NULL,                    -- "1 2 3" as given on CLI
    n_algos      INTEGER NOT NULL,
    n_workers    INTEGER NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('running', 'complete', 'aborted'))
);

CREATE TABLE algo_runs (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id         INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    algo_name      TEXT NOT NULL,
    algo_path      TEXT NOT NULL,
    algo_hash      TEXT NOT NULL,
    log_path       TEXT,                            -- relative to CWD
    final_pnl      REAL,
    duration_s     REAL,
    exit_status    TEXT NOT NULL CHECK (exit_status IN ('ok', 'error')),
    error          TEXT
);

CREATE TABLE pnl_points (
    algo_run_id    INTEGER NOT NULL REFERENCES algo_runs(id) ON DELETE CASCADE,
    timestamp      INTEGER NOT NULL,                -- monotonic across merged days
    total_pnl      REAL NOT NULL,
    PRIMARY KEY (algo_run_id, timestamp)
);

CREATE INDEX idx_algo_runs_run_id ON algo_runs(run_id);
```

`pnl_points` is populated from the merged activity log: at each unique timestamp, sum `profit_and_loss` across all products. That's the value the frontend plots.

### Runner flow

`batch/runner.py`:

1. Parse CLI → `AlgoSpec`s, `(round, day)` pairs.
2. `db.insert_run(...)` → get `run_id`. Status `'running'`. Create directory `backtests/batch_<run_id>/`.
3. Build tasks: the Cartesian product of algos × days. Order doesn't matter for SQLite correctness (the pool is unordered anyway).
4. `with Pool(workers) as pool: for result in pool.imap_unordered(run_one, tasks):` — stream results as they finish.
5. Accumulate per-algo: buffer `BacktestResult`s per `(algo_name)` until all its days return.
6. When an algo's days are all in:
   - If any day errored → single `algo_runs` row with `exit_status='error'`, `error = concatenated tracebacks`, null `log_path` / `final_pnl`.
   - Else → `merge_results()` across days (using the existing util from `__main__.py`, factored out to `prosperity4bt/output.py` if needed), write merged log to `backtests/batch_<run_id>/<algo_name>.log`, compute `final_pnl` (sum of last-timestamp per-product PnL), compute `pnl_points` series, insert `algo_runs` + batch-insert `pnl_points`.
   - Print a completion line: `v1    72,149    ok    (6.2s)`.
7. On SIGINT / KeyboardInterrupt: `pool.terminate()`, mark `runs.status = 'aborted'`, commit in-flight results, exit cleanly.
8. On normal completion: `runs.status = 'complete'`, `runs.finished_at = now`. Print summary table.

### Summary table

```
Batch 42 complete (3 algos × 3 days, 18.4s, 7 workers)

  ALGO     FINAL PNL   STATUS
  v1       72,149      ok
  v2       -3,210      ok
  v3       —           error (NameError: name 'foo' is not defined)

DB: backtests/runs.db
Logs: backtests/batch_42/
```

Alignment is simple `f"{name:<10}{pnl:>12,.0f}    {status}"` — no tables library.

### Module layout

```
prosperity4bt/
  batch/
    __init__.py
    cli.py          # typer app, arg parsing, main()
    discovery.py    # discover_algos, AlgoSpec
    worker.py       # run_one, Task, WorkerResult
    db.py           # schema + insert helpers
    runner.py       # orchestrator
  output.py         # merge_results, write_output (extracted from __main__.py)
```

`__main__.py` imports `output.merge_results` / `output.write_output` instead of defining them locally. This is a small refactor and keeps `__main__.py` focused on the single-algo CLI.

## What does NOT change

- `runner.py` (the backtesting core) — untouched.
- `data.py`, `models.py`, `datamodel.py`, `file_reader.py` — untouched.
- The single-algo `prosperity4bt` CLI — argument-compatible.

## Verification

- **Unit:** `discover_algos` — directory expansion, explicit list, mix of both, duplicate-name rejection.
- **Unit:** `pnl_points` extraction — canned `BacktestResult` with known activity logs → expected `[(ts, total_pnl), …]`.
- **Integration smoke:** Two trivial traders in a tmp dir — one no-op, one that raises `NameError` inside `run`. Run `prosperity4bt-batch tmp/ 1-0 --workers 2 --db /tmp/smoke.db`. Assert:
  - `runs` table has one row, `status='complete'`.
  - `algo_runs` has two rows, one `ok` with non-null `log_path` + `final_pnl=0`, one `error` with traceback containing `NameError`.
  - `pnl_points` has rows only for the `ok` algo, all `total_pnl=0`.
  - `backtests/batch_<id>/noop.log` exists and opens cleanly.
- **Integration (timing):** 4 trivial algos × 1 day with `--workers 4` finishes in < 2× the per-algo wall time (sanity check that parallelism is active).
- **SIGINT:** During a long batch, Ctrl-C → `runs.status = 'aborted'`, partial `algo_runs` rows present for completed algos, no leftover worker zombies.

## Risks and open questions

- **Multiprocessing on Windows:** `spawn` start method requires that `Task`/`AlgoSpec` are picklable (dataclasses of primitives — fine) and the module entry point is guarded by `if __name__ == '__main__':` (typer handles this, but worth verifying).
- **Algo module filename collisions:** two algos both named `v1.py` in different directories can't both be imported in the same worker process (second import returns the cached first). Discovery rejects duplicate names up front, which sidesteps this.
- **SQLite concurrent writes:** main process is the only writer, so contention is zero. No WAL mode needed.
- **Log file size on disk:** a full 3-round batch with 10 algos can produce ~30 MB of `.log` files. Acceptable. If it gets painful we add a `prune` command later.
- **Algos that `sys.exit()` inside `run()`:** would kill the worker. `run_one`'s `except Exception` does not catch `SystemExit`. Unlikely in practice; noted but not guarded.
- **`stdout` from algos:** workers capture trader stdout per-timestamp into the `SandboxLogRow` (existing behavior). The pool process's own stdout is never printed to the terminal during a batch — only the main process prints completion lines.
