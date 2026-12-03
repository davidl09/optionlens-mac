"""The one IV rule (docs/INTEGRATION.md §6 "IV rule"): a contract's IV is solved from a price, against the underlying
price at the time of that price, with the time to expiry from that same moment.

- The price: a price given for it (the calculator's pinned price), else the quote's bid/ask midpoint when both sides
  are > 0, else its last trade when that trade is from the quote's session (`last_ts` at/after the session's open, or,
  with no trade time, a session volume > 0) — `quote_price`.
- The time and the underlying: the quote's own time (a delayed quote: when it was current, not when it arrived) and
  the underlying's price then; the callers find it (services/underlying_at.py: the 1-minute bars of that minute, else
  the chain's own underlying quote, the current price only for a real-time quote).
- No IV, with the reason (`REASONS`), when the price cannot give one: a quoted zero bid, a price at/below intrinsic
  value or above the no-arbitrage bound, no underlying price at the quote's time, expired. The source's own IV field is
  used only when the contract has no price at all (`chain_ivs`), never with a price from another time.

Labels (`iv_source`): FROM_MID / FROM_LAST for IVs solved here; a source's name for its fallback IV.
"""
from __future__ import annotations

from datetime import datetime, timezone

import numpy as np

from . import bs
from .calendar import NY, OPEN, TradingCalendar, close_dt, year_fraction_to_expiry

FROM_MID = "computed_mid"
FROM_LAST = "computed_last"
COMPUTED = "computed"          # greeks computed from the rule's IV

NO_PRICE = "no bid/ask or trade of this session to solve an IV from"
ZERO_BID = "zero bid: no market price to solve an IV from"
BELOW_INTRINSIC = "price at or below intrinsic value"
ABOVE_BOUND = "price above the no-arbitrage bound"
NO_SPOT = "no underlying price at the quote's time"
EXPIRED = "expired"
UNSOLVED = "no IV between 0.01% and 500% fits the price"
REASONS = (NO_PRICE, ZERO_BID, BELOW_INTRINSIC, ABOVE_BOUND, NO_SPOT, EXPIRED, UNSOLVED)


def is_computed(label: str | None) -> bool:
    """Whether an iv_source / greeks_source label names an engine computation (not a chain source's field)."""
    return label is not None and label.startswith(COMPUTED)


def _f(x) -> np.ndarray:
    return np.asarray([np.nan if v is None else v for v in x] if isinstance(x, (list, tuple)) else x, dtype=float)


def years_to_expiry(expiry, at: datetime) -> float:
    """T of an IV solved at `at`: the year fraction to the expiry's close, 0 once it has passed (no IV: EXPIRED)."""
    return 0.0 if close_dt(expiry) <= at else year_fraction_to_expiry(expiry, at)


def session_start(at: datetime, cal: TradingCalendar) -> datetime:
    """Open (9:30 ET) of the session the market data of `at` belongs to: that day's once it opened, else the
    previous trading day's (a last trade before it is not current)."""
    ts = at.astimezone(NY)
    d = ts.date()
    if not (cal.is_trading_day(d) and ts.time() >= OPEN):
        d = cal.prev_trading_day(d)
    return datetime.combine(d, OPEN, NY)


def as_time(v) -> datetime | None:
    """A datetime / numpy datetime64 (naive = UTC) / None / NaT -> aware datetime or None."""
    if v is None:
        return None
    if isinstance(v, np.datetime64):
        if np.isnat(v):
            return None
        v = v.astype("datetime64[us]").astype(datetime)
    if v != v:      # NaN / pandas NaT
        return None
    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


def times(values, n: int) -> tuple[list[datetime | None], np.ndarray]:
    """(the distinct times, the index of each value's among them) of n datetimes / numpy datetime64 / None (None:
    all None) — rows share few quote times, so per-time work is done once."""
    if values is None:
        return [None], np.zeros(n, dtype=int)
    arr = np.asarray(values)
    if arr.dtype.kind == "M":
        uniq, inv = np.unique(arr, return_inverse=True)
        return [as_time(u) for u in uniq], inv.reshape(-1)
    seen: dict = {}
    inv = np.array([seen.setdefault(v, len(seen)) for v in (None if (v is None or v != v) else v for v in values)],
                   dtype=int)
    return [as_time(v) for v in seen], inv


def quote_price(bid, ask, last, volume=None, last_ts=None, session_start: datetime | None = None
                ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(price, label, zero_bid) per contract: the bid/ask midpoint when both are > 0 (FROM_MID), else a last trade of
    the session (FROM_LAST; with `session_start` None every last counts), else NaN / None. zero_bid: a quoted zero bid
    against an ask (no market price). last_ts: datetimes or None per contract."""
    b, a, l = _f(bid), _f(ask), _f(last)
    vol = np.zeros(b.shape) if volume is None else np.nan_to_num(_f(volume))
    two = (b > 0) & (a > 0)
    if session_start is None:
        current = np.ones(b.shape, dtype=bool)
    else:
        uniq, inv = times(last_ts, b.size)
        at = np.array([np.nan if t is None else t.timestamp() for t in uniq])[inv].reshape(b.shape)
        current = np.where(np.isfinite(at), at >= session_start.timestamp(), vol > 0)
    use_last = ~two & np.isfinite(l) & (l > 0) & current
    price = np.where(two, (b + a) / 2.0, np.where(use_last, l, np.nan))
    label = np.where(two, FROM_MID, np.where(use_last, FROM_LAST, None)).astype(object)
    zero_bid = (b == 0) & (a > 0)
    return price, label, zero_bid


def solve(price, S, K, T, r, q, right) -> tuple[np.ndarray, np.ndarray]:
    """(iv, reason) per contract for prices at the given underlying S and years T (both at the price's time): NaN and a
    REASONS entry where the price gives no IV."""
    p, S_, K_, T_ = np.broadcast_arrays(_f(price), _f(S), _f(K), _f(T))
    c = np.broadcast_to(bs.is_call(right), p.shape)
    iv = np.atleast_1d(np.asarray(bs.implied_vol_array(p, S_, K_, T_, r, q, c), dtype=float))
    p, S_, K_, T_, c = (np.atleast_1d(x) for x in (p, S_, K_, T_, c))
    reason = np.full(p.shape, None, dtype=object)
    with np.errstate(invalid="ignore", over="ignore"):
        Tp = np.where(T_ > 0, T_, 0.0)
        dfq, dfr = np.exp(-q * Tp), np.exp(-r * Tp)
        lower = np.where(c, np.maximum(0.0, S_ * dfq - K_ * dfr), np.maximum(0.0, K_ * dfr - S_ * dfq))
        upper = np.where(c, S_ * dfq, K_ * dfr)
    bad = np.isnan(iv)
    reason[bad] = UNSOLVED
    reason[bad & (p >= upper)] = ABOVE_BOUND
    reason[bad & (p <= lower)] = BELOW_INTRINSIC
    reason[bad & ~(np.isfinite(S_) & (S_ > 0))] = NO_SPOT
    reason[bad & ~(T_ > 0)] = EXPIRED
    reason[bad & ~(np.isfinite(p) & (p > 0))] = NO_PRICE
    return iv, reason


def chain_ivs(bid, ask, last, source_iv, S, K, T, r, q, right, volume=None, last_ts=None,
              session_start: datetime | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The rule over a chain's contracts: (iv, label, reason). label: FROM_MID / FROM_LAST where the IV is solved from
    the quote's price, "source" where the contract has no price at all and its source's IV (> 0) is used, None
    without IV (reason says why). S, T: per contract, at its quote's time."""
    price, how, zero = quote_price(bid, ask, last, volume, last_ts, session_start)
    iv, reason = solve(price, S, K, T, r, q, right)
    iv[zero] = np.nan
    reason[zero] = ZERO_BID
    src = np.broadcast_to(_f(source_iv), iv.shape) if source_iv is not None else np.full(iv.shape, np.nan)
    fallback = ~np.isfinite(price) & ~zero & np.isfinite(src) & (src > 0)
    label = np.where(np.isfinite(iv), how, None).astype(object)
    iv = np.where(fallback, src, iv)
    label[fallback] = "source"
    reason[fallback | np.isfinite(iv)] = None
    return iv, label, reason


def leg_iv(price: float, S: float | None, K: float, T: float, r: float, q: float, right
           ) -> tuple[float | None, str | None]:
    """(iv, reason) of one given price (a pinned or a quoted one) at underlying S and years T of its time."""
    iv, reason = solve([price], [np.nan if S is None else S], [K], [T], r, q, right)
    return (float(iv[0]), None) if np.isfinite(iv[0]) else (None, reason[0])
