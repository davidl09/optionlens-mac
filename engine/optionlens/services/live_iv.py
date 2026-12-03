"""The IV rule (analytics/iv_rule.py) for live option quotes, injected into the live hub (live/hub.py): a patch's IV,
greeks and quote time, so the chain, the calculator and every live cell show the IV of the price on screen — never the
source's IV field next to a price from another time.

A quote `delay_min` minutes old was current then: it is solved at the underlying price of that minute
(services/underlying_at.py), a real-time quote at the live underlying price the hub holds (else that minute's bar).
r and q are the symbol's stored chain's (cached CTX_TTL_S); bar lookups are cached per (symbol, minute)."""
from __future__ import annotations

import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

import numpy as np

from ..analytics import bs, iv_rule, markets
from ..sources.osi import parse_osi
from . import context as ctx
from .underlying_at import underlying_at

CTX_TTL_S = 600.0
SPOT_CACHE = 4096
GREEKS = ("delta", "gamma", "theta", "vega")

_rates: dict[str, tuple[float, float, float]] = {}                     # symbol -> (r, q, read at)
_spots: "OrderedDict[tuple[str, datetime], float | None]" = OrderedDict()


def _r_q(symbol: str) -> tuple[float, float]:
    hit = _rates.get(symbol)
    if hit is not None and time.monotonic() - hit[2] < CTX_TTL_S:
        return hit[0], hit[1]
    ca = ctx.load_chain_arrays(symbol, ensure_fresh=False)
    r, q = (ca.r, ca.q) if ca is not None else (ctx.rate_for(symbol), 0.0)
    _rates[symbol] = (r, q, time.monotonic())
    return r, q


def _spot_at(symbol: str, at: datetime) -> float | None:
    key = (symbol, at.replace(second=0, microsecond=0))
    if key not in _spots:
        _spots[key] = underlying_at(symbol, at)
        while len(_spots) > SPOT_CACHE:
            _spots.popitem(last=False)
    return _spots[key]


def rule_fields(osi: str, f: Mapping[str, Any], source: str, at: float, spot_now: float | None) -> dict:
    """Blocking (cached reads). {iv, delta, gamma, theta, vega, iv_source, greeks_source, iv_reason, quote_ts (ISO),
    quote_underlying} of a live option quote `f` (its fields over the held ones; `iv`: the source's, the fallback
    without a price) that arrived at `at` (epoch s)."""
    _, expiry, right, strike = parse_osi(osi)
    symbol = f.get("underlying")
    delay = float(f.get("delay_min") or 0.0)
    quoted = datetime.fromtimestamp(at, timezone.utc) - timedelta(minutes=delay)
    spot = spot_now if delay == 0 and spot_now else _spot_at(symbol, quoted) if symbol else None
    r, q = _r_q(symbol) if symbol else (0.0, 0.0)
    T = iv_rule.years_to_expiry(expiry, quoted)
    start = iv_rule.session_start(quoted, markets.calendar_for(symbol or "SPY"))
    iv, label, reason = iv_rule.chain_ivs(
        [f.get("bid")], [f.get("ask")], [f.get("last")], [f.get("iv")], [np.nan if spot is None else spot], [strike],
        [T], r, q, right, volume=[f.get("volume")], last_ts=[None], session_start=start)
    v = float(iv[0]) if np.isfinite(iv[0]) else None
    out: dict = {"iv": v, "iv_source": None if v is None else source if label[0] == "source" else label[0],
                 "iv_reason": reason[0], "quote_ts": quoted.isoformat(timespec="seconds"), "quote_underlying": spot}
    if label[0] == "source" and f.get("delta") is not None:
        out.update({g: f.get(g) for g in GREEKS}, greeks_source=source)
    elif v is not None and T > 0 and spot:
        g = bs.greeks(spot, strike, T, r, q, v, right)
        out.update({k: float(g[k]) for k in GREEKS}, greeks_source=iv_rule.COMPUTED)
    else:
        out.update(dict.fromkeys(GREEKS), greeks_source=None)
    return out
