# IMC Prosperity 4 Backtester

A backtester for [IMC Prosperity 4](https://prosperity.imc.com/) algorithms, forked from [jmerle's Prosperity 3 backtester](https://github.com/jmerle/imc-prosperity-3-backtester) to fit IMC Prosperity 4, and has added some convenient features that I personally use. The output format closely matches the official submission environment so it remains compatible with existing visualizer tooling.

## Usage

```sh
# Install with uv (see Development below) or pip
$ pip install -U prosperity4bt

# Backtest an algorithm on all days of round 1
$ prosperity4bt <path to algorithm file> 1
```

More examples:
```sh
# Backtest a single day
$ prosperity4bt example/starter.py 1-0

# Multiple explicit days
$ prosperity4bt example/starter.py 1--1 1-0

# All days from rounds 1, 2, 3
$ prosperity4bt example/starter.py 1 2 3

# Merge PnL across days
$ prosperity4bt example/starter.py 1 --merge-pnl

# Open output in the visualizer
$ prosperity4bt example/starter.py 1 --vis

# Custom output path
$ prosperity4bt example/starter.py 1 --out example.log

# Skip output log
$ prosperity4bt example/starter.py 1 --no-out

# Custom data directory (structure must mirror prosperity4bt/resources)
$ prosperity4bt example/starter.py 1 --data prosperity4bt/resources

# Stream trader stdout live
$ prosperity4bt example/starter.py 1 --print
```

### Batch runner

Run many algorithms in parallel and persist results to SQLite:
```sh
# Discover every .py in algos/, backtest each across round 1, write to backtests/runs.db
$ prosperity4bt-batch algos/ 1 --workers 4 --label "nightly"
```

### Streamlit UI

Browse batch history, per-algo PnL charts, and logs:
```sh
$ prosperity4bt-ui
```

## Order Matching

Orders from `Trader.run` at a given timestamp are first matched against the order depths at that timestamp. If an order cannot be fully filled, the backtester then matches it against market trades at that timestamp, treating each trade as a counterparty willing to take the other side at the order's price. Market trades are matched at the price of your orders.

Configurable via `--match-trades`:
- `--match-trades all` (default): match market trades at prices equal to or worse than your quotes.
- `--match-trades worse`: match only trades at prices strictly worse than your quotes.
- `--match-trades none`: do not match market trades at all.

Position limits are enforced before matching. If your aggregate resting orders for a product would breach the limit, every order for that product is cancelled for that timestamp.

## Data Files

Prosperity 4 data is bundled for rounds 1–3:
- **Round 1:** `ASH_COATED_OSMIUM`, `INTARIAN_PEPPER_ROOT` (days -2, -1, 0).
- **Round 2:** same products as round 1, different days (-1, 0, 1). The Market Access Fee auction is out of scope for simulation.
- **Round 3:** `HYDROGEL_PACK`, `VELVETFRUIT_EXTRACT`, and ten voucher strikes `VEV_{4000,4500,5000,5100,5200,5300,5400,5500,6000,6500}`.

Manual-trading challenges (opening auctions, Bio-Pod bidding) and Market Access Fee scoring are out of scope. Conversions/observations are not supplied for Prosperity 4.

## Environment Variables

During backtests, `PROSPERITY4BT_ROUND` and `PROSPERITY4BT_DAY` are set so the trader can read the current round and day. These are not set in the official submission environment — don't require them in submitted code.

## Development

1. Install [uv](https://docs.astral.sh/uv/).
2. Clone the repository.
3. `uv venv` and activate.
4. `uv sync`.
5. Changes take effect immediately inside the venv.
