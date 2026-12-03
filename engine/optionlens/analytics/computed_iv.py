"""IV and greeks of a stored chain (docs/INTEGRATION.md §6 "IV rule"): every contract's IV by the IV rule
(analytics/iv_rule.py: solved from its price at the underlying price and time of its quote), its greeks computed from
that IV ("computed"). A source's IV (and greeks) is kept only for a contract without a price; `theo` is never
computed. Every value says where it came from (`iv_source`, `greeks_source`), every contract when its quote was
current and the underlying price then (`quote_ts`, `quote_underlying`).

Before that, `borrow_source_iv` gives a contract without a source IV the IV (and greeks) another chain source sent for
the same contract in the same session, labelled with that source (a fallback for contracts without a price).
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any, Callable, Iterable, Mapping

from .iv_rule import COMPUTED, FROM_LAST as COMPUTED_LAST, FROM_MID as COMPUTED_MID, is_computed  # noqa: F401

OptionContract = Any   # a models.OptionContract-like frozen dataclass (expiry, strike, right, bid, ask, last, ...)


GREEKS = ("delta", "gamma", "theta", "vega")


def borrow_source_iv(contracts: Iterable[OptionContract], stored: Mapping[str, Mapping],
                     source: str | None) -> list[OptionContract]:
    """Contracts without a source IV take it from `stored` ({osi: {iv, delta, gamma, theta, vega, iv_source,
    greeks_source, source}}: another source's source-given values of the same session), and its greeks when they
    have none, keeping that source's labels. Rows of `source` itself are not borrowed."""
    out = []
    for c in contracts:
        s = stored.get(c.osi)
        if c.iv or s is None or s.get("source") == source or not s.get("iv"):
            out.append(c)
            continue
        greeks = {k: s[k] for k in GREEKS} if c.delta is None and s.get("delta") is not None else {}
        out.append(replace(c, iv=s["iv"], iv_source=s["iv_source"],
                           **({**greeks, "greeks_source": s["greeks_source"]} if greeks else {})))
    return out


def adopt_source_iv(served: Iterable[OptionContract], donor: Iterable[OptionContract]) -> list[OptionContract]:
    """The `served` contracts without an IV, with the IV a `donor` chain's source gave for the same contract (and the
    donor's source greeks with it, when it has them): the fallback of contracts without a price (an IV solved from a
    price is never replaced by a source's field). Only the changed contracts are returned."""
    given = {c.osi: c for c in donor if c.iv and c.iv_source and not is_computed(c.iv_source)}
    out = []
    for c in served:
        d = given.get(c.osi)
        if d is None or c.iv:
            continue
        greeks = ({**{k: getattr(d, k) for k in GREEKS}, "greeks_source": d.greeks_source}
                  if d.delta is not None and d.greeks_source and not is_computed(d.greeks_source) else {})
        out.append(replace(c, iv=d.iv, iv_source=d.iv_source, **greeks))
    return out


def fill_iv_greeks(contracts: Iterable[OptionContract], *, spot: float | None, asof: datetime, r: float, q: float,
                   source: str | None, underlying_at: Callable[[datetime], float | None] | None = None
                   ) -> list[OptionContract]:
    """`contracts` with IV and greeks by the IV rule (analytics/iv_rule.py, through ChainArrays: the one
    implementation), source values labelled `source`. `asof`: when the prices were current (the session's close for an
    after-hours or weekend snapshot); `spot`: the underlying price then. A contract with its own `quote_ts` (a delayed
    option quote) is valued at that time (capped at `asof`) and at the underlying price then (`underlying_at`: the
    1-minute bars), else at `spot` (the chain's own underlying quote). Each contract keeps its quote's time and
    underlying (`quote_ts`, `quote_underlying`) so a later read solves the same IV."""
    rows = list(contracts)
    if not rows:
        return []
    found: dict[datetime, float | None] = {}

    def spot_at(c: OptionContract) -> tuple[datetime, float | None]:
        if c.quote_ts is None or c.quote_ts >= asof:
            return asof, spot
        if c.quote_ts not in found:
            found[c.quote_ts] = underlying_at(c.quote_ts) if underlying_at is not None else None
        return c.quote_ts, found[c.quote_ts] if found[c.quote_ts] is not None else spot

    labelled = []
    for c in rows:
        at, s = spot_at(c)
        labelled.append(replace(c, iv_source=(c.iv_source or source) if c.iv else None,
                                greeks_source=(c.greeks_source or source) if c.delta is not None else None,
                                quote_ts=at, quote_underlying=s if s is not None and s > 0 else None))
    from .chain import ChainArrays
    ca = ChainArrays.from_contracts(labelled, spot if spot and spot > 0 else float("nan"), asof, r=r, q=q)
    done = {c.osi: c for c in ca.src}
    return [done.get(c.osi, c) for c in labelled]
