# Prosperity 3 → Prosperity 4 Backtester Migration

**Status:** Approved, ready for implementation plan
**Date:** 2026-04-24
**Scope:** Spec A of a 3-part effort (A: migration, B: parallel runner, C: frontend)

## Goal

Retarget the existing `prosperity3bt` backtester to Prosperity 4. Clean break — no P3 compatibility, no dual-mode support. When this is done, the project is a Prosperity 4 tool end to end: package name, CLI command, bundled data, env vars, and docs.

## Non-goals

- Spec B (parallel multi-algo runner).
- Spec C (web frontend).
- Tutorial round (`EMERALDS` / `TOMATOES`) data — not shipped; CLI supports rounds 1–3 only.
- Manual trading challenges (opening auctions, budget allocation, Bio-Pod bids).
- Round 2 Market Access Fee (MAF) scoring — IMC explicitly states `Trader.bid()` is ignored during simulation.
- Visualizer compatibility (nice-to-have side effect; not a requirement).

## Context

The current backtester (`prosperity3bt`) simulates IMC Prosperity 3 rounds 0–8. It reads prices/trades/observations CSVs, drives a user `Trader.run(state)` loop, matches orders against order book depth and market trades, and emits a log file.

Prosperity 4 data has been added by the user to `prosperity3bt/resources/prosp4/round{1,2,3}/`. Inspection confirms:

- CSV schemas (prices and trades) are **identical** to P3: same column order, same separator (`;`).
- Currency string changed: `SEASHELLS` → `XIRECS`.
- Products per round:
  - **Round 1:** `ASH_COATED_OSMIUM`, `INTARIAN_PEPPER_ROOT`.
  - **Round 2:** same products as Round 1 (refined algo + MAF mechanic that doesn't affect the sim).
  - **Round 3:** `HYDROGEL_PACK`, `VELVETFRUIT_EXTRACT`, and 10 voucher strikes `VEV_{4000,4500,5000,5100,5200,5300,5400,5500,6000,6500}`.
- No conversion/observation CSVs present in rounds 1–3. P3 had `MAGNIFICENT_MACARONS` conversion observations; P4 so far has no equivalent.

## Design

### 1. Package rename (`prosperity3bt` → `prosperity4bt`)

- Rename directory `prosperity3bt/` → `prosperity4bt/`.
- Update `pyproject.toml`: `name`, `[project.scripts]` (`prosperity3bt` → `prosperity4bt`), `description`, project URLs.
- Rewrite every `from prosperity3bt.X import Y` to `from prosperity4bt.X import Y` across the codebase.
- Rename env vars set by `runner.py`: `PROSPERITY3BT_ROUND` → `PROSPERITY4BT_ROUND`, `PROSPERITY3BT_DAY` → `PROSPERITY4BT_DAY`.
- Update `.github/workflows/*` references, badge URLs in README.
- `uv.lock` regenerated automatically by `uv sync` after the above.

### 2. Data replacement

Target layout under `prosperity4bt/resources/`:

```
resources/
  __init__.py
  round1/
    prices_round_1_day_-2.csv
    prices_round_1_day_-1.csv
    prices_round_1_day_0.csv
    trades_round_1_day_-2.csv
    trades_round_1_day_-1.csv
    trades_round_1_day_0.csv
  round2/
    prices_round_2_day_-1.csv
    prices_round_2_day_0.csv
    prices_round_2_day_1.csv
    trades_round_2_day_-1.csv
    trades_round_2_day_0.csv
    trades_round_2_day_1.csv
  round3/
    prices_round_3_day_0.csv
    prices_round_3_day_1.csv
    prices_round_3_day_2.csv
    trades_round_3_day_0.csv
    trades_round_3_day_1.csv
    trades_round_3_day_2.csv
```

Steps:

- Delete all existing P3 round directories: `round0/`, `round1/`, …, `round8/`.
- Move contents of `resources/prosp4/round1/`, `/round2/`, `/round3/` up one level into `resources/round1/`, `/round2/`, `/round3/`.
- Remove `resources/prosp4/` afterwards.
- Delete user scratch artifacts before moving:
  - `round2/probe/` (entire folder)
  - `round2/round2logs/` (entire folder)
  - `round2/round2_growing_your_outpost.md`
  - `round3/data-capsules/` (entire folder)
  - `round3/round3logs/` (entire folder)
  - `round3/round3_gloves_off.md`

### 3. `data.py` — `LIMITS` dict

Replace the existing dict with:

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

### 4. `models.py` — currency string

In `TradeRow.__str__` (currently line 82), change the literal `"SEASHELLS"` → `"XIRECS"`.

### 5. `runner.py` — no behavior change

Prosperity 4 Round 2 introduces an optional `Trader.bid()` method for the Market Access Fee auction. IMC documentation states this is ignored during test simulations and only used for final-round scoring. The runner already only invokes `Trader.run(state)`, so `bid()` is silently ignored by construction. Add a one-line comment near the trader invocation noting this is deliberate.

### 6. README rewrite

- Title: `IMC Prosperity 4 Backtester`.
- Update install/CLI snippets (`prosperity3bt` → `prosperity4bt`).
- Rewrite the "Data Files" section to list only rounds 1–3 and their actual products.
- Remove the long round-by-round history narrative (rounds 0, 4–8 no longer exist).
- Note that manual challenges and MAF scoring are out of scope.
- Keep "Order Matching", "Environment Variables" (with new names), and "Development" sections largely intact.
- Remove the existing PyPI and Build-Status badges. They point at `jmerle/imc-prosperity-3-backtester` and `prosperity3bt` on PyPI; neither applies to this fork/rename. Better to ship no badges than broken ones.

### 7. Observations code path

Leave `ObservationRow`, the observations reader block in `data.py`, and any downstream `state.observations` plumbing **in place unchanged**. The existing `if file is not None` guard makes the absence of `observations_*.csv` a clean no-op — `state.observations` will be an empty dict for all P4 rounds. When/if IMC introduces a P4 observation mechanic, the schema may differ from P3's (`sugarPrice`, `sunlightIndex`) and will need to be revisited then.

## What does NOT change

- `datamodel.py` — mirrors the IMC-provided datamodel that user traders import; must stay shape-compatible.
- Order matching logic, position-limit enforcement (cancel-all-on-breach), market-trade matching modes.
- Log output format (sandbox logs, activity logs, trades section).
- `parse_submission_logs.py`, `open.py`, `file_reader.py` — internal mechanics unaffected by rebrand beyond import paths.

## Verification

Smoke tests performed manually after implementation:

1. **Empty trader, all rounds:** Create a trader that returns `{}` from `run`. Run `prosperity4bt trader.py 1`, `2`, `3`. Expect clean exit code 0, PnL = 0 for each product, log file generated, no stack traces.
2. **Position limit trigger:** Trader that always tries to buy 1000 `ASH_COATED_OSMIUM` at a clearly-above-ask price. Expect position to climb to 80, then subsequent oversized orders to be cancelled (limit enforcement), no crash.
3. **Round 3 vouchers visible:** Trader that logs `state.order_depths.keys()` during Round 3. Expect all 10 `VEV_*` symbols plus `HYDROGEL_PACK` and `VELVETFRUIT_EXTRACT` to appear.
4. **Currency smoke:** Grep the emitted log file for `XIRECS` — present. Grep for `SEASHELLS` — absent.
5. **Env vars:** Trader that reads `os.environ["PROSPERITY4BT_ROUND"]` and logs it. Expect correct round number.

## Risks and open questions

- **Tutorial round data** (`EMERALDS`, `TOMATOES`) is not shipped. If the user wants to backtest against it later, they'll need to drop CSVs into `resources/round0/` and extend `LIMITS`. Not in scope here.
- **Future P4 rounds (4, 5, …)** will require additions to `LIMITS` and `resources/`. Not in scope.
- **Visualizer compatibility** is not tested. If the existing P3 visualizer URL-encodes the currency or product names in a way that breaks on P4, that's a downstream fix.
