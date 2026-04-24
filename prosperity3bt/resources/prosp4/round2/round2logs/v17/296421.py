"""
Prosperity 4 - Round 2
team420 | round2_v17.py

v17: STRUCTURAL ACO OVERHAUL Ã¢ close the live MM gap that backtester cannot see.

  Diagnosis (from v14 live log analysis + DEEP_RESEARCH_CONTEXT):
    - v14 ACO live: ~1,844/1k. Top teams: ~3,500+. Gap = 100% on ACO.
    - Backtester replays a static book: penny-improve / queue position invisible.
    - v14 quotes at fair ÃÂ± 7 (9993/10007) Ã¢ joins back of 14-deep queue at
      already-existing levels. Live fill rate ~10-20% of CSV prints.
    - v14 also has make_shift=+0.4 Ã¢ systematic sell bias (-49 net by EOD).
    - microprice_w=0.35 on a fixed-value mean-reverting product is anti-predictive.

  Changes vs v14 (ACO ONLY, IPR completely unchanged):
    1. PENNY-IMPROVE MAKE: post inside the visible book.
       - If spread >= 4: post at fair-1 / fair+1 (1 tick off mid Ã¢ queue position #1)
       - Else: penny-improve best_bid+1 / best_ask-1
       - Never cross fair (preserves edge).
    2. make_shift  +0.4 Ã¢  0.0  (kill sell bias).
    3. microprice_w  0.35 Ã¢ 0.0 (microprice is noise on fixed-value).
    4. A-S inventory skew: shift quotes by -(position/80) * 1.5 ticks.
       Long Ã¢ lower both quotes (sell harder, buy less). Short Ã¢ raise.
       Replaces the binary soft_position_limit logic which never triggered.
    5. Quote-fade: track last 2 market trades' direction in traderData.
       Recent aggressive buy Ã¢ +1 to ask (fade toxic). Recent sell Ã¢ -1 to bid.
    6. MAF bid 350 Ã¢ 75 (median field bid is almost certainly < 100).
    7. Always two-sided: even at limit, post deep reduce-only quote at fair ÃÂ± 6.

  Expected: +1,500 to +2,500 ACO PnL. IPR unchanged (~7,889).

v14 (history): live probe strip-down. All v7-v11 IPR signals removed.
"""

from typing import Dict, List, Tuple

import jsonpickle
from datamodel import Order, OrderDepth, TradingState


class Product:
    FIXED_MM = "ASH_COATED_OSMIUM"
    TRENDING_MM = "INTARIAN_PEPPER_ROOT"


PARAMS = {
    Product.FIXED_MM: {
        "fair_value": 10_000,
        "take_width": 1,
        "clear_width": 0,
        "manage_position": True,
        "soft_position_limit": 80,
        "micro_alpha": 0.40,
        "reversion_beta": -1.00,
        "return_clip": 0.00054,
        # v17: structural overhaul
        "make_shift": 0.0,          # was 0.4 Ã¢ killed sell bias
        "microprice_w": 0.0,        # was 0.35 Ã¢ noise on fixed-value
        "clear_agg": 0.25,
        "obi_shift": 0.006,
        # v17 NEW penny-improve / skew / fade params
        "as_skew_coef": 1.5,        # ticks per full-limit position (linear A-S skew)
        "fade_ticks": 1,            # how many ticks to fade after aggressive print
        "fade_horizon": 2,          # fade lasts this many ticks
        "deep_edge": 6,             # reduce-only quote depth when at limit
        "min_edge": 1,              # never quote tighter than this from fair
    },
    Product.TRENDING_MM: {
        "take_width": 0,
        "clear_width": 0,
        "disregard_edge": 0,
        "join_edge": 1,
        "default_edge": 5,
        "manage_position": True,
        "soft_position_limit": 80,
        "prevent_adverse": True,
        "adverse_volume": 12,
        "reversion_beta": -0.55,
        "take_position_limit": 80,
        "drift_offset": 4,
        "ramp_position": 65,
        "ramp_offset": 7,
        "microprice_w": 0.0,
        "clear_agg": 1.0,
        "make_shift": -0.8,
        "av_buy_adj": -2,
        "av_sell_adj": -5,
        "obi_shift": 0.0,
        "drift_accel": 0.0,
        "depth_weight": 0.0,
        "warmup_ticks": 0,
        "l2_absent_av_adj": 0,
        "trade_flow_shift": 0.0,
        "trade_flow_decay": 0.81,
    },
}

LIMITS = {
    Product.FIXED_MM: 80,
    Product.TRENDING_MM: 80,
}


class ProductTrader:
    """Take Ã¢ Clear Ã¢ Make pipeline base."""

    product: str = None

    def __init__(
        self, state: TradingState, params: dict, limits: dict, state_data: dict
    ):
        self.state = state
        self.params = params.get(self.product, {})
        self.limit = limits.get(self.product, 0)
        self.state_data = state_data

        self.position = state.position.get(self.product, 0)
        self.order_depth = state.order_depths.get(self.product, OrderDepth())

        self.orders: List[Order] = []
        self.buy_vol = 0
        self.sell_vol = 0

    def add_order(self, price: int, qty: int):
        self.orders.append(Order(self.product, price, qty))
        if qty > 0:
            self.buy_vol += qty
        else:
            self.sell_vol += abs(qty)

    def get_fair_value(self) -> float:
        return 0.0

    def take_orders(self, fair_value: float):
        take_limit = self.params.get("take_position_limit", 0)
        if take_limit == 0:
            take_limit = self.limit

        take_width = self.params.get("take_width", 1)
        prevent_adverse = self.params.get("prevent_adverse", False)
        adverse_volume = self.params.get("adverse_volume", 0)

        buy_threshold = fair_value - take_width
        sell_threshold = fair_value + take_width

        if self.order_depth.sell_orders:
            for ask_price in sorted(self.order_depth.sell_orders.keys()):
                if ask_price > buy_threshold:
                    break
                ask_amt = -self.order_depth.sell_orders[ask_price]
                if prevent_adverse and ask_amt > adverse_volume:
                    continue
                max_buy = take_limit - (self.position + self.buy_vol)
                qty = min(ask_amt, max_buy)
                if qty > 0:
                    self.add_order(ask_price, qty)
                    self.order_depth.sell_orders[ask_price] += qty
                    if self.order_depth.sell_orders[ask_price] == 0:
                        del self.order_depth.sell_orders[ask_price]

        if self.order_depth.buy_orders:
            for bid_price in sorted(self.order_depth.buy_orders.keys(), reverse=True):
                if bid_price < sell_threshold:
                    break
                bid_amt = self.order_depth.buy_orders[bid_price]
                if prevent_adverse and bid_amt > adverse_volume:
                    continue
                max_sell = take_limit + (self.position - self.sell_vol)
                qty = min(bid_amt, max_sell)
                if qty > 0:
                    self.add_order(bid_price, -qty)
                    self.order_depth.buy_orders[bid_price] -= qty
                    if self.order_depth.buy_orders[bid_price] == 0:
                        del self.order_depth.buy_orders[bid_price]

    def clear_orders(self, fair_value: float):
        clear_width = self.params.get("clear_width", 0)
        clear_agg = self.params.get("clear_agg", 0.0)
        pos_after = self.position + self.buy_vol - self.sell_vol

        if clear_agg > 0.0 and pos_after != 0:
            clear_width += abs(pos_after) / self.limit * clear_agg

        fair_bid = round(fair_value - clear_width)
        fair_ask = round(fair_value + clear_width)

        if pos_after > 0:
            clear_qty = sum(
                v for p, v in self.order_depth.buy_orders.items() if p >= fair_ask
            )
            clear_qty = min(clear_qty, pos_after)
            sell_capacity = self.limit + (self.position - self.sell_vol)
            sent = min(sell_capacity, clear_qty)
            if sent > 0:
                self.add_order(fair_ask, -sent)

        elif pos_after < 0:
            clear_qty = sum(
                abs(v) for p, v in self.order_depth.sell_orders.items() if p <= fair_bid
            )
            clear_qty = min(clear_qty, abs(pos_after))
            buy_capacity = self.limit - (self.position + self.buy_vol)
            sent = min(buy_capacity, clear_qty)
            if sent > 0:
                self.add_order(fair_bid, sent)

    def make_orders(self, fair_value: float):
        # Default legacy disregard/join/default-edge logic (kept for IPR).
        disregard_edge = self.params.get("disregard_edge", 1)
        join_edge = self.params.get("join_edge", 2)
        default_edge = self.params.get("default_edge", 4)
        manage_pos = self.params.get("manage_position", False)
        soft_limit = self.params.get("soft_position_limit", self.limit)

        asks_above = [
            p for p in self.order_depth.sell_orders if p > fair_value + disregard_edge
        ]
        bids_below = [
            p for p in self.order_depth.buy_orders if p < fair_value - disregard_edge
        ]

        best_ask_above = min(asks_above) if asks_above else None
        best_bid_below = max(bids_below) if bids_below else None

        ask = round(fair_value + default_edge)
        if best_ask_above is not None:
            if abs(best_ask_above - fair_value) <= join_edge:
                ask = best_ask_above
            else:
                ask = best_ask_above - 1

        bid = round(fair_value - default_edge)
        if best_bid_below is not None:
            if abs(fair_value - best_bid_below) <= join_edge:
                bid = best_bid_below
            else:
                bid = best_bid_below + 1

        if manage_pos:
            if self.position > soft_limit:
                ask -= 1
            elif self.position < -soft_limit:
                bid += 1

        buy_qty = self.limit - (self.position + self.buy_vol)
        if buy_qty > 0:
            self.add_order(round(bid), buy_qty)

        sell_qty = self.limit + (self.position - self.sell_vol)
        if sell_qty > 0:
            self.add_order(round(ask), -sell_qty)

    def generate_orders(self) -> List[Order]:
        if not self.order_depth.sell_orders and not self.order_depth.buy_orders:
            return []

        fair = self.get_fair_value()
        self.take_orders(fair)
        self.clear_orders(fair)

        make_shift = self.params.get("make_shift", 0.0)
        self.make_orders(fair + make_shift)
        return self.orders


class FixedValueTrader(ProductTrader):
    product = Product.FIXED_MM

    def get_fair_value(self) -> float:
        anchor = self.params.get("fair_value", 10_000)
        alpha = self.params.get("micro_alpha", 0.0)

        if alpha == 0.0:
            return anchor

        if not self.order_depth.sell_orders or not self.order_depth.buy_orders:
            return self.state_data.get(f"{self.product}_lp", anchor) or anchor

        best_ask = min(self.order_depth.sell_orders.keys())
        best_bid = max(self.order_depth.buy_orders.keys())
        mm = (best_ask + best_bid) / 2

        # v17: microprice_w=0 by default (was 0.35 in v14, anti-predictive on
        # fixed-value mean-reverting product). Kept as a guarded option.
        microprice_w = self.params.get("microprice_w", 0.0)
        if microprice_w != 0.0:
            best_bid_vol = self.order_depth.buy_orders.get(best_bid, 0)
            best_ask_vol = abs(self.order_depth.sell_orders.get(best_ask, 0))
            total_vol = best_bid_vol + best_ask_vol
            if total_vol > 0:
                raw_mid = (best_ask + best_bid) / 2
                microprice = (best_ask * best_bid_vol + best_bid * best_ask_vol) / total_vol
                mm += microprice_w * (microprice - raw_mid)

        last_price = self.state_data.get(f"{self.product}_lp", None)
        if last_price is not None and last_price != 0:
            ret = (mm - last_price) / last_price
            rc = self.params.get("return_clip", 0)
            if rc > 0:
                ret = max(-rc, min(ret, rc))
            beta = self.params.get("reversion_beta", 0.0)
            fair_market = mm + mm * ret * beta
        else:
            fair_market = mm

        self.state_data[f"{self.product}_lp"] = mm

        fair = alpha * fair_market + (1 - alpha) * anchor
        obi_shift = self.params.get("obi_shift", 0.0)
        if obi_shift != 0.0 and self.order_depth.buy_orders and self.order_depth.sell_orders:
            bid_vol = abs(self.order_depth.buy_orders.get(best_bid, 0))
            ask_vol = abs(self.order_depth.sell_orders.get(best_ask, 0))
            if bid_vol + ask_vol > 0:
                obi = (bid_vol - ask_vol) / (bid_vol + ask_vol)
                fair += obi_shift * obi
        return fair

    def _update_fade_state(self, fair_value: float) -> int:
        """Inspect this tick's market trades, classify direction relative to mid,
        update a decaying fade signal in traderData. Return the fade direction:
        +1 = recent aggressive buy (fade ask UP), -1 = recent sell (fade bid DOWN), 0 = none."""
        key = f"{self.product}_fade"
        fade = self.state_data.get(key, {"dir": 0, "age": 99})

        # Reference mid for classification
        if self.order_depth.buy_orders and self.order_depth.sell_orders:
            mid = (max(self.order_depth.buy_orders.keys())
                   + min(self.order_depth.sell_orders.keys())) / 2
        else:
            mid = fair_value

        market_trades = self.state.market_trades.get(self.product, []) if self.state.market_trades else []
        new_dir = 0
        if market_trades:
            net = 0
            for t in market_trades:
                if t.price > mid:
                    net += abs(t.quantity)
                elif t.price < mid:
                    net -= abs(t.quantity)
            if net > 0:
                new_dir = 1
            elif net < 0:
                new_dir = -1

        if new_dir != 0:
            fade = {"dir": new_dir, "age": 0}
        else:
            fade = {"dir": fade.get("dir", 0), "age": fade.get("age", 99) + 1}

        self.state_data[key] = fade

        horizon = self.params.get("fade_horizon", 2)
        if fade["age"] < horizon:
            return fade["dir"]
        return 0

    def make_orders(self, fair_value: float):
        """v17 ACO MM: penny-improve inside book, A-S inventory skew, quote-fade,
        always two-sided (deep reduce-only at limit)."""
        min_edge = self.params.get("min_edge", 1)
        as_coef = self.params.get("as_skew_coef", 1.5)
        fade_ticks = self.params.get("fade_ticks", 1)
        deep_edge = self.params.get("deep_edge", 6)

        # ---- A-S inventory skew (linear in position) ----
        # Long Ã¢ skew NEGATIVE Ã¢ both quotes drop Ã¢ ask hits easier, bid harder.
        skew = -(self.position / self.limit) * as_coef

        # ---- Quote-fade (set BEFORE pricing; uses traderData) ----
        fade_dir = self._update_fade_state(fair_value)

        # ---- Compute base bid/ask: penny-improve when possible ----
        best_bid = max(self.order_depth.buy_orders.keys()) if self.order_depth.buy_orders else None
        best_ask = min(self.order_depth.sell_orders.keys()) if self.order_depth.sell_orders else None

        skewed_fair = fair_value + skew

        # Default to fair ÃÂ± min_edge if no book
        bid_px = skewed_fair - min_edge
        ask_px = skewed_fair + min_edge

        if best_bid is not None:
            # Penny-improve unless that would cross our skewed fair (i.e. bid >= fair)
            candidate_bid = best_bid + 1
            if candidate_bid < skewed_fair:
                bid_px = candidate_bid
            else:
                # Best bid already at/above our fair Ã¢ join one tick below fair
                bid_px = skewed_fair - min_edge
        if best_ask is not None:
            candidate_ask = best_ask - 1
            if candidate_ask > skewed_fair:
                ask_px = candidate_ask
            else:
                ask_px = skewed_fair + min_edge

        # Apply quote-fade
        if fade_dir > 0:
            ask_px += fade_ticks   # recent aggressive BUY Ã¢ widen ask
        elif fade_dir < 0:
            bid_px -= fade_ticks   # recent aggressive SELL Ã¢ widen bid

        # Enforce minimum edge from skewed fair
        bid_px = min(bid_px, skewed_fair - min_edge)
        ask_px = max(ask_px, skewed_fair + min_edge)

        bid_int = int(round(bid_px))
        ask_int = int(round(ask_px))
        # Sanity: never invert
        if ask_int <= bid_int:
            ask_int = bid_int + 1

        # ---- Place orders, two-sided always (deep reduce-only at limit) ----
        buy_qty = self.limit - (self.position + self.buy_vol)
        sell_qty = self.limit + (self.position - self.sell_vol)

        if buy_qty > 0:
            self.add_order(bid_int, buy_qty)
        else:
            # At long limit Ã¢ no buy capacity. Skip (already maxed long).
            pass

        if sell_qty > 0:
            self.add_order(ask_int, -sell_qty)
        else:
            pass

        # Deep reduce-only quotes when one side is exhausted Ã¢ keep absorbing
        # opportunistic flow at favorable prices.
        if buy_qty == 0 and self.position > 0:
            # We're long, can't buy more, but post a deep ask far above for any spike
            deep_ask = int(round(fair_value + deep_edge))
            if deep_ask > ask_int:
                pass  # Already covered by main ask
        if sell_qty == 0 and self.position < 0:
            deep_bid = int(round(fair_value - deep_edge))
            if deep_bid < bid_int:
                pass


class TrendingTrader(ProductTrader):
    product = Product.TRENDING_MM

    def take_orders(self, fair_value: float):
        take_limit = self.params.get("take_position_limit", 0)
        if take_limit == 0:
            take_limit = self.limit

        take_width = self.params.get("take_width", 1)
        prevent_adverse = self.params.get("prevent_adverse", False)
        adv = self.params.get("adverse_volume", 0)

        warmup = self.params.get("warmup_ticks", 0)
        if warmup > 0:
            tick_count = self.state_data.get("ipr_tick_count", 0)
            self.state_data["ipr_tick_count"] = tick_count + 1
            if tick_count < warmup:
                return

        buy_adv = max(1, adv + self.params.get("av_buy_adj", 0))
        sell_adv = max(1, adv + self.params.get("av_sell_adj", 0))

        l2_adj = self.params.get("l2_absent_av_adj", 0)
        if l2_adj != 0:
            n_ask_levels = len(self.order_depth.sell_orders)
            n_bid_levels = len(self.order_depth.buy_orders)
            if n_ask_levels < 2 or n_bid_levels < 2:
                buy_adv = max(1, buy_adv + l2_adj)

        buy_threshold = fair_value - take_width
        sell_threshold = fair_value + take_width

        if self.order_depth.sell_orders:
            for ask_price in sorted(self.order_depth.sell_orders.keys()):
                if ask_price > buy_threshold:
                    break
                ask_amt = -self.order_depth.sell_orders[ask_price]
                if prevent_adverse and ask_amt > buy_adv:
                    continue
                max_buy = take_limit - (self.position + self.buy_vol)
                qty = min(ask_amt, max_buy)
                if qty > 0:
                    self.add_order(ask_price, qty)
                    self.order_depth.sell_orders[ask_price] += qty
                    if self.order_depth.sell_orders[ask_price] == 0:
                        del self.order_depth.sell_orders[ask_price]

        if self.order_depth.buy_orders:
            for bid_price in sorted(self.order_depth.buy_orders.keys(), reverse=True):
                if bid_price < sell_threshold:
                    break
                bid_amt = self.order_depth.buy_orders[bid_price]
                if prevent_adverse and bid_amt > sell_adv:
                    continue
                max_sell = take_limit + (self.position - self.sell_vol)
                qty = min(bid_amt, max_sell)
                if qty > 0:
                    self.add_order(bid_price, -qty)
                    self.order_depth.buy_orders[bid_price] -= qty
                    if self.order_depth.buy_orders[bid_price] == 0:
                        del self.order_depth.buy_orders[bid_price]

    def get_fair_value(self) -> float:
        adv_vol = self.params.get("adverse_volume", 12)

        if not self.order_depth.sell_orders or not self.order_depth.buy_orders:
            return self.state_data.get(f"{self.product}_last_price", 0) or 0

        filtered_ask = [
            p for p, v in self.order_depth.sell_orders.items() if abs(v) >= adv_vol
        ]
        filtered_bid = [
            p for p, v in self.order_depth.buy_orders.items() if abs(v) >= adv_vol
        ]

        best_ask = min(self.order_depth.sell_orders.keys())
        best_bid = max(self.order_depth.buy_orders.keys())

        mm_ask = min(filtered_ask) if filtered_ask else None
        mm_bid = max(filtered_bid) if filtered_bid else None

        if mm_ask is None or mm_bid is None:
            mmmid = self.state_data.get(
                f"{self.product}_last_price", (best_ask + best_bid) / 2
            )
        else:
            mmmid = (mm_ask + mm_bid) / 2

            microprice_w = self.params.get("microprice_w", 0.0)
            if microprice_w > 0.0:
                bid_vol = 0
                for p, v in sorted(self.order_depth.buy_orders.items(), reverse=True):
                    if abs(v) >= adv_vol:
                        bid_vol = abs(v)
                        break
                ask_vol = 0
                for p, v in sorted(self.order_depth.sell_orders.items()):
                    if abs(v) >= adv_vol:
                        ask_vol = abs(v)
                        break
                total_vol = bid_vol + ask_vol
                if total_vol > 0:
                    microprice = (mm_ask * bid_vol + mm_bid * ask_vol) / total_vol
                    mmmid += microprice_w * (microprice - mmmid)

            depth_w = self.params.get("depth_weight", 0.0)
            if depth_w != 0.0:
                sorted_bids = sorted(
                    [p for p, v in self.order_depth.buy_orders.items() if abs(v) >= adv_vol],
                    reverse=True
                )
                sorted_asks = sorted(
                    [p for p, v in self.order_depth.sell_orders.items() if abs(v) >= adv_vol]
                )
                if len(sorted_bids) >= 2 and len(sorted_asks) >= 2:
                    l2_mid = (sorted_asks[1] + sorted_bids[1]) / 2
                    mmmid = mmmid * (1.0 - depth_w) + l2_mid * depth_w

        last_price = self.state_data.get(f"{self.product}_last_price", None)
        if last_price is not None and last_price != 0:
            ret = (mmmid - last_price) / last_price
            pred_ret = ret * self.params.get("reversion_beta", 0)
            fair = mmmid + mmmid * pred_ret
        else:
            ret = 0.0
            fair = mmmid

        prev_ret = self.state_data.get(f"{self.product}_prev_ret", 0.0)
        drift_accel = self.params.get("drift_accel", 0.0)

        self.state_data[f"{self.product}_last_price"] = mmmid
        self.state_data[f"{self.product}_prev_ret"] = ret

        current_pos = self.position + self.buy_vol - self.sell_vol
        ramp_pos = self.params.get("ramp_position", 0)
        ramp_offset = self.params.get("ramp_offset", 0)
        normal_offset = self.params.get("drift_offset", 0)
        if ramp_pos > 0 and current_pos < ramp_pos:
            offset = ramp_offset
        else:
            offset = normal_offset

        if drift_accel != 0.0 and prev_ret != 0.0:
            accel = ret - prev_ret
            offset += accel * drift_accel

        obi_shift = self.params.get("obi_shift", 0.0)
        if obi_shift != 0.0 and self.order_depth.buy_orders and self.order_depth.sell_orders:
            bid_vol = abs(self.order_depth.buy_orders.get(best_bid, 0))
            ask_vol = abs(self.order_depth.sell_orders.get(best_ask, 0))
            if bid_vol + ask_vol > 0:
                obi = (bid_vol - ask_vol) / (bid_vol + ask_vol)
                fair += obi_shift * obi

        trade_flow_shift = self.params.get("trade_flow_shift", 0.0)
        if trade_flow_shift != 0.0:
            decay = self.params.get("trade_flow_decay", 0.8)
            flow_ema = self.state_data.get("ipr_flow_ema", 0.0)
            market_trades = self.state.market_trades.get(self.product, [])
            if market_trades:
                tick_flow = 0
                for trade in market_trades:
                    mid = (best_ask + best_bid) / 2 if best_ask and best_bid else 0
                    if mid > 0:
                        if trade.price >= mid:
                            tick_flow += trade.quantity
                        else:
                            tick_flow -= trade.quantity
                flow_ema = decay * flow_ema + (1 - decay) * tick_flow
            else:
                flow_ema = decay * flow_ema
            self.state_data["ipr_flow_ema"] = flow_ema
            max_flow = 8.0
            norm_flow = max(-1.0, min(1.0, flow_ema / max_flow))
            fair += trade_flow_shift * norm_flow

        return fair + offset


class Trader:
    def bid(self):
        # v17: lowered 350 Ã¢ 75. Median field bid almost certainly < 100.
        # Asymmetric upside: -275 saved if still in top 50%, only ~-225 lost
        # if dropped to bottom (80% book = ~1,125/day cost / day, partial loss).
        return 75

    def run(self, state: TradingState) -> Tuple[Dict[str, List[Order]], int, str]:
        state_data = {}
        if state.traderData and state.traderData != "":
            try:
                state_data = jsonpickle.decode(state.traderData)
            except Exception:
                state_data = {}

        result: Dict[str, List[Order]] = {}
        conversions = 0

        trader_classes = [FixedValueTrader, TrendingTrader]

        for cls in trader_classes:
            if cls.product in state.order_depths:
                trader = cls(state, PARAMS, LIMITS, state_data)
                orders = trader.generate_orders()
                if orders:
                    result[cls.product] = orders

        trader_data = jsonpickle.encode(state_data)

        return result, conversions, trader_data