# Streamlit Frontend

**Status:** Approved, ready for implementation plan
**Date:** 2026-04-24
**Scope:** Spec C of a 3-part effort. Builds on Spec A ([P4 migration](2026-04-24-p4-migration-design.md)) and Spec B ([parallel runner](2026-04-24-parallel-runner-design.md)).

## Goal

Local Streamlit web app that reads `backtests/runs.db` (and the `.log` files it references) to show batch history, per-batch results, a PnL-over-time chart comparing algos within a batch, and raw logs for any individual algo run.

## Non-goals

- Live auto-refresh (a manual "Refresh" button in the sidebar is enough).
- Cross-batch PnL comparison (overlaying algos from different batches).
- Batch deletion or prune operations — separate CLI work if wanted later.
- Authentication, remote hosting, multi-user. Strictly a local tool.
- Custom CSS or styled charts. Streamlit defaults only.
- In-progress / live batch monitoring. The UI shows completed (and aborted) runs.

## Context

After Spec B, each batch writes:
- One row in `runs` (metadata + status).
- One row per algo in `algo_runs` (per-algo aggregate + `log_path`).
- One row per timestamp per algo in `pnl_points` (total PnL across products).
- One `.log` file at `backtests/batch_<run_id>/<algo_name>.log` (full sandbox/activity/trade history in the same format as the single-algo backtester).

The user's frontend requirements from the original ask:
- History of algos log (**a**).
- PnL change between algorithms (**b**).
- PnL-over-time graph (**c**).
Plus one additional view picked during brainstorming:
- Raw log viewer per algo (**e**).

## Design

### Architecture

One Streamlit script at `prosperity4bt/ui/app.py`, launched by a new console entry point `prosperity4bt-ui` that shells out to `streamlit run`. No backend API. Streamlit queries SQLite directly on each interaction. No long-running service, no websockets, no file watchers — the user clicks "Refresh" to re-query.

```
$ prosperity4bt-ui [--db PATH]
    └─ subprocess.run(["streamlit", "run", "prosperity4bt/ui/app.py", ...])
         └─ Streamlit opens browser at localhost:8501
              ├─ sidebar: Refresh button, DB path, total run count
              ├─ Section 1: Batch history dataframe (row-selectable)
              └─ Section 2: Tabs for selected batch
                   ├─ Summary (per-algo table)
                   ├─ PnL chart (multi-line over timestamp)
                   └─ Logs (algo picker + full log text)
```

### Module layout

```
prosperity4bt/
  ui/
    __init__.py    # empty marker
    app.py         # the Streamlit script (pure UI layout)
    data.py        # DB query helpers returning DataFrames
    cli.py         # typer entry point that launches streamlit
```

`data.py` exists so that the DB logic is unit-testable without invoking Streamlit. `app.py` holds only presentation code.

### CLI

```
prosperity4bt-ui [--db PATH] [--port PORT]
```

- `--db PATH` *(default `backtests/runs.db`)* — passed to the Streamlit script via the env var `PROSPERITY4BT_UI_DB`.
- `--port PORT` *(default 8501)* — passed through as `--server.port`.

The launcher is a thin typer command that `subprocess.run`s Streamlit. If Streamlit isn't installed it raises a clear error pointing at `uv sync`.

### `ui/data.py` — query helpers

Functions take a `Path` to the DB and return pandas DataFrames:

- `load_runs(db_path) -> DataFrame`
  Columns: `id, started_at, finished_at, label, n_algos, n_workers, status, n_ok, n_error, duration_s`.
  `n_ok` / `n_error` are aggregates over `algo_runs` for that `run_id`. `duration_s` is `finished_at - started_at` (null if still `running`). Sorted by `id` DESC (newest first).

- `load_algo_runs(db_path, run_id) -> DataFrame`
  Columns: `id, algo_name, final_pnl, duration_s, exit_status, error, log_path`. Sorted: `ok` rows first, then `error` rows; within `ok`, by `final_pnl` DESC.

- `load_pnl_series(db_path, run_id) -> DataFrame`
  Wide format suitable for `st.line_chart`. Index: `timestamp` (int). One column per `algo_name` with `ok` exit status. Values: `total_pnl`. Forward-filled is NOT applied — if an algo has a sparser timestamp grid than another, Streamlit will render NaN gaps. In practice all algos share the same timestamp grid (same round/day set), so this is a non-issue.

- `load_log_text(log_path) -> str`
  `Path(log_path).read_text(encoding="utf-8")`. Returns `"(log file not found)"` if missing (e.g. user deleted `backtests/` but kept the DB).

Every query opens a fresh `sqlite3` connection and closes it. No connection pooling — Streamlit re-runs the whole script on every interaction, so there's no long-lived state to share.

### `ui/app.py` — layout

Top of file: read `PROSPERITY4BT_UI_DB` from env (fallback `backtests/runs.db`), stash in `st.session_state["db_path"]` on first run.

**Sidebar:**
- `st.title("prosperity4bt")` (small header text).
- `st.button("Refresh")` → `st.rerun()`.
- `st.caption(f"DB: {db_path}")`.
- `st.caption(f"{len(runs_df)} runs")`.

**Main area, top — Batch history:**
- `st.header("Batch history")`.
- `st.dataframe(runs_df, on_select="rerun", selection_mode="single-row")`. If a row is selected, `st.session_state["selected_run_id"] = runs_df.iloc[selected_idx]["id"]`.

**Main area, bottom — Batch detail (gated on `selected_run_id`):**
- If no batch selected, render `st.info("Select a batch above to see details.")`.
- Otherwise, `st.header(f"Batch {run_id}")` + three tabs via `st.tabs(["Summary", "PnL chart", "Logs"])`.

  **Summary tab:**
  - `st.dataframe(algo_runs_df[visible_cols])` showing `algo_name, final_pnl, duration_s, exit_status`.
  - For each errored algo, an `st.expander(f"Error: {algo_name}")` containing `st.code(error_text)`.

  **PnL chart tab:**
  - If `pnl_series_df` is empty: `st.info("No successful algos in this batch.")`.
  - Else `st.line_chart(pnl_series_df)`.

  **Logs tab:**
  - `algo = st.selectbox("Algo", options=[ok algo names])`.
  - `st.code(load_log_text(log_path_for_algo), language="text")`.
  - If there are no `ok` algos, `st.info("No logs available for this batch.")`.

### Data flow

Manual pull. Streamlit re-executes the whole `app.py` on:
- Initial load.
- Clicking the Refresh button.
- Changing a widget (row selection, tab, selectbox).

Each re-execution calls the relevant `data.py` functions. `sqlite3` opens / closes on every call; for this data volume (a few runs, thousands of pnl_points per algo) that's negligibly fast.

### Dependencies

Add to `pyproject.toml` `[project] dependencies`:
- `streamlit>=1.35.0` (required for `st.dataframe(on_select=...)`)
- `pandas>=2.0.0`

No new dev deps. Pandas is implicitly required by Streamlit but we pin it explicitly because `data.py` uses it directly.

### Testing

- **Unit (tests/test_ui_data.py):**
  - Build a synthetic SQLite DB in a tmp path: 2 runs, each with 2 algos (one `ok` one `error`), with a handful of `pnl_points`.
  - `load_runs`: returns 2 rows, newest first, `n_ok=1, n_error=1` per row, duration computed correctly.
  - `load_algo_runs`: returns 2 rows, `ok` first, `final_pnl` non-null for `ok` and null for `error`.
  - `load_pnl_series`: returns a DataFrame indexed by timestamp, one column for the `ok` algo, `error` algo absent.
  - `load_log_text`: returns expected contents when file exists, `"(log file not found)"` when it doesn't.
- **Manual smoke:**
  1. Run a batch with 2–3 algos, at least one erroring: `prosperity4bt-batch tests/fixtures 1-0 --workers 2`.
  2. `prosperity4bt-ui` → browser opens.
  3. History table shows the batch. Click the row.
  4. Summary tab shows per-algo table, error traceback expandable.
  5. PnL chart tab shows one line per `ok` algo over timestamps 0…max.
  6. Logs tab: pick an `ok` algo, full log renders as text.
  7. Run another batch in another terminal → click Refresh → new row appears at the top.

### Risks and open questions

- **Streamlit row-selection API version.** `st.dataframe(on_select=...)` requires Streamlit ≥ 1.35. Pin `streamlit>=1.35.0` to be safe.
- **Log file size.** A 3-round batch log is ~3 MB. `st.code` with 3 MB of text is slow-but-usable. If it becomes painful we paginate later.
- **Many batches over time.** `load_runs` returns everything. After ~hundreds of runs this might slow the page. Not a near-term problem; LIMIT + pagination is a simple future addition.
- **Concurrent writer.** If the user runs a batch while the UI has the DB open, SQLite's file lock can rarely cause a brief read error. `load_*` functions will retry-once or just let Streamlit's exception handler show it; user clicks Refresh and moves on. Not worth explicit retry logic.
- **Streamlit not installed.** The launcher (`ui/cli.py`) catches `FileNotFoundError` from subprocess and prints a helpful message.
