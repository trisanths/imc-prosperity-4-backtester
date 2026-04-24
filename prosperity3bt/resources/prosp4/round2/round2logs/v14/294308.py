"""
Prosperity 4 - Round 2
team420 | round2_v14.py

v14: LIVE PROBE strip-down. The probe submission (294161) revealed every
     IPR signal added in v7-v11 was HURTING live PnL by 300-500 per block.
     Smoking gun: signals caused trader to skew/clear away from the +0.1/tick
     drift instead of riding it max long. Stripping them lets pos_max hit 80.

     Probe deltas vs linear baseline (noise floor ~100):
       blk1 ipr_obi_OFF       +380
       blk2 ipr_flow_OFF      +425
       blk3 ipr_micro_OFF     +484
       blk4 ipr_drift_dep_OFF +347
       blk5 ipr_clear_v7      +302
       blk7 aco_micro_OFF     -131  (microprice helps, KEEP)
       blk6 aco_obi_OFF        -63  (obi helps tiny, KEEP)
       blk8 aco_de=9          +111  (at noise floor, REJECTED for v14)

     Changes vs v11 (IPR only, ACO unchanged):
       IPR obi_shift       0.30 -> 0.0
       IPR trade_flow_shift 2.0 -> 0.0
       IPR microprice_w    0.8  -> 0.0
       IPR drift_accel     0.05 -> 0.0
       IPR depth_weight    0.02 -> 0.0
       IPR clear_agg       3.5  -> 1.0

v11 (history): Structural alpha - market trade flow momentum on IPR.
    v10 confirmed at parametric ceiling: 100K MC combos across 22 dimensions
    found ZERO Pareto improvements. So v11 targets structural changes.

    GPU SWEEP RESULTS (50K Monte Carlo):
      ipr_flow_shift=21.0, ipr_flow_decay=0.81
      dQP40=+50, dQP50=+401, dQP60=+429 (Pareto across all 3 QP levels)
      ACO flow: no signal (all negative), disabled.

    STRUCTURAL CHANGES:
      1. Market trade flow momentum on IPR:
         Research: directional trade clusters predict continuation (t=10.95).
         Track recent market trades → EMA of directional flow → shift FV.
         GPU-optimized: shift=21.0, decay=0.81, norm_cap=8.0

      2. IPR warmup: DISABLED (hurt BT by -839)
      3. L2-aware adverse filter: DISABLED (hurt BT by -643)

    v10 GPU BT: QP50=284,730 QP40=279,042 QP60=290,736
    v11 GPU BT: QP50=285,130 QP40=279,097 QP60=291,170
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
        "disregard_edge": 0,
        "join_edge": 0,
        "default_edge": 7,
        "manage_position": True,
        "soft_position_limit": 80,
        "micro_alpha": 0.40,
        "reversion_beta": -1.00,
        "return_clip": 0.00054,
        # v7:
        "make_shift": 0.4,
        "microprice_w": 0.35,
        "clear_agg": 0.25,
        # v10: ACO OBI shift (plateau 0.004-0.018, center=0.006)
        "obi_shift": 0.006,
    },
    # NOTE v14: ACO default_edge widened 7 -> 9 below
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
        # v7:
        "microprice_w": 0.0,       # v14: STRIPPED (live probe blk3 +484)
        "clear_agg": 1.0,          # v14: v7 value (live probe blk5 +302)
        "make_shift": -0.8,
        "av_buy_adj": -2,
        "av_sell_adj": -5,
        # v10: NEW signals - all stripped per live probe evidence
        "obi_shift": 0.0,          # v14: STRIPPED (live probe blk1 +380)
        "drift_accel": 0.0,        # v14: STRIPPED (live probe blk4 +347)
        "depth_weight": 0.0,       # v14: STRIPPED (live probe blk4 +347)
        # v11: structural features
        "warmup_ticks": 0,
        "l2_absent_av_adj": 0,
        "trade_flow_shift": 0.0,   # v14: STRIPPED (live probe blk2 +425)
        "trade_flow_decay": 0.81,
    },
}

LIMITS = {
    Product.FIXED_MM: 80,
    Product.TRENDING_MM: 80,
}


class ProductTrader:
    """
    Base class for trading a single product.
    Implements the standard Take -> Clear -> Make pipeline.
    """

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

        # v7+: position-proportional clear aggression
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

        # Apply make_shift for make orders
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

        # v7: Microprice shift — volume-weighted fair value
        microprice_w = self.params.get("microprice_w", 0.0)
        if microprice_w > 0.0:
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

        # v10: ACO OBI shift
        fair = alpha * fair_market + (1 - alpha) * anchor
        obi_shift = self.params.get("obi_shift", 0.0)
        if obi_shift != 0.0 and self.order_depth.buy_orders and self.order_depth.sell_orders:
            bid_vol = abs(self.order_depth.buy_orders.get(best_bid, 0))
            ask_vol = abs(self.order_depth.sell_orders.get(best_ask, 0))
            if bid_vol + ask_vol > 0:
                obi = (bid_vol - ask_vol) / (bid_vol + ask_vol)
                fair += obi_shift * obi
        return fair


class TrendingTrader(ProductTrader):
    product = Product.TRENDING_MM

    def take_orders(self, fair_value: float):
        """Override to support separate buy/sell adverse volume thresholds,
        warmup period, and L2-aware adverse filtering."""
        take_limit = self.params.get("take_position_limit", 0)
        if take_limit == 0:
            take_limit = self.limit

        take_width = self.params.get("take_width", 1)
        prevent_adverse = self.params.get("prevent_adverse", False)
        adv = self.params.get("adverse_volume", 0)

        # v11: warmup — skip take orders for first N ticks
        warmup = self.params.get("warmup_ticks", 0)
        if warmup > 0:
            tick_count = self.state_data.get("ipr_tick_count", 0)
            self.state_data["ipr_tick_count"] = tick_count + 1
            if tick_count < warmup:
                return  # skip takes, still make + clear

        # v7: separate buy/sell adverse volume thresholds
        buy_adv = max(1, adv + self.params.get("av_buy_adj", 0))
        sell_adv = max(1, adv + self.params.get("av_sell_adj", 0))

        # v11: L2-aware adverse filter — tighten when no L2 (high vol regime)
        l2_adj = self.params.get("l2_absent_av_adj", 0)
        if l2_adj != 0:
            n_ask_levels = len(self.order_depth.sell_orders)
            n_bid_levels = len(self.order_depth.buy_orders)
            if n_ask_levels < 2 or n_bid_levels < 2:
                buy_adv = max(1, buy_adv + l2_adj)

        buy_threshold = fair_value - take_width
        sell_threshold = fair_value + take_width

        # Buy from asks (use buy_adv)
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

        # Sell into bids (use sell_adv)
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

            # v7: Microprice shift using filtered levels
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

            # v10: L2 depth-weighted midpoint blend
            depth_w = self.params.get("depth_weight", 0.0)
            if depth_w != 0.0:
                # Get L2 levels (second-best filtered levels)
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

        # v10: drift acceleration (tiny: 0.05, plateau 0.01-0.14)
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

        # Apply drift acceleration
        if drift_accel != 0.0 and prev_ret != 0.0:
            accel = ret - prev_ret
            offset += accel * drift_accel

        # v10: IPR OBI shift (dominant signal: +85 QP50 alone)
        obi_shift = self.params.get("obi_shift", 0.0)
        if obi_shift != 0.0 and self.order_depth.buy_orders and self.order_depth.sell_orders:
            bid_vol = abs(self.order_depth.buy_orders.get(best_bid, 0))
            ask_vol = abs(self.order_depth.sell_orders.get(best_ask, 0))
            if bid_vol + ask_vol > 0:
                obi = (bid_vol - ask_vol) / (bid_vol + ask_vol)
                fair += obi_shift * obi

        # v11: Market trade flow momentum
        # Track recent market trades to detect directional flow
        trade_flow_shift = self.params.get("trade_flow_shift", 0.0)
        if trade_flow_shift != 0.0:
            decay = self.params.get("trade_flow_decay", 0.8)
            flow_ema = self.state_data.get("ipr_flow_ema", 0.0)
            market_trades = self.state.market_trades.get(self.product, [])
            if market_trades:
                tick_flow = 0
                for trade in market_trades:
                    # Buyer-initiated (at ask) = positive, seller-initiated (at bid) = negative
                    # Heuristic: if trade price >= mid, it was a buy; else sell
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
            # Normalize to [-1, 1] range (clamp EMA at ±8, matching GPU kernel)
            max_flow = 8.0
            norm_flow = max(-1.0, min(1.0, flow_ema / max_flow))
            fair += trade_flow_shift * norm_flow

        return fair + offset


class Trader:
    def bid(self):
        return 500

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