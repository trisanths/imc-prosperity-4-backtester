"""
Prosperity 4 — Round 2
team420 | round2_v9.py

v9: Live-data-informed GPU sweep (500K+ combos, 7 phases).
    Built on v7 (best live=9,792). v8 regressed (9,627) because
    beta2/OBI made FV too reactive → more adverse IPR buys.

    Live bot analysis (7 submissions) revealed:
      IPR buys:  37-52% profitable (adversely selected)
      IPR sells: 96-100% profitable (always good)
      ACO: 80-97% profitable on buys (well-calibrated)

    Changes from v7 (all Pareto-safe on 3 QP scenarios):
      1. IPR microprice_w: 0.80 → 0.70 (less reactive FV → fewer adverse buys)
      2. IPR drift_accel=0.55: offset += (ret-prev_ret) * 0.55
         Adapts drift offset to price acceleration. NOT reactive like beta2.
      3. ACO obi_shift=0.025: tiny order book imbalance FV adjustment

    GPU BT: QP50=284,694 (+166), QP40=278,907 (+107), wins 3/3 days.
    Stacking confirmed: all 3 features independently and jointly beneficial.

    VALIDATED in exact Rust BT.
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
        # v9: tiny OBI shift (+59 QP40, stacks with other features)
        "obi_shift": 0.025,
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
        # v7:
        "microprice_w": 0.70,      # v9: 0.8 → 0.7 (less reactive, fewer adverse buys)
        "clear_agg": 1.0,
        "make_shift": -0.8,
        "av_buy_adj": -2,
        "av_sell_adj": -5,
        # v9: drift acceleration (adapts to trend speed changes)
        "drift_accel": 0.55,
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

        # v7: position-proportional clear aggression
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

        # v9: ACO OBI shift
        obi_shift = self.params.get("obi_shift", 0.0)
        fair = alpha * fair_market + (1 - alpha) * anchor
        if obi_shift != 0.0 and self.order_depth.buy_orders and self.order_depth.sell_orders:
            best_bid = max(self.order_depth.buy_orders.keys())
            best_ask = min(self.order_depth.sell_orders.keys())
            bid_vol = abs(self.order_depth.buy_orders.get(best_bid, 0))
            ask_vol = abs(self.order_depth.sell_orders.get(best_ask, 0))
            if bid_vol + ask_vol > 0:
                obi = (bid_vol - ask_vol) / (bid_vol + ask_vol)
                fair += obi_shift * obi
        return fair


class TrendingTrader(ProductTrader):
    product = Product.TRENDING_MM

    def take_orders(self, fair_value: float):
        """Override to support separate buy/sell adverse volume thresholds."""
        take_limit = self.params.get("take_position_limit", 0)
        if take_limit == 0:
            take_limit = self.limit

        take_width = self.params.get("take_width", 1)
        prevent_adverse = self.params.get("prevent_adverse", False)
        adv = self.params.get("adverse_volume", 0)

        # v7: separate buy/sell adverse volume thresholds
        buy_adv = max(1, adv + self.params.get("av_buy_adj", 0))
        sell_adv = max(1, adv + self.params.get("av_sell_adj", 0))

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
                # Use the filtered volumes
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

        last_price = self.state_data.get(f"{self.product}_last_price", None)
        if last_price is not None and last_price != 0:
            ret = (mmmid - last_price) / last_price
            pred_ret = ret * self.params.get("reversion_beta", 0)
            fair = mmmid + mmmid * pred_ret
        else:
            ret = 0.0
            fair = mmmid

        # v9: drift acceleration — adapts offset to trend speed changes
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

        return fair + offset


class Trader:
    def bid(self):
        # MAF value (v9, Rust BT): 1.25x book + QP=0.625 → +2,868/scoring-day.
        # Monte Carlo + sensitivity analysis across plausible field distributions:
        #   - bid=1 wins only if field is ~90% zero-bidders (fragile)
        #   - bid=500 wins AB + savvy-field (C) scenarios → ~85% cumulative prior
        #   - bid=1200+ is never optimal (pays too much for marginal coverage)
        # bid=500 is in the stable [350, 1199] EV plateau, +150 buffer above the
        # scenario-C median cliff. EV~2,013. See _maf_bid_mc.py + _maf_bid_sensitivity.py.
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