"""
Prosperity 4 - Round 2 - LIVE PROBE submission
team420 | round2_probe.py

Purpose: Burn one live submission to extract maximum insight.

DESIGN:
  - 10 blocks of 100 ticks each (1000 total = SHORT run length).
  - Block 0 and Block 9 are v11 baseline (control + drift detector).
  - Blocks 1-8 each TOGGLE OFF one signal/feature.
  - Compare per-block PnL/fill-rate vs baseline to measure each
    feature's REAL contribution in live conditions.

Per-tick we print:
  "PROBE:{json}" with: t, blk, prod, mid, bb, ba, bv, av, obi, fair,
  pos, pnl, n_orders, n_buys, n_sells, our_bid, our_ask
that the offline parser (_probe_parse.py) extracts.

Block plan:
  0  (t=000-099): BASELINE v11
  1  (t=100-199): IPR obi_shift = 0      (turn OFF dominant signal)
  2  (t=200-299): IPR trade_flow_shift=0 (turn OFF v11 structural)
  3  (t=300-399): IPR microprice_w  = 0  (turn OFF microprice blend)
  4  (t=400-499): IPR drift_accel=0, depth_weight=0 (small signals off)
  5  (t=500-599): IPR clear_agg = 1.0    (revert to v7 clearing)
  6  (t=600-699): ACO obi_shift = 0      (turn OFF ACO OBI)
  7  (t=700-799): ACO microprice_w = 0   (turn OFF ACO microprice)
  8  (t=800-899): WIDER EDGES (IPR de=7, ACO de=9) - test passive fill curve
  9  (t=900-999): BASELINE v11 (drift detector vs block 0)

Risk: ~10k seashells expected (vs 9.7-9.8k for v11/v7). Only burn if you
have a backup last-good submission queued (v7 or v11 cleaned).
"""

import json
from copy import deepcopy
from typing import Dict, List, Tuple

import jsonpickle
from datamodel import Order, OrderDepth, TradingState


class Product:
    FIXED_MM = "ASH_COATED_OSMIUM"
    TRENDING_MM = "INTARIAN_PEPPER_ROOT"


# Baseline = v11 PARAMS (verbatim)
BASE_PARAMS = {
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
        "microprice_w": 0.8,
        "clear_agg": 3.5,
        "make_shift": -0.8,
        "av_buy_adj": -2,
        "av_sell_adj": -5,
        "obi_shift": 0.30,
        "drift_accel": 0.05,
        "depth_weight": 0.02,
        "warmup_ticks": 0,
        "l2_absent_av_adj": 0,
        "trade_flow_shift": 2.0,
        "trade_flow_decay": 0.81,
    },
}

LIMITS = {Product.FIXED_MM: 80, Product.TRENDING_MM: 80}

BLOCK_SIZE = 100  # ticks per block (timestamp / 100 % BLOCK_SIZE)
N_BLOCKS = 10

# Each block applies a deep-update to BASE_PARAMS for that block only.
BLOCK_OVERRIDES: List[Dict[str, Dict[str, float]]] = [
    {},  # 0: baseline
    {Product.TRENDING_MM: {"obi_shift": 0.0}},               # 1: IPR OBI off
    {Product.TRENDING_MM: {"trade_flow_shift": 0.0}},        # 2: flow off
    {Product.TRENDING_MM: {"microprice_w": 0.0}},            # 3: microprice off
    {Product.TRENDING_MM: {"drift_accel": 0.0, "depth_weight": 0.0}},  # 4: small off
    {Product.TRENDING_MM: {"clear_agg": 1.0}},               # 5: clear_agg back to v7
    {Product.FIXED_MM:    {"obi_shift": 0.0}},               # 6: ACO OBI off
    {Product.FIXED_MM:    {"microprice_w": 0.0}},            # 7: ACO microprice off
    {Product.FIXED_MM:    {"default_edge": 9},
     Product.TRENDING_MM: {"default_edge": 7}},               # 8: wider edges
    {},  # 9: baseline (drift detector)
]
BLOCK_LABELS = [
    "BASELINE_A", "ipr_obi_OFF", "ipr_flow_OFF", "ipr_micro_OFF",
    "ipr_small_OFF", "ipr_clearagg_v7", "aco_obi_OFF", "aco_micro_OFF",
    "wider_edges", "BASELINE_B",
]


def block_index(timestamp: int) -> int:
    tick = timestamp // 100
    blk = tick // BLOCK_SIZE
    return min(max(blk, 0), N_BLOCKS - 1)


def patched_params(blk: int) -> Dict[str, dict]:
    p = deepcopy(BASE_PARAMS)
    for prod, ov in BLOCK_OVERRIDES[blk].items():
        p.setdefault(prod, {}).update(ov)
    return p


# =====================================================================
# v11 trader logic (verbatim, only PARAMS dict is dynamic per block)
# =====================================================================
class ProductTrader:
    product: str = None

    def __init__(self, state, params, limits, state_data):
        self.state = state
        self.params = params.get(self.product, {})
        self.limit = limits.get(self.product, 0)
        self.state_data = state_data
        self.position = state.position.get(self.product, 0)
        self.order_depth = state.order_depths.get(self.product, OrderDepth())
        self.orders: List[Order] = []
        self.buy_vol = 0
        self.sell_vol = 0

    def add_order(self, price, qty):
        self.orders.append(Order(self.product, price, qty))
        if qty > 0:
            self.buy_vol += qty
        else:
            self.sell_vol += abs(qty)

    def get_fair_value(self):
        return 0.0

    def take_orders(self, fair_value):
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

    def clear_orders(self, fair_value):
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

    def make_orders(self, fair_value):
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

    def generate_orders(self):
        if not self.order_depth.sell_orders and not self.order_depth.buy_orders:
            return [], None
        fair = self.get_fair_value()
        self.take_orders(fair)
        self.clear_orders(fair)
        make_shift = self.params.get("make_shift", 0.0)
        self.make_orders(fair + make_shift)
        return self.orders, fair


class FixedValueTrader(ProductTrader):
    product = Product.FIXED_MM

    def get_fair_value(self):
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

    def take_orders(self, fair_value):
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
            n_ask = len(self.order_depth.sell_orders)
            n_bid = len(self.order_depth.buy_orders)
            if n_ask < 2 or n_bid < 2:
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

    def get_fair_value(self):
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
                sb = sorted([p for p, v in self.order_depth.buy_orders.items() if abs(v) >= adv_vol], reverse=True)
                sa = sorted([p for p, v in self.order_depth.sell_orders.items() if abs(v) >= adv_vol])
                if len(sb) >= 2 and len(sa) >= 2:
                    l2_mid = (sa[1] + sb[1]) / 2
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


# =====================================================================
# Probe Trader entry point
# =====================================================================
class Trader:
    def bid(self):
        # MAF: minimal bid (empirical R2 finding: MAF is a trap for MMs)
        return 1

    def run(self, state: TradingState) -> Tuple[Dict[str, List[Order]], int, str]:
        state_data = {}
        if state.traderData:
            try:
                state_data = jsonpickle.decode(state.traderData)
            except Exception:
                state_data = {}

        blk = block_index(state.timestamp)
        params = patched_params(blk)

        result: Dict[str, List[Order]] = {}
        fairs: Dict[str, float] = {}

        for cls in [FixedValueTrader, TrendingTrader]:
            if cls.product in state.order_depths:
                trader = cls(state, params, LIMITS, state_data)
                orders, fair = trader.generate_orders()
                if orders:
                    result[cls.product] = orders
                if fair is not None:
                    fairs[cls.product] = fair

        # Per-tick PROBE log: one line per product, compact JSON.
        # Parser greps for "PROBE:" prefix in lambdaLog.
        for prod in (Product.FIXED_MM, Product.TRENDING_MM):
            od = state.order_depths.get(prod)
            if not od or not od.buy_orders or not od.sell_orders:
                continue
            bb = max(od.buy_orders); ba = min(od.sell_orders)
            bv = od.buy_orders[bb]; av = abs(od.sell_orders[ba])
            obi = (bv - av) / (bv + av) if (bv + av) > 0 else 0.0
            mid = (bb + ba) / 2.0
            pos = state.position.get(prod, 0)
            our_orders = result.get(prod, [])
            our_buys = [o for o in our_orders if o.quantity > 0]
            our_sells = [o for o in our_orders if o.quantity < 0]
            our_bid = max((o.price for o in our_buys), default=None)
            our_ask = min((o.price for o in our_sells), default=None)
            rec = {
                "t": state.timestamp,
                "blk": blk,
                "lbl": BLOCK_LABELS[blk],
                "p": "ACO" if prod == Product.FIXED_MM else "IPR",
                "mid": mid, "bb": bb, "ba": ba, "bv": bv, "av": av,
                "obi": round(obi, 4),
                "fair": round(fairs.get(prod, mid), 3),
                "pos": pos,
                "nb": len(our_buys), "ns": len(our_sells),
                "ob": our_bid, "oa": our_ask,
            }
            print("PROBE:" + json.dumps(rec, separators=(",", ":")))

        trader_data = jsonpickle.encode(state_data)
        return result, 0, trader_data