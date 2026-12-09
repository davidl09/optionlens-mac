"""Customer cash-out tracker: which contracts customers are likely to close today, and the dealer hedge flow that
follows. Pure and vectorised.

Per contract: volume today, volume / OI, moneyness, distance to spot and the customers' profit today
(customer side = the opposite of the dealer sign, analytics/gex.dealer_sign; an unattributed contract (sign 0) is
counted as customer-long): profit_pct = customer side × (price now − price at the basis) / price at the basis, prices
by the IV rule (iv_rule.quote_price: bid/ask midpoint, else a last trade of the session).

Closing-flow risk score, 0-100:
    100 × (W_VOL_OI × min(vol/OI, VOL_OI_CAP) / VOL_OI_CAP
         + W_DISTANCE × exp(−|strike / spot − 1| / DISTANCE_SCALE)
         + W_PROFIT × clip(profit_pct, 0, PROFIT_CAP) / PROFIT_CAP)
High turnover against the open position, a strike near the money (its gamma and its hedge are largest there) and a
profit already made rank first. OI 0 with volume counts as the cap; an unknown profit counts 0.

Dealer unwind flow ($, + = dealers buy the underlying) if customers close min(volume, OI) contracts: dealers' position
moves toward 0 and their hedge with it: dealer sign × contracts × delta × 100 × spot (a dealer short a put is long
delta, hedged short stock: unwinding buys the stock back).
"""
from __future__ import annotations

import numpy as np

from .gex import CONTRACT

W_VOL_OI, W_DISTANCE, W_PROFIT = 0.4, 0.3, 0.3
VOL_OI_CAP = 5.0
DISTANCE_SCALE = 0.02
PROFIT_CAP = 1.0


def _f(x) -> np.ndarray:
    return np.asarray(x, dtype=float)


def vol_oi(volume, oi) -> np.ndarray:
    v, o = _f(volume), _f(oi)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(o > 0, v / np.where(o > 0, o, 1.0), np.where(v > 0, np.inf, 0.0))


def customer_profit(sign, price_now, price_basis) -> np.ndarray:
    """Customers' profit today as a fraction of the basis price (NaN without both prices)."""
    p, b = _f(price_now), _f(price_basis)
    side = np.where(_f(sign) == 0, 1.0, -_f(sign))
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(np.isfinite(p) & np.isfinite(b) & (b > 0), side * (p - b) / np.where(b > 0, b, 1.0), np.nan)


def score(volume_oi, strike, spot: float, profit) -> np.ndarray:
    """The closing-flow risk score (module docstring), 0-100."""
    fv = np.minimum(_f(volume_oi), VOL_OI_CAP) / VOL_OI_CAP
    fd = np.exp(-np.abs(_f(strike) / spot - 1) / DISTANCE_SCALE)
    fp = np.clip(np.nan_to_num(_f(profit)), 0.0, PROFIT_CAP) / PROFIT_CAP
    return 100.0 * (W_VOL_OI * fv + W_DISTANCE * fd + W_PROFIT * fp)


def unwind_flow(sign, volume, oi, delta, spot: float) -> np.ndarray:
    return _f(sign) * np.minimum(_f(volume), _f(oi)) * _f(delta) * CONTRACT * spot


def count(n: float) -> str:
    """331000 -> "331k"; 1.2e6 -> "1.2M"."""
    if n >= 1e6:
        return f"{n / 1e6:.1f}M"
    if n >= 1e4:
        return f"{n / 1e3:.0f}k"
    if n >= 1e3:
        return f"{n / 1e3:.1f}k"
    return f"{n:.0f}"


def sentence(strike: float, is_call: bool, volume: float, volume_oi: float, itm: bool, profit: float | None,
             sign: float, flow: float) -> str:
    """e.g. "715P: 331k traded, ~6× OI, now in the money, +40% today — customers likely to take profits; dealers then
    buy (they unwind short puts)"."""
    kind = "calls" if is_call else "puts"
    turnover = f"~{volume_oi:.0f}× OI" if np.isfinite(volume_oi) else "no prior OI"
    gain = f", {profit:+.0%} today" if profit is not None and np.isfinite(profit) and abs(profit) >= 0.005 else ""
    lead = "customers likely to take profits;" if profit is not None and profit >= 0.005 else "if customers close,"
    if sign == 0:
        side = "positions not attributed to dealers"
    else:
        side = f"they unwind {'long' if sign > 0 else 'short'} {kind}"
    act = "buy" if flow > 0 else "sell" if flow < 0 else "do not need to trade"
    return (f"{strike:g}{'C' if is_call else 'P'}: {count(volume)} traded, {turnover}, now "
            f"{'in' if itm else 'out of'} the money{gain} — {lead} dealers then {act} ({side})")
