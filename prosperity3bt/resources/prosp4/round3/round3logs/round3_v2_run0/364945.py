"""
Prosperity 4 — Round 3 v2
team420 | round3_v2.py

Fixes from v1 live day-2 diagnosis (profit=-9206):

  BUG 1 — HP -3098: micro_alpha=0.40 anchored too hard to 10000 while live mean=9979.
    Aggressive buying on dips toward anchor built lossy longs.
    FIX: micro_alpha 0.40→0.80 (80% market, 20% anchor), soft_limit 100→60.

  BUG 2 — VEV_5000-5300 -6530 total: TTE initialized to 5.0 days but live day=2 → TTE≈3.
    Overvalued options by ~15-20pts, triggered aggressive buys on every tick.
    FIX: auto-calibrate TTE from observed VEV_5300 market price at tick 1 (binary search).

v2 purpose: fix both bugs, re-probe live, collect clean logs for mega scan alpha discovery.
"""

import math
from typing import Dict, List, Tuple

import jsonpickle
from datamodel import Order, OrderDepth, TradingState


# ---------------------------------------------------------------------------
# Black-Scholes helpers (no scipy — pure stdlib math)
# ---------------------------------------------------------------------------

def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_call(S: float, K: float, T_yr: float, sigma: float = 0.27, r: float = 0.0) -> float:
    """Black-Scholes European call price."""
    if T_yr <= 1e-7:
        return max(0.0, S - K)
    if S <= 0 or K <= 0 or sigma <= 0:
        return max(0.0, S - K)
    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T_yr) / (sigma * math.sqrt(T_yr))
    d2 = d1 - sigma * math.sqrt(T_yr)
    return S * _norm_cdf(d1) - K * math.exp(-r * T_yr) * _norm_cdf(d2)


def _infer_tte_days(ve_mid: float, option_mid: float, strike: float, sigma: float = 0.27) -> float:
    """Binary-search for TTE (days) that makes BS price match observed option mid."""
    lo, hi = 0.05, 10.0
    for _ in range(50):
        mid = (lo + hi) / 2
        if bs_call(ve_mid, strike, mid / _TRADING_DAYS_PER_YEAR, sigma) < option_mid:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


_TTE_R3_START = 5.0      # fallback TTE at start of R3 (overridden by calibration)
_TRADING_DAYS_PER_YEAR = 252


def tte_years(state_data: dict) -> float:
    """Return current TTE in years. Uses calibrated tte_start; no within-run decay
    (change per 1000 ticks is <0.1 day, overwhelmed by calibration noise)."""
    tte_days = state_data.get("tte_start", _TTE_R3_START)
    return max(0.01, tte_days) / _TRADING_DAYS_PER_YEAR


# ---------------------------------------------------------------------------
# Product names & limits
# ---------------------------------------------------------------------------

class Product:
    HYDROGEL_PACK = "HYDROGEL_PACK"
    VELVETFRUIT_EXTRACT = "VELVETFRUIT_EXTRACT"
    VEV_4000 = "VEV_4000"
    VEV_4500 = "VEV_4500"
    VEV_5000 = "VEV_5000"
    VEV_5100 = "VEV_5100"
    VEV_5200 = "VEV_5200"
    VEV_5300 = "VEV_5300"
    VEV_5400 = "VEV_5400"
    VEV_5500 = "VEV_5500"
    VEV_6000 = "VEV_6000"
    VEV_6500 = "VEV_6500"


LIMITS = {
    Product.HYDROGEL_PACK: 200,
    Product.VELVETFRUIT_EXTRACT: 200,
    Product.VEV_4000: 300,
    Product.VEV_4500: 300,
    Product.VEV_5000: 300,
    Product.VEV_5100: 300,
    Product.VEV_5200: 300,
    Product.VEV_5300: 300,
    Product.VEV_5400: 300,
    Product.VEV_5500: 300,
    Product.VEV_6000: 300,
    Product.VEV_6500: 300,
}


# ---------------------------------------------------------------------------
# PARAMS
# ---------------------------------------------------------------------------

HYDROGEL_PARAMS = {
    "fair_value": 10_000,
    "take_width": 1,
    "clear_width": 0,
    "disregard_edge": 1,
    "join_edge": 2,
    "default_edge": 4,
    "manage_position": True,
    "soft_position_limit": 60,   # tighter inventory (was 100, live HP swing caused big longs)
    "micro_alpha": 0.80,          # 80% market, 20% anchor (was 0.40 — over-anchored to 10000)
    "reversion_beta": -1.00,
    "return_clip": 0.00054,
    "make_shift": 0.0,
    "microprice_w": 0.35,
    "clear_agg": 0.25,
    "obi_shift": 0.0,
}

VE_PARAMS = {
    "take_width": 0,
    "clear_width": 0,
    "disregard_edge": 0,
    "join_edge": 1,
    "default_edge": 3,
    "manage_position": True,
    "soft_position_limit": 100,
    "prevent_adverse": True,
    "adverse_volume": 25,
    "reversion_beta": -0.25,
    "take_position_limit": 200,
    "drift_offset": 0,
    "ramp_position": 0,
    "ramp_offset": 0,
    "microprice_w": 0.8,
    "clear_agg": 1.0,
    "make_shift": 0.0,
    "av_buy_adj": 0,
    "av_sell_adj": 0,
    "obi_shift": 0.0,
    "drift_accel": 0.0,
    "depth_weight": 0.0,
}


def _itm_params(default_edge: int, adv_vol: int):
    return {
        "take_width": 1,
        "clear_width": 0,
        "disregard_edge": 1,
        "join_edge": 1,
        "default_edge": default_edge,
        "manage_position": True,
        "soft_position_limit": 150,
        "prevent_adverse": True,
        "adverse_volume": adv_vol,
        "reversion_beta": -0.20,
        "take_position_limit": 300,
        "microprice_w": 0.5,
        "clear_agg": 1.0,
        "make_shift": 0.0,
        "av_buy_adj": 0,
        "av_sell_adj": 0,
    }


def _bs_params(default_edge: int, adv_vol: int, make_shift: float = 0.0):
    """Params for BS-priced near-ATM vouchers."""
    return {
        "take_width": 1,
        "clear_width": 0,
        "disregard_edge": 1,
        "join_edge": 1,
        "default_edge": default_edge,
        "manage_position": True,
        "soft_position_limit": 150,
        "prevent_adverse": True,
        "adverse_volume": adv_vol,
        "take_position_limit": 300,
        "microprice_w": 0.0,   # BS fair value doesn't need microprice correction
        "clear_agg": 1.0,
        "make_shift": make_shift,
        "av_buy_adj": 0,
        "av_sell_adj": 0,
        "sigma": 0.27,
    }


PARAMS = {
    Product.HYDROGEL_PACK: HYDROGEL_PARAMS,
    Product.VELVETFRUIT_EXTRACT: VE_PARAMS,
    # Deep ITM: intrinsic MM
    Product.VEV_4000: {**_itm_params(3, 8), "is_itm": True},
    Product.VEV_4500: {**_itm_params(3, 6), "is_itm": True},
    # Near/ATM: BS-priced MM + directional bias from capsule mispricing analysis
    # Spread: VEV_5000=6, 5100=4, 5200=3, 5300=2, 5400=1, 5500=1
    # make_shift:
    #   +1.0 = buy-biased (mkt underpriced vs BS → want to be long)
    #   -1.0 = sell-biased (mkt overpriced vs BS → want to be short)
    #   VEV_5500 zero: spread=1, default_edge=1 → make_shift would cause adverse fills
    Product.VEV_5000: _bs_params(3, 10, make_shift=0.0),    # mkt-BS +0.12 → neutral
    Product.VEV_5100: _bs_params(2, 12, make_shift=-0.3),   # mkt-BS +0.25 → mild sell
    Product.VEV_5200: _bs_params(2, 15, make_shift=-1.0),   # mkt-BS +1.27 → sell
    Product.VEV_5300: _bs_params(2, 12, make_shift=-1.0),   # mkt-BS +2.02 → sell
    Product.VEV_5400: _bs_params(1, 12, make_shift=0.0),    # theta decay kills buy bias without hedge
    Product.VEV_5500: _bs_params(1, 12, make_shift=0.0),    # spread=1, edge=1 → no shift
    # VEV_6000/6500: all capsule trades at price 0 → worthless, skip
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
        self.orders.append(Order(self.product, int(round(price)), int(qty)))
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
        adv = self.params.get("adverse_volume", 0)
        buy_adv = max(1, adv + self.params.get("av_buy_adj", 0)) if prevent_adverse else 0
        sell_adv = max(1, adv + self.params.get("av_sell_adj", 0)) if prevent_adverse else 0

        buy_thresh = fair_value - take_width
        sell_thresh = fair_value + take_width

        if self.order_depth.sell_orders:
            for ask_price in sorted(self.order_depth.sell_orders.keys()):
                if ask_price > buy_thresh:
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
                if bid_price < sell_thresh:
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
            self.add_order(bid, buy_qty)

        sell_qty = self.limit + (self.position - self.sell_vol)
        if sell_qty > 0:
            self.add_order(ask, -sell_qty)

    def generate_orders(self) -> List[Order]:
        if not self.order_depth.sell_orders and not self.order_depth.buy_orders:
            return []
        fair = self.get_fair_value()
        if fair <= 0:
            return []
        self.take_orders(fair)
        self.clear_orders(fair)
        make_shift = self.params.get("make_shift", 0.0)
        self.make_orders(fair + make_shift)
        return self.orders


# ---------------------------------------------------------------------------
# Product-specific traders
# ---------------------------------------------------------------------------

class HydrogelTrader(ProductTrader):
    product = Product.HYDROGEL_PACK

    def get_fair_value(self) -> float:
        anchor = self.params.get("fair_value", 10_000)
        alpha = self.params.get("micro_alpha", 0.0)

        if not self.order_depth.sell_orders or not self.order_depth.buy_orders:
            return self.state_data.get(f"{self.product}_lp", anchor) or anchor

        if alpha == 0.0:
            return anchor

        best_ask = min(self.order_depth.sell_orders.keys())
        best_bid = max(self.order_depth.buy_orders.keys())
        mm = (best_ask + best_bid) / 2

        microprice_w = self.params.get("microprice_w", 0.0)
        if microprice_w > 0.0:
            bv = self.order_depth.buy_orders.get(best_bid, 0)
            av = abs(self.order_depth.sell_orders.get(best_ask, 0))
            tot = bv + av
            if tot > 0:
                microprice = (best_ask * bv + best_bid * av) / tot
                mm += microprice_w * (microprice - (best_ask + best_bid) / 2)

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
        return fair


class VelvetFruitTrader(ProductTrader):
    product = Product.VELVETFRUIT_EXTRACT

    def get_fair_value(self) -> float:
        adv_vol = self.params.get("adverse_volume", 25)

        if not self.order_depth.sell_orders or not self.order_depth.buy_orders:
            return self.state_data.get(f"{self.product}_last_price", 0) or 0

        filtered_ask = [p for p, v in self.order_depth.sell_orders.items() if abs(v) >= adv_vol]
        filtered_bid = [p for p, v in self.order_depth.buy_orders.items() if abs(v) >= adv_vol]

        best_ask = min(self.order_depth.sell_orders.keys())
        best_bid = max(self.order_depth.buy_orders.keys())

        mm_ask = min(filtered_ask) if filtered_ask else best_ask
        mm_bid = max(filtered_bid) if filtered_bid else best_bid
        mmmid = (mm_ask + mm_bid) / 2

        microprice_w = self.params.get("microprice_w", 0.0)
        if microprice_w > 0.0:
            bv = self.order_depth.buy_orders.get(best_bid, 0)
            av = abs(self.order_depth.sell_orders.get(best_ask, 0))
            tot = bv + av
            if tot > 0:
                microprice = (best_ask * bv + best_bid * av) / tot
                mmmid += microprice_w * (microprice - (best_ask + best_bid) / 2)

        last_price = self.state_data.get(f"{self.product}_last_price", None)
        if last_price is not None and last_price != 0:
            ret = (mmmid - last_price) / last_price
            pred = ret * self.params.get("reversion_beta", 0.0)
            fair = mmmid + mmmid * pred
        else:
            fair = mmmid

        self.state_data[f"{self.product}_last_price"] = mmmid
        return fair


class DeepITMVoucherTrader(ProductTrader):
    """
    Deep ITM voucher: fair = VE_mid - strike (intrinsic).
    Capsule confirms time value ≈ 0.012 → pure delta-1 replication of VE.
    """

    def get_fair_value(self) -> float:
        ve_mid = self.state_data.get(f"{Product.VELVETFRUIT_EXTRACT}_last_price", None)
        if ve_mid is None or ve_mid <= 0:
            if not self.order_depth.sell_orders or not self.order_depth.buy_orders:
                return 0.0
            best_ask = min(self.order_depth.sell_orders.keys())
            best_bid = max(self.order_depth.buy_orders.keys())
            return (best_ask + best_bid) / 2

        strike = int(self.product.split("_")[1])
        intrinsic = max(0.0, ve_mid - strike)

        if self.order_depth.sell_orders and self.order_depth.buy_orders:
            best_ask = min(self.order_depth.sell_orders.keys())
            best_bid = max(self.order_depth.buy_orders.keys())
            own_mid = (best_ask + best_bid) / 2
            return 0.8 * intrinsic + 0.2 * own_mid
        return intrinsic


class DeepITM4000(DeepITMVoucherTrader):
    product = Product.VEV_4000


class DeepITM4500(DeepITMVoucherTrader):
    product = Product.VEV_4500


class BSVoucherTrader(ProductTrader):
    """
    Near/ATM voucher: fair value from Black-Scholes @ sigma=27%.
    Sigma derived from capsule: observed market IV flat at 27-28% across all near-ATM strikes.
    TTE tracked via cumulative tick counter stored in state_data["total_ticks"].
    """

    def get_fair_value(self) -> float:
        ve_mid = self.state_data.get(f"{Product.VELVETFRUIT_EXTRACT}_last_price", None)
        if ve_mid is None or ve_mid <= 0:
            # fallback: own mid
            if not self.order_depth.sell_orders or not self.order_depth.buy_orders:
                return self.state_data.get(f"{self.product}_last_bs", 0) or 0
            best_ask = min(self.order_depth.sell_orders.keys())
            best_bid = max(self.order_depth.buy_orders.keys())
            return (best_ask + best_bid) / 2

        T_yr = tte_years(self.state_data)
        sigma = self.params.get("sigma", 0.27)
        strike = int(self.product.split("_")[1])

        fair = bs_call(ve_mid, strike, T_yr, sigma)
        fair = max(fair, max(0.0, ve_mid - strike))  # enforce intrinsic floor
        self.state_data[f"{self.product}_last_bs"] = fair
        return fair


def _make_bs_voucher(symbol):
    cls = type(f"BSVoucher_{symbol}", (BSVoucherTrader,), {"product": symbol})
    return cls


BSVoucher5000 = _make_bs_voucher(Product.VEV_5000)
BSVoucher5100 = _make_bs_voucher(Product.VEV_5100)
BSVoucher5200 = _make_bs_voucher(Product.VEV_5200)
BSVoucher5300 = _make_bs_voucher(Product.VEV_5300)
BSVoucher5400 = _make_bs_voucher(Product.VEV_5400)
BSVoucher5500 = _make_bs_voucher(Product.VEV_5500)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

class Trader:
    def run(self, state: TradingState) -> Tuple[Dict[str, List[Order]], int, str]:
        state_data = {}
        if state.traderData and state.traderData != "":
            try:
                state_data = jsonpickle.decode(state.traderData)
            except Exception:
                state_data = {}

        # Increment tick counter for TTE tracking
        state_data["total_ticks"] = state_data.get("total_ticks", 0) + 1

        # On first tick: auto-calibrate TTE from observed VEV_5300 + VE prices.
        # Avoids hardcoding which competition day we're on (TTE = 5,4,3,2 across R3 days).
        if state_data["total_ticks"] == 1 and "tte_start" not in state_data:
            ve_od = state.order_depths.get(Product.VELVETFRUIT_EXTRACT)
            v53_od = state.order_depths.get(Product.VEV_5300)
            if (ve_od and v53_od and ve_od.buy_orders and ve_od.sell_orders
                    and v53_od.buy_orders and v53_od.sell_orders):
                ve_mid = (min(ve_od.sell_orders) + max(ve_od.buy_orders)) / 2
                opt_mid = (min(v53_od.sell_orders) + max(v53_od.buy_orders)) / 2
                if opt_mid > 1.0:  # needs nonzero time value to calibrate
                    tte = _infer_tte_days(ve_mid, opt_mid, 5300)
                    state_data["tte_start"] = max(0.5, tte)
            # Fallback if calibration not possible (OTM or missing book)
            if "tte_start" not in state_data:
                state_data["tte_start"] = 3.0  # conservative: assume day 2

        result: Dict[str, List[Order]] = {}
        conversions = 0

        # ORDER MATTERS: VelvetFruit must run first — ITM/BS vouchers read VE mid from state_data
        trader_classes = [
            VelvetFruitTrader,
            HydrogelTrader,
            DeepITM4000,
            DeepITM4500,
            BSVoucher5000,
            BSVoucher5100,
            BSVoucher5200,
            BSVoucher5300,
            # VEV_5400/5500: far OTM; BS is hypersensitive to sigma at these strikes.
            # Capsule IVs (26.3%/28.6%) differ enough from our 27% to cause 50% mispricing.
            # Skipped to avoid adversely-selected buys. Market data still captured for scan.
            # VEV_6000/6500: trades at price 0 → skip
        ]

        for cls in trader_classes:
            if cls.product in state.order_depths:
                trader = cls(state, PARAMS, LIMITS, state_data)
                orders = trader.generate_orders()
                if orders:
                    result[cls.product] = orders

        return result, conversions, jsonpickle.encode(state_data)