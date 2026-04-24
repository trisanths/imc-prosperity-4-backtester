# Prosperity 4 Migration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rename the `prosperity3bt` backtester to `prosperity4bt`, replace P3 data with P4 rounds 1–3, update product limits and currency, and produce a working `prosperity4bt` CLI that backtests a trader against the new data.

**Architecture:** Pure rename + constants swap + data replacement. No changes to order-matching, log format, or CLI shape. The backtester core is already product-agnostic; only the `LIMITS` dict, the hardcoded `SEASHELLS` literal, env var names, and the package/CLI name are P3-specific.

**Tech Stack:** Python 3.9+, `uv` for env management, `typer` for CLI, `tqdm`, `orjson`, `IPython`. No test framework is installed and none will be added — verification is done via CLI smoke tests with a tiny throwaway trader.

**Companion spec:** [2026-04-24-p4-migration-design.md](../specs/2026-04-24-p4-migration-design.md)

---

## File Map

**Renamed (directory rename, content edits follow):**
- `prosperity3bt/` → `prosperity4bt/`

**Modified:**
- `prosperity4bt/data.py` — `LIMITS` dict; `prosperity3bt` imports
- `prosperity4bt/models.py` — `"SEASHELLS"` → `"XIRECS"`; imports
- `prosperity4bt/runner.py` — env var names; imports
- `prosperity4bt/__main__.py` — imports; version string prefix
- `prosperity4bt/file_reader.py` — `resources.files("prosperity3bt.resources…")` → `prosperity4bt`
- `prosperity4bt/open.py` — imports (no URL change; visualizer is out of scope but we keep the pass-through)
- `prosperity4bt/parse_submission_logs.py` — imports
- `pyproject.toml` — package name, scripts, URLs, package-data glob, mypy override, tool.setuptools
- `.github/workflows/build.yml` — `mypy prosperity3bt` → `mypy prosperity4bt`; PyPI environment URL
- `README.md` — rewrite per spec

**Deleted:**
- `prosperity3bt/resources/round{0,1,2,3,4,5,6,7,8}/` (all old P3 data)
- `prosperity3bt/resources/prosp4/round2/probe/`
- `prosperity3bt/resources/prosp4/round2/round2logs/`
- `prosperity3bt/resources/prosp4/round2/round2_growing_your_outpost.md`
- `prosperity3bt/resources/prosp4/round3/data-capsules/`
- `prosperity3bt/resources/prosp4/round3/round3logs/`
- `prosperity3bt/resources/prosp4/round3/round3_gloves_off.md`

**Created:**
- `prosperity4bt/resources/round1/__init__.py` (empty)
- `prosperity4bt/resources/round2/__init__.py` (empty)
- `prosperity4bt/resources/round3/__init__.py` (empty)

**Moved (part of delete-and-flatten):**
- `prosperity3bt/resources/prosp4/round{1,2,3}/*.csv` → `prosperity4bt/resources/round{1,2,3}/*.csv`

---

## Task 1: Rename the package directory

**Files:**
- Rename: `prosperity3bt/` → `prosperity4bt/`

- [ ] **Step 1: Rename the directory via git**

```bash
git mv prosperity3bt prosperity4bt
```

Expected: git stages the move for every file under the directory.

- [ ] **Step 2: Verify the move**

```bash
git status
```

Expected: dozens of `renamed: prosperity3bt/... -> prosperity4bt/...` entries, no other changes. Working tree should still have `prosperity4bt/__init__.py`, `prosperity4bt/data.py`, etc.

- [ ] **Step 3: Do not commit yet — imports are still broken**

The directory is renamed but every `.py` file inside still says `from prosperity3bt.X import Y`. Next task fixes that. Leaving uncommitted so Task 1 + Task 2 land as one working commit.

---

## Task 2: Update all internal imports to `prosperity4bt`

**Files:**
- Modify: `prosperity4bt/data.py:4-5`
- Modify: `prosperity4bt/models.py:7`
- Modify: `prosperity4bt/runner.py:8-27`
- Modify: `prosperity4bt/__main__.py:11-15`
- Modify: `prosperity4bt/file_reader.py:38`
- Modify: `prosperity4bt/parse_submission_logs.py` (if it has any `prosperity3bt` imports; see step 1)

- [ ] **Step 1: Confirm the set of files that still reference `prosperity3bt`**

```bash
grep -rln "prosperity3bt" prosperity4bt/
```

Expected: 7 Python files listed (`data.py`, `models.py`, `runner.py`, `__main__.py`, `file_reader.py`, `open.py`, `parse_submission_logs.py`) — or a subset if some don't import the package.

- [ ] **Step 2: Bulk-replace `prosperity3bt` with `prosperity4bt` inside the package**

For each listed file, replace every occurrence of `prosperity3bt` with `prosperity4bt`. Use Edit with `replace_all=true`, one file at a time. Do NOT sed across unrelated files — only the .py files in `prosperity4bt/`.

Example for `data.py`:

```python
# Before
from prosperity3bt.datamodel import Symbol, Trade
from prosperity3bt.file_reader import FileReader

# After
from prosperity4bt.datamodel import Symbol, Trade
from prosperity4bt.file_reader import FileReader
```

The only non-import occurrences are:
- `file_reader.py:38`: `resources.files(f"prosperity3bt.resources.{...}")` → `f"prosperity4bt.resources.{...}"`
- `__main__.py:176`: `print(f"prosperity3bt {metadata.version(__package__)}")` → `print(f"prosperity4bt {metadata.version(__package__)}")`

`replace_all=true` on the string `prosperity3bt` handles both automatically.

- [ ] **Step 3: Verify no stragglers inside the package**

```bash
grep -rln "prosperity3bt" prosperity4bt/
```

Expected: no output.

- [ ] **Step 4: Commit the rename + import fix as one atomic change**

```bash
git add -A
git commit -m "Rename prosperity3bt package to prosperity4bt"
```

---

## Task 3: Update env var names in `runner.py`

**Files:**
- Modify: `prosperity4bt/runner.py:322-323`

- [ ] **Step 1: Replace the env var names**

In `prosperity4bt/runner.py`, change:

```python
    os.environ["PROSPERITY3BT_ROUND"] = str(round_num)
    os.environ["PROSPERITY3BT_DAY"] = str(day_num)
```

to:

```python
    os.environ["PROSPERITY4BT_ROUND"] = str(round_num)
    os.environ["PROSPERITY4BT_DAY"] = str(day_num)
```

- [ ] **Step 2: Add a one-line comment about `Trader.bid()`**

Directly above the `trader.run(state)` invocation block (currently near `runner.py:362`), add:

```python
        # Prosperity 4 traders may define an optional Trader.bid() for the Round 2
        # Market Access Fee auction. IMC ignores it during simulations, so do we.
```

- [ ] **Step 3: Verify no other `PROSPERITY3BT` references exist**

```bash
grep -rn "PROSPERITY3BT" prosperity4bt/
```

Expected: no output.

- [ ] **Step 4: Commit**

```bash
git add prosperity4bt/runner.py
git commit -m "Rename env vars PROSPERITY3BT_* -> PROSPERITY4BT_* and note bid()"
```

---

## Task 4: Update currency literal in `models.py`

**Files:**
- Modify: `prosperity4bt/models.py:82`

- [ ] **Step 1: Change the hardcoded currency string**

In the `TradeRow.__str__` method, change:

```python
    "currency": "SEASHELLS",
```

to:

```python
    "currency": "XIRECS",
```

- [ ] **Step 2: Verify no other `SEASHELLS` references**

```bash
grep -rn "SEASHELLS" prosperity4bt/
```

Expected: no output (CSV files only contain `XIRECS` since they're P4 data — which isn't moved yet, but either way `SEASHELLS` should be gone from code).

- [ ] **Step 3: Commit**

```bash
git add prosperity4bt/models.py
git commit -m "Change output currency from SEASHELLS to XIRECS"
```

---

## Task 5: Replace `LIMITS` dict in `data.py`

**Files:**
- Modify: `prosperity4bt/data.py:7-23`

- [ ] **Step 1: Replace the dict**

In `prosperity4bt/data.py`, replace the entire existing `LIMITS = { ... }` block (lines 7–23) with:

```python
LIMITS = {
    "ASH_COATED_OSMIUM": 80,
    "INTARIAN_PEPPER_ROOT": 80,
    "HYDROGEL_PACK": 200,
    "VELVETFRUIT_EXTRACT": 200,
    "VEV_4000": 300,
    "VEV_4500": 300,
    "VEV_5000": 300,
    "VEV_5100": 300,
    "VEV_5200": 300,
    "VEV_5300": 300,
    "VEV_5400": 300,
    "VEV_5500": 300,
    "VEV_6000": 300,
    "VEV_6500": 300,
}
```

- [ ] **Step 2: Commit**

```bash
git add prosperity4bt/data.py
git commit -m "Replace position limits with Prosperity 4 products"
```

---

## Task 6: Delete old P3 data and user scratch folders

**Files:**
- Delete: `prosperity4bt/resources/round{0..8}/` (the tracked P3 data)
- Delete (from user's main working copy, outside the worktree): see note below

⚠️ **Important context about worktrees**: the P4 data currently lives at `C:/Users/pyro/Videos/imc-prosperity-3-backtester/prosperity3bt/resources/prosp4/` — that's the **main working copy**, not this worktree. The worktree's `prosperity4bt/resources/` still has the old P3 rounds but no `prosp4/`. We need to move the P4 data into the worktree. Do that in Task 7. In this task, just clean out the old P3 data from the worktree.

- [ ] **Step 1: Confirm what's currently under `prosperity4bt/resources/` in the worktree**

```bash
ls prosperity4bt/resources/
```

Expected: `__init__.py  round0  round1  round2  round3  round4  round5  round6  round7  round8`

- [ ] **Step 2: Delete every `roundN` directory**

```bash
rm -rf prosperity4bt/resources/round0 prosperity4bt/resources/round1 prosperity4bt/resources/round2 prosperity4bt/resources/round3 prosperity4bt/resources/round4 prosperity4bt/resources/round5 prosperity4bt/resources/round6 prosperity4bt/resources/round7 prosperity4bt/resources/round8
```

- [ ] **Step 3: Confirm `resources/` now only has `__init__.py`**

```bash
ls prosperity4bt/resources/
```

Expected: `__init__.py` only.

- [ ] **Step 4: Do not commit yet — the package is now broken (no data)**

The next task adds the P4 data back. Committing mid-way would leave a broken checkpoint.

---

## Task 7: Copy P4 data into the worktree and flatten

**Files:**
- Create: `prosperity4bt/resources/round1/*.csv` (6 files)
- Create: `prosperity4bt/resources/round1/__init__.py`
- Create: `prosperity4bt/resources/round2/*.csv` (6 files)
- Create: `prosperity4bt/resources/round2/__init__.py`
- Create: `prosperity4bt/resources/round3/*.csv` (6 files)
- Create: `prosperity4bt/resources/round3/__init__.py`

Source location (outside worktree): `C:/Users/pyro/Videos/imc-prosperity-3-backtester/prosperity3bt/resources/prosp4/round{1,2,3}/`

- [ ] **Step 1: Create the target directories**

```bash
mkdir -p prosperity4bt/resources/round1 prosperity4bt/resources/round2 prosperity4bt/resources/round3
```

- [ ] **Step 2: Copy only the CSV files for round 1**

```bash
cp "C:/Users/pyro/Videos/imc-prosperity-3-backtester/prosperity3bt/resources/prosp4/round1/"*.csv prosperity4bt/resources/round1/
```

Expected to land: `prices_round_1_day_-2.csv`, `prices_round_1_day_-1.csv`, `prices_round_1_day_0.csv`, `trades_round_1_day_-2.csv`, `trades_round_1_day_-1.csv`, `trades_round_1_day_0.csv` (6 files).

- [ ] **Step 3: Copy round 2 CSVs only (skip probe/, round2logs/, .md)**

```bash
cp "C:/Users/pyro/Videos/imc-prosperity-3-backtester/prosperity3bt/resources/prosp4/round2/"*.csv prosperity4bt/resources/round2/
```

Expected: 6 CSV files. Confirm no `probe`, `round2logs`, or `.md` files were picked up:

```bash
ls prosperity4bt/resources/round2/
```

Expected: only the 6 CSVs (plus nothing else yet).

- [ ] **Step 4: Copy round 3 CSVs only (skip data-capsules/, round3logs/, .md, .png)**

```bash
cp "C:/Users/pyro/Videos/imc-prosperity-3-backtester/prosperity3bt/resources/prosp4/round3/"*.csv prosperity4bt/resources/round3/
```

Expected: 6 CSV files.

- [ ] **Step 5: Create empty `__init__.py` in each new round dir**

```bash
touch prosperity4bt/resources/round1/__init__.py
touch prosperity4bt/resources/round2/__init__.py
touch prosperity4bt/resources/round3/__init__.py
```

These are required by `importlib.resources.files(f"prosperity4bt.resources.round{N}")` in `file_reader.py:38`.

- [ ] **Step 6: Verify the final layout**

```bash
ls prosperity4bt/resources/round1/ prosperity4bt/resources/round2/ prosperity4bt/resources/round3/
```

Expected in each: `__init__.py` + 3 `prices_*.csv` + 3 `trades_*.csv` = 7 items per round.

- [ ] **Step 7: Sanity check — does a sample file contain P4 products?**

```bash
head -3 prosperity4bt/resources/round1/prices_round_1_day_0.csv
```

Expected: header row, then rows mentioning `ASH_COATED_OSMIUM` and/or `INTARIAN_PEPPER_ROOT`. Must not mention `RAINFOREST_RESIN` or `KELP`.

- [ ] **Step 8: Commit the data swap**

```bash
git add -A prosperity4bt/resources/
git commit -m "Replace P3 round data with P4 rounds 1-3"
```

⚠️ Note: The user's personal scratch folders (`prosp4/round2/probe/`, `prosp4/round3/data-capsules/`, etc.) still exist in their main working copy outside the worktree. They will remain there untouched — cleanup of the original `prosp4/` source in the main working directory is the user's choice post-merge, not ours to do from the worktree.

---

## Task 8: Update `pyproject.toml`

**Files:**
- Modify: `pyproject.toml` (multiple lines)

- [ ] **Step 1: Apply the following field changes**

```toml
# Before
name = "prosperity3bt"
description = "Backtester for IMC Prosperity 3 algorithms"

# After
name = "prosperity4bt"
description = "Backtester for IMC Prosperity 4 algorithms"
```

```toml
# Before
[project.scripts]
prosperity3bt = "prosperity3bt.__main__:main"

# After
[project.scripts]
prosperity4bt = "prosperity4bt.__main__:main"
```

```toml
# Before
[project.urls]
Repository = "https://github.com/jmerle/imc-prosperity-3-backtester"
Issues = "https://github.com/jmerle/imc-prosperity-3-backtester/issues"
Changelog = "https://github.com/jmerle/imc-prosperity-3-backtester/releases"

# After (remove URLs — fork doesn't have its own public URL set yet)
```

Delete the entire `[project.urls]` section. (A fork without its own project URLs is fine; setuptools accepts missing `urls`.)

```toml
# Before
[tool.setuptools.packages.find]
include = ["prosperity3bt", "prosperity3bt.*"]

[tool.setuptools.package-data]
prosperity3bt = ["resources/*/*.csv"]

# After
[tool.setuptools.packages.find]
include = ["prosperity4bt", "prosperity4bt.*"]

[tool.setuptools.package-data]
prosperity4bt = ["resources/*/*.csv"]
```

```toml
# Before
[[tool.mypy.overrides]]
module = "prosperity3bt.datamodel"
ignore_errors = true

# After
[[tool.mypy.overrides]]
module = "prosperity4bt.datamodel"
ignore_errors = true
```

- [ ] **Step 2: Verify no `prosperity3bt` references remain**

```bash
grep -n "prosperity3bt\|prosperity-3" pyproject.toml
```

Expected: no output.

- [ ] **Step 3: Sync and confirm the package builds cleanly**

```bash
uv sync
```

Expected: resolves, installs, no errors. The `uv.lock` file will be updated in place.

- [ ] **Step 4: Confirm the CLI is installed under the new name**

```bash
uv run prosperity4bt --help
```

Expected: typer help output, usage begins with `prosperity4bt`. Exits 0.

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml uv.lock
git commit -m "Update pyproject.toml for prosperity4bt package"
```

---

## Task 9: Update GitHub workflow

**Files:**
- Modify: `.github/workflows/build.yml`

- [ ] **Step 1: Update the mypy target**

```yaml
# Before
      - name: Run mypy
        run: uv run mypy prosperity3bt

# After
      - name: Run mypy
        run: uv run mypy prosperity4bt
```

- [ ] **Step 2: Update the PyPI publish URL**

```yaml
# Before
    environment:
      name: pypi
      url: https://pypi.org/p/prosperity3bt

# After
    environment:
      name: pypi
      url: https://pypi.org/p/prosperity4bt
```

- [ ] **Step 3: Verify no stragglers**

```bash
grep -n "prosperity3bt" .github/workflows/build.yml
```

Expected: no output.

- [ ] **Step 4: Commit**

```bash
git add .github/workflows/build.yml
git commit -m "Update CI workflow to build prosperity4bt"
```

---

## Task 10: Rewrite README

**Files:**
- Overwrite: `README.md`

- [ ] **Step 1: Replace the entire README with the P4 content below**

````markdown
# IMC Prosperity 4 Backtester

Backtester for [IMC Prosperity 4](https://prosperity.imc.com/) algorithms. Forked from [jmerle/imc-prosperity-3-backtester](https://github.com/jmerle/imc-prosperity-3-backtester) and retargeted to Prosperity 4 products, currency, and data.

## Usage

```sh
# Install from a local checkout (no PyPI release yet)
pip install -e .

# Run the backtester on an algorithm using all days from round 1
prosperity4bt <path to algorithm file> 1
```

More examples:

```sh
# Backtest on all days from round 2
prosperity4bt example/starter.py 2

# Backtest on round 1 day 0
prosperity4bt example/starter.py 1-0

# Backtest on round 1 day -1 and round 1 day 0
prosperity4bt example/starter.py 1--1 1-0

# Backtest on all days from rounds 1 and 2
prosperity4bt example/starter.py 1 2

# Merge profit and loss across days
prosperity4bt example/starter.py 1 --merge-pnl

# Write algorithm output to custom file
prosperity4bt example/starter.py 1 --out example.log

# Skip saving the output log to a file
prosperity4bt example/starter.py 1 --no-out

# Backtest on custom data (directory structure must match prosperity4bt/resources/)
prosperity4bt example/starter.py 1 --data prosperity4bt/resources

# Print trader's output to stdout while running
prosperity4bt example/starter.py 1 --print
```

## Order Matching

Orders placed by `Trader.run` at a given timestamp are matched against the order depths and market trades of that timestamp's state. Order depths take priority: if an order can be filled completely using volume in the relevant order depth, market trades are not considered. If not, the backtester matches your order against the timestamp's market trades, assuming the counterparty is willing to trade at the price and volume of your quote. Market trades are matched at the price of your orders.

Matching orders against market trades can be configured with `--match-trades`:
- `--match-trades all` (default): match market trades with prices equal to or worse than your quotes.
- `--match-trades worse`: match market trades with prices strictly worse than your quotes.
- `--match-trades none`: do not match market trades against orders.

Position limits are enforced before orders are matched to order depths. If your orders for a product would push your position past its limit, all your orders for that product are cancelled for that timestamp.

## Data Files

Data included for the following rounds:

- **Round 1:** prices and anonymized trades data on `ASH_COATED_OSMIUM` and `INTARIAN_PEPPER_ROOT`.
- **Round 2:** prices and anonymized trades data on `ASH_COATED_OSMIUM` and `INTARIAN_PEPPER_ROOT`.
- **Round 3:** prices and anonymized trades data on `HYDROGEL_PACK`, `VELVETFRUIT_EXTRACT`, and the `VEV_4000`/`VEV_4500`/`VEV_5000`/`VEV_5100`/`VEV_5200`/`VEV_5300`/`VEV_5400`/`VEV_5500`/`VEV_6000`/`VEV_6500` vouchers.

## Position Limits

| Product                   | Limit |
|---------------------------|-------|
| `ASH_COATED_OSMIUM`       | 80    |
| `INTARIAN_PEPPER_ROOT`    | 80    |
| `HYDROGEL_PACK`           | 200   |
| `VELVETFRUIT_EXTRACT`     | 200   |
| `VEV_*` (each of 10)      | 300   |

## Out of Scope

This backtester focuses on the algorithmic trading loop only. The following are **not** simulated:

- Manual trading challenges (opening auctions, budget allocation, Bio-Pod bids).
- Round 2 Market Access Fee (MAF) scoring. `Trader.bid()` is accepted on the class but silently ignored — IMC itself doesn't apply it during submission tests.
- Conversions / observations (Prosperity 3 had a MAGNIFICENT_MACARONS conversion mechanic; Prosperity 4 does not introduce a conversion product in rounds 1–3).

## Environment Variables

During backtests the following env vars are set so the trader can know the round and day it's running on:

- `PROSPERITY4BT_ROUND` — round number
- `PROSPERITY4BT_DAY` — day number

These do not exist in the official submission environment, so code you submit must not require them.

## Development

1. Install [uv](https://docs.astral.sh/uv/).
2. Clone the repo.
3. `uv venv && uv sync` in the project root.
4. Changes to the `prosperity4bt/` package are picked up automatically the next time you run `prosperity4bt` inside the venv.
````

- [ ] **Step 2: Verify the new README**

```bash
grep -c "prosperity4bt" README.md
grep -c "prosperity3bt" README.md
grep -c "SEASHELLS" README.md
```

Expected: first count ≥ 10, second and third are 0.

- [ ] **Step 3: Commit**

```bash
git add README.md
git commit -m "Rewrite README for Prosperity 4"
```

---

## Task 11: Smoke verification

**Files:**
- Create (temporary, not committed): `/tmp/noop_trader.py`
- Create (temporary, not committed): `/tmp/limit_trader.py`

- [ ] **Step 1: Write a no-op trader**

Write file `/tmp/noop_trader.py`:

```python
from prosperity4bt.datamodel import TradingState


class Trader:
    def run(self, state: TradingState):
        return {}, 0, ""
```

- [ ] **Step 2: Run against each round; confirm exit 0 and PnL output**

```bash
uv run prosperity4bt /tmp/noop_trader.py 1 --no-out --no-progress
```
Expected: prints "Backtesting … on round 1 day -2/-1/0", then per-product PnL lines, then a total. Exit 0. No stack traces.

```bash
uv run prosperity4bt /tmp/noop_trader.py 2 --no-out --no-progress
```
Expected: same shape, round 2 days -1/0/1.

```bash
uv run prosperity4bt /tmp/noop_trader.py 3 --no-out --no-progress
```
Expected: same shape, round 3 days 0/1/2, product lines include `HYDROGEL_PACK`, `VELVETFRUIT_EXTRACT`, and the 10 `VEV_*` symbols.

- [ ] **Step 3: Write a limit-triggering trader**

Write file `/tmp/limit_trader.py`:

```python
from prosperity4bt.datamodel import Order, TradingState


class Trader:
    def run(self, state: TradingState):
        orders = {"ASH_COATED_OSMIUM": [Order("ASH_COATED_OSMIUM", 100_000, 1_000)]}
        return orders, 0, ""
```

This trader tries to buy 1000 units at a price so high it will always hit top of book — it must trip the 80-unit position limit.

- [ ] **Step 4: Run and confirm limit enforcement**

```bash
uv run prosperity4bt /tmp/limit_trader.py 1-0 --no-out --no-progress
```

Expected: exits 0. Does NOT crash. (It will accumulate position up to 80 then start getting orders cancelled; the log would show sandbox lines about "exceeded limit" but we're running with `--no-out`, so we just care the run terminated.)

- [ ] **Step 5: Verify output log contains `XIRECS`, not `SEASHELLS`**

```bash
uv run prosperity4bt /tmp/noop_trader.py 1-0 --out /tmp/p4_smoke.log --no-progress
grep -c XIRECS /tmp/p4_smoke.log
grep -c SEASHELLS /tmp/p4_smoke.log
```

Expected: first count > 0 (since the Round 1 CSVs contain XIRECS trades and the log serializes them), second count = 0.

- [ ] **Step 6: Verify env var is set with the new name**

Write file `/tmp/env_trader.py`:

```python
import os

from prosperity4bt.datamodel import TradingState


class Trader:
    _logged = False

    def run(self, state: TradingState):
        if not Trader._logged:
            print(f"ROUND={os.environ.get('PROSPERITY4BT_ROUND')} DAY={os.environ.get('PROSPERITY4BT_DAY')}")
            print(f"OLD_ROUND={os.environ.get('PROSPERITY3BT_ROUND')}")
            Trader._logged = True
        return {}, 0, ""
```

```bash
uv run prosperity4bt /tmp/env_trader.py 2-0 --no-out --no-progress --print
```

Expected output contains `ROUND=2 DAY=0` and `OLD_ROUND=None`.

- [ ] **Step 7: Clean up smoke scripts**

```bash
rm -f /tmp/noop_trader.py /tmp/limit_trader.py /tmp/env_trader.py /tmp/p4_smoke.log
```

- [ ] **Step 8: No commit — verification only**

All verification artifacts were outside the repo. If all steps passed, the migration is done. If any failed, return to the relevant task and fix.

---

## Task 12: Final lint pass

**Files:**
- Whole package

- [ ] **Step 1: Run ruff**

```bash
uv run ruff check
```

Expected: clean or only pre-existing warnings (no new ones from this migration).

- [ ] **Step 2: Run mypy**

```bash
uv run mypy prosperity4bt
```

Expected: clean or only pre-existing warnings.

- [ ] **Step 3: If anything failed, fix and commit**

If ruff or mypy surface issues caused by this migration, fix them and commit:

```bash
git add -u
git commit -m "Fix lint issues after prosperity4bt migration"
```

If nothing needs fixing, skip the commit.

- [ ] **Step 4: Final status check**

```bash
git log --oneline main..HEAD
git status
```

Expected: 6–8 clean commits on top of main, working tree clean.

---

## Done

The migration is complete when:

- `uv run prosperity4bt --help` works.
- `uv run prosperity4bt /tmp/noop_trader.py 1 2 3` runs cleanly.
- `grep -r prosperity3bt . --exclude-dir=.git` returns only references in `docs/superpowers/specs/` and `docs/superpowers/plans/` (historical) plus the `uv.lock` file name resolution (none expected).
- `grep -r SEASHELLS prosperity4bt/` returns nothing.

Follow-up specs (not in this plan): Spec B (parallel multi-algo runner), Spec C (frontend for algo history / PnL charts).
