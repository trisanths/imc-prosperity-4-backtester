"""
Prosperity 4 - Round 2
team420 | round2_v21.py

v21: STRUCTURAL OVERHAUL - deep-research-driven architecture redesign.

  v19 LIVE: 9,811 (best). v20 LIVE: 9,228 (ACO take_width=2 worked +302, IPR params broke).
  Top 10 threshold: ~12,800. Gap: ~3,000.

  Structural changes (not parameter tuning):
    1. ACO L2-informed fair value: dominant MM posts 20-30 lots at level 2.
       Use L2 mid as cleaner signal, blended with L1 mid.
    2. Regime router (ACO): 4 states (STABLE/MM_FOLLOW/TOXIC/INV_RELEASE)
       classified from spread, L2 presence, fill toxicity, position.
    3. Quote router (ACO): scores JOIN/PENNY/WIDEN/WITHHOLD per side based
       on edge-from-skewed-fair, inventory penalty, regime bonus.
    4. Multi-level quoting (ACO): 2 levels per side in STABLE/MM_FOLLOW.
       60% at L1 (router-chosen), 40% deep.
    5. ACO take_width 1->2 (proven in v20: +302 PnL from filtering bad takes).
    6. IPR: v19 base unchanged except warmup_ticks=3 (opening bleed fix).
    7. bid() 500->50 (extra quotes tighten spreads = bad for MM).
"""

from typing import Dict, List, Tuple

import jsonpickle
from datamodel import Order, OrderDepth, TradingState

# ---------------------------------------------------------------------------
# Regime and quote-action constants
# ---------------------------------------------------------------------------
REGIME_STABLE = 0
REGIME_MM_FOLLOW = 1
REGIME_TOXIC = 2
REGIME_INV_RELEASE = 3

QA_JOIN = 0
QA_PENNY = 1
QA_WIDEN = 2
QA_WITHHOLD = 3


class Product:
    ACO = "ASH_COATED_OSMIUM"
    IPR = "INTARIAN_PEPPER_ROOT"


PARAMS = {
    Product.ACO: {
        "fair_value": 10_000,
        "take_width": 2,            # v21: proven in v20
        "clear_width": 0,
        "manage_position": True,
        "soft_position_limit": 80,
        "micro_alpha": 0.40,
        "reversion_beta": -1.00,
        "return_clip": 0.00054,
        "microprice_w": 0.0,
        "clear_agg": 0.25,
        "obi_shift": 0.006,
        "as_skew_coef": 2.5,
        "min_edge": 1,
        "default_edge": 6,
        # v21 new: L2 MM fair
        "mm_fair_weight": 0.35,
        "mm_vol_threshold": 18,
        # v21 new: multi-level
        "l1_fraction": 0.6,
        "deep_offset_stable": 6,
        "deep_offset_follow": 4,
    },
    Product.IPR: {
        # v19 base UNCHANGED (except warmup_ticks)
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
        "warmup_ticks": 3,          # v21: 0->3 (opening bleed fix)
        "l2_absent_av_adj": 0,
        "trade_flow_shift": 0.0,
        "trade_flow_decay": 0.81,
    },
}

LIMITS = {
    Product.ACO: 80,
    Product.IPR: 80,
}


# ---------------------------------------------------------------------------
# Base trader
# ---------------------------------------------------------------------------
class ProductTrader:
    product: str = None

    def __init__(self, state: TradingState, params: dict, limits: dict, state_data: dict):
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
        take_limit = self.params.get("take_position_limit", 0) or self.limit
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


# ---------------------------------------------------------------------------
# ACO: Structural overhaul with L2 fair, regime router, quote router,
#       multi-level quoting
# ---------------------------------------------------------------------------
class ACOTrader(ProductTrader):
    product = Product.ACO

    def get_fair_value(self) -> float:
        anchor = self.params.get("fair_value", 10_000)
        alpha = self.params.get("micro_alpha", 0.0)
        if alpha == 0.0:
            return anchor
        if not self.order_depth.sell_orders or not self.order_depth.buy_orders:
            return self.state_data.get("aco_lp", anchor) or anchor

        best_ask = min(self.order_depth.sell_orders.keys())
        best_bid = max(self.order_depth.buy_orders.keys())
        l1_mid = (best_ask + best_bid) / 2.0

        # --- v21: L2-informed dominant-MM mid ---
        mm_mid = l1_mid  # fallback
        vol_thresh = self.params.get("mm_vol_threshold", 18)
        asks_sorted = sorted(self.order_depth.sell_orders.items())   # (price, neg_qty)
        bids_sorted = sorted(self.order_depth.buy_orders.items(), reverse=True)  # (price, qty)

        if len(asks_sorted) >= 2 and len(bids_sorted) >= 2:
            mm_asks = [(p, -v) for p, v in asks_sorted[1:] if -v >= vol_thresh]
            mm_bids = [(p, v) for p, v in bids_sorted[1:] if v >= vol_thresh]
            if mm_asks and mm_bids:
                mm_mid = (mm_asks[0][0] + mm_bids[0][0]) / 2.0

        mm_w = self.params.get("mm_fair_weight", 0.35)
        mm = mm_w * mm_mid + (1.0 - mm_w) * l1_mid

        # Microprice (kept from v19, currently disabled w=0)
        microprice_w = self.params.get("microprice_w", 0.0)
        if microprice_w != 0.0:
            best_bid_vol = self.order_depth.buy_orders.get(best_bid, 0)
            best_ask_vol = abs(self.order_depth.sell_orders.get(best_ask, 0))
            total_vol = best_bid_vol + best_ask_vol
            if total_vol > 0:
                microprice = (best_ask * best_bid_vol + best_bid * best_ask_vol) / total_vol
                mm += microprice_w * (microprice - l1_mid)

        # Reversion signal
        last_price = self.state_data.get("aco_lp", None)
        if last_price is not None and last_price != 0:
            ret = (mm - last_price) / last_price
            rc = self.params.get("return_clip", 0)
            if rc > 0:
                ret = max(-rc, min(ret, rc))
            beta = self.params.get("reversion_beta", 0.0)
            fair_market = mm + mm * ret * beta
        else:
            fair_market = mm
        self.state_data["aco_lp"] = mm

        # Anchor blend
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

    def classify_regime(self) -> int:
        """Classify current market state into one of 4 regimes."""
        asks = self.order_depth.sell_orders
        bids = self.order_depth.buy_orders
        if not asks or not bids:
            return REGIME_STABLE

        spread = min(asks.keys()) - max(bids.keys())
        pos_ratio = abs(self.position) / self.limit if self.limit > 0 else 0
        has_l2 = len(asks) >= 2 and len(bids) >= 2

        # Detect toxic fills: large volume filled against us last tick
        own_trades = self.state.own_trades.get(self.product, []) if self.state.own_trades else []
        large_fill_vol = sum(abs(t.quantity) for t in own_trades if abs(t.quantity) >= 15)

        # Update spread EMA
        prev = self.state_data.get("aco_regime", {})
        spread_ema = prev.get("spread_ema", 16.0) * 0.9 + spread * 0.1
        self.state_data["aco_regime"] = {"spread_ema": round(spread_ema, 2)}

        if large_fill_vol >= 30:
            return REGIME_TOXIC
        if pos_ratio > 0.6:
            return REGIME_INV_RELEASE
        if spread <= 12 and has_l2:
            return REGIME_MM_FOLLOW
        return REGIME_STABLE

    def score_quote_action(self, side: str, fair: float, regime: int):
        """Score JOIN/PENNY/WIDEN/WITHHOLD for one side. Returns (action, price).

        Balances: edge (distance from fair = spread capture) vs fill priority
        (closer to market = more likely to trade). Default favors PENNY
        (aggressive placement) like v19's penny-improve logic.
        """
        pos_r = self.position / self.limit if self.limit > 0 else 0
        as_coef = self.params.get("as_skew_coef", 2.5)
        skewed_fair = fair - pos_r * as_coef
        min_edge = self.params.get("min_edge", 1)
        default_edge = self.params.get("default_edge", 6)

        if side == "bid":
            best = max(self.order_depth.buy_orders.keys()) if self.order_depth.buy_orders else None
            inv_pen = max(0.0, pos_r) * 1.5  # penalize bids when long
        else:
            best = min(self.order_depth.sell_orders.keys()) if self.order_depth.sell_orders else None
            inv_pen = max(0.0, -pos_r) * 1.5  # penalize asks when short

        # No book reference: use default edge
        if best is None:
            if side == "bid":
                return QA_WIDEN, int(round(skewed_fair - default_edge))
            else:
                return QA_WIDEN, int(round(skewed_fair + default_edge))

        if side == "bid":
            join_px = best
            penny_px = best + 1
            widen_px = best - 1
        else:
            join_px = best
            penny_px = best - 1
            widen_px = best + 1

        # Check if penny crosses skewed fair (would be bad)
        penny_crosses = False
        if side == "bid" and penny_px >= skewed_fair:
            penny_crosses = True
        elif side == "ask" and penny_px <= skewed_fair:
            penny_crosses = True

        # Default: strongly favor PENNY (like v19's penny-improve strategy).
        # Only deviate in specific regime conditions.
        scores = {
            QA_PENNY:    3.0 - inv_pen,
            QA_JOIN:     2.0 - inv_pen,
            QA_WIDEN:    1.0 - inv_pen * 0.3,
            QA_WITHHOLD: -5.0,  # almost never withhold
        }

        # If penny would cross fair, demote it
        if penny_crosses:
            scores[QA_PENNY] = 0.5
            scores[QA_JOIN] = 2.5  # join instead

        # Regime adjustments
        if regime == REGIME_TOXIC:
            scores[QA_WIDEN] += 3.0
            scores[QA_WITHHOLD] += 2.0
            scores[QA_PENNY] -= 1.0
        elif regime == REGIME_INV_RELEASE:
            reducing = (side == "bid" and pos_r < 0) or (side == "ask" and pos_r > 0)
            if reducing:
                scores[QA_PENNY] += 2.0
                scores[QA_JOIN] += 1.0
            else:
                scores[QA_WIDEN] += 1.0
        elif regime == REGIME_MM_FOLLOW:
            scores[QA_PENNY] += 1.0

        best_action = max(scores, key=scores.get)
        px_map = {QA_JOIN: join_px, QA_PENNY: penny_px, QA_WIDEN: widen_px, QA_WITHHOLD: None}
        px = px_map[best_action]

        # Enforce min_edge from skewed fair
        if px is not None:
            if side == "bid" and px > skewed_fair - min_edge:
                px = int(round(skewed_fair - min_edge))
            elif side == "ask" and px < skewed_fair + min_edge:
                px = int(round(skewed_fair + min_edge))
            px = int(round(px))

        return best_action, px

    def make_orders(self, fair_value: float):
        """v21: Regime-aware quote router with multi-level quoting."""
        regime = self.classify_regime()

        bid_action, bid_px = self.score_quote_action("bid", fair_value, regime)
        ask_action, ask_px = self.score_quote_action("ask", fair_value, regime)

        buy_cap = self.limit - (self.position + self.buy_vol)
        sell_cap = self.limit + (self.position - self.sell_vol)

        l1_frac = self.params.get("l1_fraction", 0.6)
        deep_stable = self.params.get("deep_offset_stable", 6)
        deep_follow = self.params.get("deep_offset_follow", 4)
        do_deep = regime in (REGIME_STABLE, REGIME_MM_FOLLOW)

        # Ensure ask > bid
        if bid_px is not None and ask_px is not None and ask_px <= bid_px:
            ask_px = bid_px + 1

        # Bid side
        if bid_action != QA_WITHHOLD and bid_px is not None and buy_cap > 0:
            if do_deep and buy_cap > 1:
                l1_qty = max(1, int(buy_cap * l1_frac))
                l2_qty = buy_cap - l1_qty
                self.add_order(bid_px, l1_qty)
                offset = deep_stable if regime == REGIME_STABLE else deep_follow
                if l2_qty > 0:
                    self.add_order(bid_px - offset, l2_qty)
            else:
                self.add_order(bid_px, buy_cap)

        # Ask side
        if ask_action != QA_WITHHOLD and ask_px is not None and sell_cap > 0:
            if do_deep and sell_cap > 1:
                l1_qty = max(1, int(sell_cap * l1_frac))
                l2_qty = sell_cap - l1_qty
                self.add_order(ask_px, -l1_qty)
                offset = deep_stable if regime == REGIME_STABLE else deep_follow
                if l2_qty > 0:
                    self.add_order(ask_px + offset, -l2_qty)
            else:
                self.add_order(ask_px, -sell_cap)

    def generate_orders(self) -> List[Order]:
        if not self.order_depth.sell_orders and not self.order_depth.buy_orders:
            return []
        fair = self.get_fair_value()
        self.take_orders(fair)
        self.clear_orders(fair)
        self.make_orders(fair)  # No make_shift: router's skew subsumes it
        return self.orders


# ---------------------------------------------------------------------------
# IPR: v19 base, unchanged except warmup_ticks
# ---------------------------------------------------------------------------
class IPRTrader(ProductTrader):
    product = Product.IPR

    def take_orders(self, fair_value: float):
        take_limit = self.params.get("take_position_limit", 0) or self.limit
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
            return self.state_data.get("ipr_lp", 0) or 0
        filtered_ask = [p for p, v in self.order_depth.sell_orders.items() if abs(v) >= adv_vol]
        filtered_bid = [p for p, v in self.order_depth.buy_orders.items() if abs(v) >= adv_vol]
        best_ask = min(self.order_depth.sell_orders.keys())
        best_bid = max(self.order_depth.buy_orders.keys())
        mm_ask = min(filtered_ask) if filtered_ask else None
        mm_bid = max(filtered_bid) if filtered_bid else None
        if mm_ask is None or mm_bid is None:
            mmmid = self.state_data.get("ipr_lp", (best_ask + best_bid) / 2)
        else:
            mmmid = (mm_ask + mm_bid) / 2
        last_price = self.state_data.get("ipr_lp", None)
        if last_price is not None and last_price != 0:
            ret = (mmmid - last_price) / last_price
            pred_ret = ret * self.params.get("reversion_beta", 0)
            fair = mmmid + mmmid * pred_ret
        else:
            fair = mmmid
        self.state_data["ipr_lp"] = mmmid
        current_pos = self.position + self.buy_vol - self.sell_vol
        ramp_pos = self.params.get("ramp_position", 0)
        ramp_offset = self.params.get("ramp_offset", 0)
        normal_offset = self.params.get("drift_offset", 0)
        if ramp_pos > 0 and current_pos < ramp_pos:
            offset = ramp_offset
        else:
            offset = normal_offset
        return fair + offset


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
class Trader:
    def bid(self):
        return 50   # v21: 500->50. Extra quotes tighten spreads = bad for MM.

    def run(self, state: TradingState) -> Tuple[Dict[str, List[Order]], int, str]:
        state_data = {}
        if state.traderData and state.traderData != "":
            try:
                state_data = jsonpickle.decode(state.traderData)
            except Exception:
                state_data = {}
        result: Dict[str, List[Order]] = {}
        conversions = 0
        trader_classes = [ACOTrader, IPRTrader]
        for cls in trader_classes:
            if cls.product in state.order_depths:
                trader = cls(state, PARAMS, LIMITS, state_data)
                orders = trader.generate_orders()
                if orders:
                    result[cls.product] = orders
        trader_data = jsonpickle.encode(state_data)
        return result, conversions, trader_data