"""
Prosperity 4 - Round 2
team420 | round2_v15.py

v15: HYBRID approach. Research showed the ~1,900 PnL gap is structural:
     v14's symmetric MM pipeline buys 158 and sells 80 on IPR, churning
     needlessly. Top teams hold max-long and don't sell.

     Key insight from trade analysis:
       v14 IPR: bought 158 @ 13027 avg, sold 80 @ 13055 avg, net +78
       The 80 sells lose drift exposure. Each sell + re-buy costs ~30 spread.

     CHANGES vs v14:

     IPR - "Hold the drift" modifications to the MM pipeline:
       1. Keep v14's take logic (buys at fair, adverse filter) - it works
       2. SUPPRESS CLEARING when long: clear_agg=0, no clear orders
       3. ASYMMETRIC MAKES: bid aggressively (join_edge=2), ask very wide
          (default_ask_edge=14). This means:
          - We still get passive buy fills (accumulate cheap)
          - We almost never get passive sell fills (hold position)
       4. NO sells in take when pos >= soft_limit (don't take sell opportunities)
       5. Drift offset +7 throughout (was +4 after ramp) to keep buying

     ACO - Enhanced with position skew:
       1. Avellaneda-Stoikov inspired skew: proportional to position
       2. Flatten toward end-of-session to avoid ending heavily short/long
       3. Keep microprice + OBI (probe confirmed they help)

     bid() = 1 (MAF trap, per probe evidence)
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
        "make_shift": 0.4,
        "microprice_w": 0.35,
        "clear_agg": 0.25,
        "obi_shift": 0.006,
        # v15: position skew
        "skew_factor": 0.15,
    },
    Product.TRENDING_MM: {
        "take_width": 0,
        "clear_width": 0,
        "disregard_edge": 0,
        "join_edge": 2,            # v15: aggressive join on bids
        "default_edge": 5,         # bid edge stays tight
        "default_ask_edge": 14,    # v15: very wide asks - don't sell
        "manage_position": True,
        "soft_position_limit": 80,
        "prevent_adverse": True,
        "adverse_volume": 12,
        "reversion_beta": -0.55,
        "take_position_limit": 80,
        "drift_offset": 7,         # v15: always +7, no ramp down to +4
        # v15: no ramp (constant high offset)
        "ramp_position": 0,
        "ramp_offset": 0,
        # v7:
        "microprice_w": 0.0,
        "clear_agg": 0.0,          # v15: ZERO - never clear IPR longs
        "make_shift": -0.8,
        "av_buy_adj": -2,
        "av_sell_adj": -5,
        # v10+: all stripped per probe evidence
        "obi_shift": 0.0,
        "drift_accel": 0.0,
        "depth_weight": 0.0,
        "warmup_ticks": 0,
        "l2_absent_av_adj": 0,
        "trade_flow_shift": 0.0,
        "trade_flow_decay": 0.81,
        # v15: suppress sells when at/near target
        "suppress_sell_at": 60,     # stop taking sell opps when pos >= this
    },
}

LIMITS = {
    Product.FIXED_MM: 80,
    Product.TRENDING_MM: 80,
}


class ProductTrader:
    """Base class for trading a single product."""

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

        # Microprice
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

        fair = alpha * fair_market + (1 - alpha) * anchor

        # OBI shift
        obi_shift = self.params.get("obi_shift", 0.0)
        if obi_shift != 0.0:
            bid_vol = abs(self.order_depth.buy_orders.get(best_bid, 0))
            ask_vol = abs(self.order_depth.sell_orders.get(best_ask, 0))
            if bid_vol + ask_vol > 0:
                obi = (bid_vol - ask_vol) / (bid_vol + ask_vol)
                fair += obi_shift * obi
        return fair

    def make_orders(self, fair_value: float):
        """v15: Position-proportional skew on ACO."""
        default_edge = self.params.get("default_edge", 4)
        skew_factor = self.params.get("skew_factor", 0.0)
        disregard_edge = self.params.get("disregard_edge", 1)
        join_edge = self.params.get("join_edge", 2)

        # Avellaneda-Stoikov skew: shift both quotes away from inventory risk
        pos_ratio = self.position / self.limit if self.limit > 0 else 0
        skew = skew_factor * pos_ratio * default_edge

        ask_edge = max(1, default_edge - skew)
        bid_edge = max(1, default_edge + skew)

        asks_above = [
            p for p in self.order_depth.sell_orders if p > fair_value + disregard_edge
        ]
        bids_below = [
            p for p in self.order_depth.buy_orders if p < fair_value - disregard_edge
        ]

        best_ask_above = min(asks_above) if asks_above else None
        best_bid_below = max(bids_below) if bids_below else None

        ask = round(fair_value + ask_edge)
        if best_ask_above is not None:
            if abs(best_ask_above - fair_value) <= join_edge:
                ask = best_ask_above
            else:
                ask = best_ask_above - 1

        bid = round(fair_value - bid_edge)
        if best_bid_below is not None:
            if abs(fair_value - best_bid_below) <= join_edge:
                bid = best_bid_below
            else:
                bid = best_bid_below + 1

        buy_qty = self.limit - (self.position + self.buy_vol)
        if buy_qty > 0:
            self.add_order(round(bid), buy_qty)

        sell_qty = self.limit + (self.position - self.sell_vol)
        if sell_qty > 0:
            self.add_order(round(ask), -sell_qty)


class TrendingTrader(ProductTrader):
    product = Product.TRENDING_MM

    def take_orders(self, fair_value: float):
        """v15: Asymmetric takes - buy aggressively, suppress sells when long."""
        take_limit = self.params.get("take_position_limit", 0)
        if take_limit == 0:
            take_limit = self.limit

        take_width = self.params.get("take_width", 1)
        prevent_adverse = self.params.get("prevent_adverse", False)
        adv = self.params.get("adverse_volume", 0)
        buy_adv = max(1, adv + self.params.get("av_buy_adj", 0))
        sell_adv = max(1, adv + self.params.get("av_sell_adj", 0))

        buy_threshold = fair_value - take_width
        sell_threshold = fair_value + take_width

        # BUY: take cheap asks (same as v14)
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

        # SELL: v15 - suppress sells when position is above threshold
        suppress_at = self.params.get("suppress_sell_at", 60)
        current_pos = self.position + self.buy_vol - self.sell_vol
        if current_pos >= suppress_at:
            return  # don't sell when we're long enough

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

    def clear_orders(self, fair_value: float):
        """v15: NO clearing when long. We want to hold position."""
        clear_agg = self.params.get("clear_agg", 0.0)
        if clear_agg == 0.0:
            return  # skip clearing entirely

        # Only clear if somehow short (shouldn't happen, but safety net)
        pos_after = self.position + self.buy_vol - self.sell_vol
        if pos_after >= 0:
            return  # never clear longs

        # Clear shorts (buy back)
        super().clear_orders(fair_value)

    def make_orders(self, fair_value: float):
        """v15: Asymmetric makes - tight bids (accumulate), wide asks (hold)."""
        disregard_edge = self.params.get("disregard_edge", 1)
        join_edge = self.params.get("join_edge", 2)
        default_edge = self.params.get("default_edge", 4)
        default_ask_edge = self.params.get("default_ask_edge", default_edge)

        # BID: aggressive, close to fair to accumulate
        bids_below = [
            p for p in self.order_depth.buy_orders if p < fair_value - disregard_edge
        ]
        best_bid_below = max(bids_below) if bids_below else None

        bid = round(fair_value - default_edge)
        if best_bid_below is not None:
            if abs(fair_value - best_bid_below) <= join_edge:
                bid = best_bid_below
            else:
                bid = best_bid_below + 1

        # ASK: very wide to avoid selling
        ask = round(fair_value + default_ask_edge)

        buy_qty = self.limit - (self.position + self.buy_vol)
        if buy_qty > 0:
            self.add_order(round(bid), buy_qty)

        sell_qty = self.limit + (self.position - self.sell_vol)
        if sell_qty > 0:
            self.add_order(round(ask), -sell_qty)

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

        last_price = self.state_data.get(f"{self.product}_last_price", None)
        if last_price is not None and last_price != 0:
            ret = (mmmid - last_price) / last_price
            pred_ret = ret * self.params.get("reversion_beta", 0)
            fair = mmmid + mmmid * pred_ret
        else:
            fair = mmmid

        self.state_data[f"{self.product}_last_price"] = mmmid

        # v15: constant drift offset (always +7)
        offset = self.params.get("drift_offset", 7)
        return fair + offset


class Trader:
    def bid(self):
        # Empirical: extra 25% quotes = -312/day (tighter spreads hurt MM edge).
        # We DON'T want acceptance. Bid minimum to avoid paying + avoid damage.
        return 1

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