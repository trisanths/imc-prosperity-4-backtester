"""
Prosperity 4 - Round 2 - LIVE PROBE v2 submission
team420 | round2_probe2.py

Probe1 (#294161) confirmed v14 strip helps IPR. Probe2 fine-tunes the
3 open questions with much higher SNR via ABCD interleaved chunks.

DESIGN:
  - 4 conditions A/B/C/D, all built on v14 baseline.
  - 25-tick chunks, 10 reps each = 250 ticks per condition.
  - Pattern: ABCDABCDABCD... 40 chunks total (1000 ticks).
  - Interleaving controls for time-of-day drift (paired-difference test).

CONDITIONS:
  A: v14 baseline (confirm probe1 finding generalizes)
  B: v14 + ACO default_edge=9   (probe1 blk8 showed +111, borderline)
  C: v14 + ACO default_edge=11  (test if even wider is better)
  D: v14 + IPR default_edge=7   (test widening IPR edge, never tried)

OUTPUT:
  Per tick: PROBE2:{json} per product with full state for parser.
  Adds vs probe1: own_trades count, market_trades count+sign, fill_price.
"""

import json
from copy import deepcopy
from typing import Dict, List, Tuple

import jsonpickle
from datamodel import Order, OrderDepth, TradingState


class Product:
    FIXED_MM = "ASH_COATED_OSMIUM"
    TRENDING_MM = "INTARIAN_PEPPER_ROOT"


# v14 baseline = v11 with IPR signals stripped
BASE_PARAMS = {
    Product.FIXED_MM: {
        "fair_value": 10_000,
        "take_width": 1, "clear_width": 0,
        "disregard_edge": 0, "join_edge": 0, "default_edge": 7,
        "manage_position": True, "soft_position_limit": 80,
        "micro_alpha": 0.40, "reversion_beta": -1.00, "return_clip": 0.00054,
        "make_shift": 0.4, "microprice_w": 0.35, "clear_agg": 0.25,
        "obi_shift": 0.006,
    },
    Product.TRENDING_MM: {
        "take_width": 0, "clear_width": 0,
        "disregard_edge": 0, "join_edge": 1, "default_edge": 5,
        "manage_position": True, "soft_position_limit": 80,
        "prevent_adverse": True, "adverse_volume": 12,
        "reversion_beta": -0.55, "take_position_limit": 80,
        "drift_offset": 4, "ramp_position": 65, "ramp_offset": 7,
        "microprice_w": 0.0,    # v14 stripped
        "clear_agg": 1.0,       # v14 reverted
        "make_shift": -0.8,
        "av_buy_adj": -2, "av_sell_adj": -5,
        "obi_shift": 0.0,        # v14 stripped
        "drift_accel": 0.0,      # v14 stripped
        "depth_weight": 0.0,     # v14 stripped
        "warmup_ticks": 0, "l2_absent_av_adj": 0,
        "trade_flow_shift": 0.0, # v14 stripped
        "trade_flow_decay": 0.81,
    },
}

LIMITS = {Product.FIXED_MM: 80, Product.TRENDING_MM: 80}

CHUNK_SIZE = 25  # ticks per chunk
N_CONDS = 4
# tick = timestamp // 100; chunk = tick // CHUNK_SIZE; cond = chunk % N_CONDS

CONDITION_OVERRIDES: List[Dict[str, Dict]] = [
    {},  # A: v14 baseline
    {Product.FIXED_MM:    {"default_edge": 9}},   # B: ACO de=9
    {Product.FIXED_MM:    {"default_edge": 11}},  # C: ACO de=11
    {Product.TRENDING_MM: {"default_edge": 7}},   # D: IPR de=7
]
COND_LABELS = ["A_v14base", "B_aco_de9", "C_aco_de11", "D_ipr_de7"]


def condition_index(timestamp: int) -> int:
    tick = timestamp // 100
    chunk = tick // CHUNK_SIZE
    return chunk % N_CONDS


def patched_params(cond: int) -> Dict[str, dict]:
    p = deepcopy(BASE_PARAMS)
    for prod, ov in CONDITION_OVERRIDES[cond].items():
        p.setdefault(prod, {}).update(ov)
    return p


# =============== v11/v14 trader logic (verbatim) ===============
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
        self.buy_vol = 0; self.sell_vol = 0
    def add_order(self, price, qty):
        self.orders.append(Order(self.product, price, qty))
        if qty > 0: self.buy_vol += qty
        else: self.sell_vol += abs(qty)
    def get_fair_value(self): return 0.0
    def take_orders(self, fair_value):
        take_limit = self.params.get("take_position_limit", 0) or self.limit
        take_width = self.params.get("take_width", 1)
        prevent_adverse = self.params.get("prevent_adverse", False)
        adverse_volume = self.params.get("adverse_volume", 0)
        buy_threshold = fair_value - take_width
        sell_threshold = fair_value + take_width
        if self.order_depth.sell_orders:
            for ask_price in sorted(self.order_depth.sell_orders.keys()):
                if ask_price > buy_threshold: break
                ask_amt = -self.order_depth.sell_orders[ask_price]
                if prevent_adverse and ask_amt > adverse_volume: continue
                max_buy = take_limit - (self.position + self.buy_vol)
                qty = min(ask_amt, max_buy)
                if qty > 0:
                    self.add_order(ask_price, qty)
                    self.order_depth.sell_orders[ask_price] += qty
                    if self.order_depth.sell_orders[ask_price] == 0:
                        del self.order_depth.sell_orders[ask_price]
        if self.order_depth.buy_orders:
            for bid_price in sorted(self.order_depth.buy_orders.keys(), reverse=True):
                if bid_price < sell_threshold: break
                bid_amt = self.order_depth.buy_orders[bid_price]
                if prevent_adverse and bid_amt > adverse_volume: continue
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
            if sent > 0: self.add_order(fair_ask, -sent)
        elif pos_after < 0:
            clear_qty = sum(abs(v) for p, v in self.order_depth.sell_orders.items() if p <= fair_bid)
            clear_qty = min(clear_qty, abs(pos_after))
            buy_capacity = self.limit - (self.position + self.buy_vol)
            sent = min(buy_capacity, clear_qty)
            if sent > 0: self.add_order(fair_bid, sent)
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
            if abs(best_ask_above - fair_value) <= join_edge: ask = best_ask_above
            else: ask = best_ask_above - 1
        bid = round(fair_value - default_edge)
        if best_bid_below is not None:
            if abs(fair_value - best_bid_below) <= join_edge: bid = best_bid_below
            else: bid = best_bid_below + 1
        if manage_pos:
            if self.position > soft_limit: ask -= 1
            elif self.position < -soft_limit: bid += 1
        buy_qty = self.limit - (self.position + self.buy_vol)
        if buy_qty > 0: self.add_order(round(bid), buy_qty)
        sell_qty = self.limit + (self.position - self.sell_vol)
        if sell_qty > 0: self.add_order(round(ask), -sell_qty)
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
        if alpha == 0.0: return anchor
        if not self.order_depth.sell_orders or not self.order_depth.buy_orders:
            return self.state_data.get(f"{self.product}_lp", anchor) or anchor
        best_ask = min(self.order_depth.sell_orders.keys())
        best_bid = max(self.order_depth.buy_orders.keys())
        mm = (best_ask + best_bid) / 2
        microprice_w = self.params.get("microprice_w", 0.0)
        if microprice_w > 0.0:
            bbv = self.order_depth.buy_orders.get(best_bid, 0)
            bav = abs(self.order_depth.sell_orders.get(best_ask, 0))
            tv = bbv + bav
            if tv > 0:
                raw = (best_ask + best_bid) / 2
                microprice = (best_ask * bbv + best_bid * bav) / tv
                mm += microprice_w * (microprice - raw)
        last_price = self.state_data.get(f"{self.product}_lp", None)
        if last_price is not None and last_price != 0:
            ret = (mm - last_price) / last_price
            rc = self.params.get("return_clip", 0)
            if rc > 0: ret = max(-rc, min(ret, rc))
            beta = self.params.get("reversion_beta", 0.0)
            fair_market = mm + mm * ret * beta
        else: fair_market = mm
        self.state_data[f"{self.product}_lp"] = mm
        fair = alpha * fair_market + (1 - alpha) * anchor
        obi_shift = self.params.get("obi_shift", 0.0)
        if obi_shift != 0.0:
            bv = abs(self.order_depth.buy_orders.get(best_bid, 0))
            av = abs(self.order_depth.sell_orders.get(best_ask, 0))
            if bv + av > 0:
                obi = (bv - av) / (bv + av)
                fair += obi_shift * obi
        return fair


class TrendingTrader(ProductTrader):
    product = Product.TRENDING_MM
    def take_orders(self, fair_value):
        take_limit = self.params.get("take_position_limit", 0) or self.limit
        take_width = self.params.get("take_width", 1)
        prevent_adverse = self.params.get("prevent_adverse", False)
        adv = self.params.get("adverse_volume", 0)
        buy_adv = max(1, adv + self.params.get("av_buy_adj", 0))
        sell_adv = max(1, adv + self.params.get("av_sell_adj", 0))
        buy_threshold = fair_value - take_width
        sell_threshold = fair_value + take_width
        if self.order_depth.sell_orders:
            for ask_price in sorted(self.order_depth.sell_orders.keys()):
                if ask_price > buy_threshold: break
                ask_amt = -self.order_depth.sell_orders[ask_price]
                if prevent_adverse and ask_amt > buy_adv: continue
                max_buy = take_limit - (self.position + self.buy_vol)
                qty = min(ask_amt, max_buy)
                if qty > 0:
                    self.add_order(ask_price, qty)
                    self.order_depth.sell_orders[ask_price] += qty
                    if self.order_depth.sell_orders[ask_price] == 0:
                        del self.order_depth.sell_orders[ask_price]
        if self.order_depth.buy_orders:
            for bid_price in sorted(self.order_depth.buy_orders.keys(), reverse=True):
                if bid_price < sell_threshold: break
                bid_amt = self.order_depth.buy_orders[bid_price]
                if prevent_adverse and bid_amt > sell_adv: continue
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
    def bid(self): return 1
    def run(self, state: TradingState) -> Tuple[Dict[str, List[Order]], int, str]:
        state_data = {}
        if state.traderData:
            try: state_data = jsonpickle.decode(state.traderData)
            except Exception: state_data = {}

        cond = condition_index(state.timestamp)
        params = patched_params(cond)

        result: Dict[str, List[Order]] = {}
        fairs: Dict[str, float] = {}
        for cls in [FixedValueTrader, TrendingTrader]:
            if cls.product in state.order_depths:
                trader = cls(state, params, LIMITS, state_data)
                orders, fair = trader.generate_orders()
                if orders: result[cls.product] = orders
                if fair is not None: fairs[cls.product] = fair

        # Per-tick PROBE2 log: includes own_trades, market_trades for fill analysis.
        for prod in (Product.FIXED_MM, Product.TRENDING_MM):
            od = state.order_depths.get(prod)
            if not od or not od.buy_orders or not od.sell_orders:
                continue
            bb = max(od.buy_orders); ba = min(od.sell_orders)
            bv = od.buy_orders[bb]; av = abs(od.sell_orders[ba])
            mid = (bb + ba) / 2.0
            pos = state.position.get(prod, 0)
            our = result.get(prod, [])
            our_buys = [o for o in our if o.quantity > 0]
            our_sells = [o for o in our if o.quantity < 0]
            ob = max((o.price for o in our_buys), default=None)
            oa = min((o.price for o in our_sells), default=None)

            # Own trades (last tick) and market trades for this product
            own_t = state.own_trades.get(prod, [])
            mkt_t = state.market_trades.get(prod, [])
            # Net own buy/sell vol in last tick
            own_buy_vol = sum(t.quantity for t in own_t if t.buyer == "SUBMISSION")
            own_sell_vol = sum(t.quantity for t in own_t if t.seller == "SUBMISSION")
            # Market trade flow proxy
            mkt_buy_vol = sum(t.quantity for t in mkt_t if t.price >= mid)
            mkt_sell_vol = sum(t.quantity for t in mkt_t if t.price < mid)

            rec = {
                "t": state.timestamp,
                "c": cond,
                "lbl": COND_LABELS[cond],
                "p": "ACO" if prod == Product.FIXED_MM else "IPR",
                "mid": mid, "bb": bb, "ba": ba, "bv": bv, "av": av,
                "fair": round(fairs.get(prod, mid), 3),
                "pos": pos,
                "ob": ob, "oa": oa,
                "obv": own_buy_vol, "osv": own_sell_vol,
                "mbv": mkt_buy_vol, "msv": mkt_sell_vol,
                "n_mkt": len(mkt_t),
            }
            print("PROBE2:" + json.dumps(rec, separators=(",", ":")))

        trader_data = jsonpickle.encode(state_data)
        return result, 0, trader_data