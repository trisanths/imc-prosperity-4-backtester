"""
Prosperity 4 - Round 2
team420 | round2_v29.py

v29: v19 base + BOT ALPHA SIGNALS for ACO.

  Cross-day analysis of 3 days (30k ticks) of IMC bot data revealed:
    1. TOTAL volume imbalance (all levels, NOT L1-only) predicts ACO returns
       with corr ~0.40. L1-only OBI has ZERO power. v19's obi_shift uses L1 only.
    2. Deviation from MA50 predicts 10-tick returns with corr -0.70.
    3. L1 bid_vol > ask_vol predicts up next tick 90.4% of the time.
    4. Trades are deterministic across days (178/192 timestamps identical).
    5. Volume regime: small L1 (2-9) = tight spread, take. Large (20+) = wide, make.

  Changes from v19:
    1. ACO get_fair_value: replace L1 OBI with TOTAL volume imbalance signal.
       total_obi_shift=1.5 (much stronger than v19's 0.006 L1-only obi_shift).
    2. ACO get_fair_value: add EMA-based anchor (ema_alpha=0.05 ~= 20-tick EMA)
       as alternative to fixed 10,000 anchor. Blended via ema_weight.
    3. ACO make_orders: use L1 imbalance to bias quote aggressiveness.
       When L1 bid_vol > ask_vol (90% up signal), tighten bid / widen ask.
  IPR unchanged.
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
        "micro_alpha": 0.40,        # v17 value (v18 0.55 catastrophic)
        "reversion_beta": -1.00,
        "return_clip": 0.00054,
        "make_shift": 0.0,          # v17 value (v18 +1.0 catastrophic)
        "microprice_w": 0.0,
        "clear_agg": 0.25,
        "obi_shift": 0.006,         # v29c: restore v19 L1 OBI
        "total_obi_shift": 0.0,     # v29c: disabled (hurts FV)
        "ema_alpha": 0.0,           # v29c: disabled
        "ema_weight": 0.0,          # v29c: disabled
        "l1_imb_edge": 0,           # v29c: disabled
        "obi_take_boost": 1,        # v29c: when total OBI > 0.3, widen take_width by 1
        "as_skew_coef": 2.5,        # v19: 1.5 -> 2.5 (modest skew bump only)
        "fade_ticks": 1,
        "fade_horizon": 2,
        "deep_edge": 6,
        "min_edge": 1,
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
            clear_qty = sum(v for p, v in self.order_depth.buy_orders.items() if p >= fair_ask)
            clear_qty = min(clear_qty, pos_after)
            sell_capacity = self.limit + (self.position - self.sell_vol)
            sent = min(sell_capacity, clear_qty)
            if sent > 0:
                self.add_order(fair_ask, -sent)
        elif pos_after < 0:
            clear_qty = sum(abs(v) for p, v in self.order_depth.sell_orders.items() if p <= fair_bid)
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
        asks_above = [p for p in self.order_depth.sell_orders if p > fair_value + disregard_edge]
        bids_below = [p for p in self.order_depth.buy_orders if p < fair_value - disregard_edge]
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

    def take_orders(self, fair_value: float):
        """v29c: OBI-boosted taking. When total OBI is strong, widen take_width."""
        obi_boost = self.params.get("obi_take_boost", 0)
        extra_tw = 0
        if obi_boost > 0 and self.order_depth.buy_orders and self.order_depth.sell_orders:
            total_bid = sum(abs(v) for v in self.order_depth.buy_orders.values())
            total_ask = sum(abs(v) for v in self.order_depth.sell_orders.values())
            if total_bid + total_ask > 0:
                total_obi = (total_bid - total_ask) / (total_bid + total_ask)
                if abs(total_obi) > 0.3:
                    extra_tw = obi_boost  # widen take_width in strong imbalance
        take_limit = self.params.get("take_position_limit", 0) or self.limit
        take_width = self.params.get("take_width", 1) + extra_tw
        buy_threshold = fair_value - take_width
        sell_threshold = fair_value + take_width
        if self.order_depth.sell_orders:
            for ask_price in sorted(self.order_depth.sell_orders.keys()):
                if ask_price > buy_threshold:
                    break
                ask_amt = -self.order_depth.sell_orders[ask_price]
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
                max_sell = take_limit + (self.position - self.sell_vol)
                qty = min(bid_amt, max_sell)
                if qty > 0:
                    self.add_order(bid_price, -qty)
                    self.order_depth.buy_orders[bid_price] -= qty
                    if self.order_depth.buy_orders[bid_price] == 0:
                        del self.order_depth.buy_orders[bid_price]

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

        # v29: EMA anchor (replaces part of fixed anchor)
        ema_a = self.params.get("ema_alpha", 0.0)
        ema_w = self.params.get("ema_weight", 0.0)
        if ema_a > 0 and ema_w > 0:
            prev_ema = self.state_data.get(f"{self.product}_ema", anchor)
            ema = ema_a * mm + (1 - ema_a) * prev_ema
            self.state_data[f"{self.product}_ema"] = ema
            # Blend: alpha * market + ema_weight * ema + (1-alpha-ema_weight) * anchor
            remaining = max(0, 1 - alpha - ema_w)
            fair = alpha * fair_market + ema_w * ema + remaining * anchor
        else:
            fair = alpha * fair_market + (1 - alpha) * anchor

        # v29: TOTAL volume imbalance (all levels, not just L1)
        total_obi_shift = self.params.get("total_obi_shift", 0.0)
        if total_obi_shift != 0.0:
            total_bid_vol = sum(abs(v) for v in self.order_depth.buy_orders.values())
            total_ask_vol = sum(abs(v) for v in self.order_depth.sell_orders.values())
            if total_bid_vol + total_ask_vol > 0:
                total_obi = (total_bid_vol - total_ask_vol) / (total_bid_vol + total_ask_vol)
                fair += total_obi_shift * total_obi

        # Legacy L1 OBI (disabled in v29, shift=0)
        obi_shift = self.params.get("obi_shift", 0.0)
        if obi_shift != 0.0 and self.order_depth.buy_orders and self.order_depth.sell_orders:
            bid_vol = abs(self.order_depth.buy_orders.get(best_bid, 0))
            ask_vol = abs(self.order_depth.sell_orders.get(best_ask, 0))
            if bid_vol + ask_vol > 0:
                obi = (bid_vol - ask_vol) / (bid_vol + ask_vol)
                fair += obi_shift * obi
        return fair

    def _update_fade_state(self, fair_value: float) -> int:
        key = f"{self.product}_fade"
        fade = self.state_data.get(key, {"dir": 0, "age": 99})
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
        """v29 ACO MM: penny-improve + A-S skew + quote-fade + L1 imbalance bias."""
        min_edge = self.params.get("min_edge", 1)
        as_coef = self.params.get("as_skew_coef", 1.5)
        fade_ticks = self.params.get("fade_ticks", 1)
        l1_imb_edge = self.params.get("l1_imb_edge", 0)
        skew = -(self.position / self.limit) * as_coef
        fade_dir = self._update_fade_state(fair_value)
        best_bid = max(self.order_depth.buy_orders.keys()) if self.order_depth.buy_orders else None
        best_ask = min(self.order_depth.sell_orders.keys()) if self.order_depth.sell_orders else None
        skewed_fair = fair_value + skew

        # v29: L1 imbalance direction (90.4% predictive for ACO)
        l1_dir = 0
        if l1_imb_edge > 0 and best_bid is not None and best_ask is not None:
            bid_v = abs(self.order_depth.buy_orders.get(best_bid, 0))
            ask_v = abs(self.order_depth.sell_orders.get(best_ask, 0))
            if bid_v > ask_v:
                l1_dir = 1   # up signal: tighten bid, widen ask
            elif ask_v > bid_v:
                l1_dir = -1  # down signal: widen bid, tighten ask

        bid_px = skewed_fair - min_edge
        ask_px = skewed_fair + min_edge
        if best_bid is not None:
            candidate_bid = best_bid + 1
            if candidate_bid < skewed_fair:
                bid_px = candidate_bid
            else:
                bid_px = skewed_fair - min_edge
        if best_ask is not None:
            candidate_ask = best_ask - 1
            if candidate_ask > skewed_fair:
                ask_px = candidate_ask
            else:
                ask_px = skewed_fair + min_edge
        if fade_dir > 0:
            ask_px += fade_ticks
        elif fade_dir < 0:
            bid_px -= fade_ticks

        # v29: apply L1 imbalance bias
        if l1_dir > 0:
            bid_px += l1_imb_edge   # tighten bid (more aggressive buy)
            ask_px += l1_imb_edge   # widen ask (less aggressive sell)
        elif l1_dir < 0:
            bid_px -= l1_imb_edge   # widen bid
            ask_px -= l1_imb_edge   # tighten ask

        bid_px = min(bid_px, skewed_fair - min_edge)
        ask_px = max(ask_px, skewed_fair + min_edge)
        bid_int = int(round(bid_px))
        ask_int = int(round(ask_px))
        if ask_int <= bid_int:
            ask_int = bid_int + 1
        buy_qty = self.limit - (self.position + self.buy_vol)
        sell_qty = self.limit + (self.position - self.sell_vol)
        if buy_qty > 0:
            self.add_order(bid_int, buy_qty)
        if sell_qty > 0:
            self.add_order(ask_int, -sell_qty)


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
        filtered_ask = [p for p, v in self.order_depth.sell_orders.items() if abs(v) >= adv_vol]
        filtered_bid = [p for p, v in self.order_depth.buy_orders.items() if abs(v) >= adv_vol]
        best_ask = min(self.order_depth.sell_orders.keys())
        best_bid = max(self.order_depth.buy_orders.keys())
        mm_ask = min(filtered_ask) if filtered_ask else None
        mm_bid = max(filtered_bid) if filtered_bid else None
        if mm_ask is None or mm_bid is None:
            mmmid = self.state_data.get(f"{self.product}_last_price", (best_ask + best_bid) / 2)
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
        current_pos = self.position + self.buy_vol - self.sell_vol
        ramp_pos = self.params.get("ramp_position", 0)
        ramp_offset = self.params.get("ramp_offset", 0)
        normal_offset = self.params.get("drift_offset", 0)
        if ramp_pos > 0 and current_pos < ramp_pos:
            offset = ramp_offset
        else:
            offset = normal_offset
        return fair + offset


class Trader:
    def bid(self):
        # MAF bid: irrelevant for short runs (admin-confirmed). Only matters in
        # final 10k. 500 near-guarantees top-50% (100% book worth ~+11k there).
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