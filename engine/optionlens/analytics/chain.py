"""ChainArrays: one symbol's option chain as column arrays (the shared input of vol, chain metrics
and strategy screeners).

Rows are sorted by (expiry, strike, right) with calls before puts at equal strike. Missing numbers
are NaN. ``mid`` follows SPEC §3: (bid+ask)/2 when both > 0, else last (NaN if neither).
``t`` is the BSM year fraction to 16:00 ET on expiry (calendar.year_fraction_to_expiry); ``dte``
is calendar days from the as-of date (New York) to expiry.
"""
from __future__ import annotations

from dataclasses import dataclass, fields, replace
from datetime import date, datetime
from typing import Any, Callable, Iterable, Iterator, Sequence

import numpy as np

from . import bs, iv_rule, markets
from .calendar import NY, year_fraction_to_expiry
from .vol_forecast import VolForecast


def _finite_list(a: np.ndarray) -> list[float | None]:
    """Each element as a float, None where not finite."""
    a = np.asarray(a, dtype=float)
    return np.where(np.isfinite(a), a, None).tolist()


class LazyRows:
    """A chain's source contract rows (ChainArrays.src), built on first access: most requests read only the arrays,
    and building ~10k row objects is most of a chain load. Indexing, slicing and iteration as the built object array
    (a race builds them twice, the same rows)."""

    __slots__ = ("_build", "_rows")

    def __init__(self, build: Callable[[], np.ndarray]):
        self._build: Callable[[], np.ndarray] | None = build
        self._rows: np.ndarray | None = None

    def rows(self) -> np.ndarray:
        if self._rows is None:
            build = self._build
            if build is not None:
                self._rows = build()
                self._build = None
        return self._rows  # type: ignore[return-value]

    def __getitem__(self, i: Any) -> Any:
        return self.rows()[i]

    def __iter__(self) -> Iterator[Any]:
        return iter(self.rows())

    def __len__(self) -> int:
        return len(self.rows())


_FIELD_NAMES: dict[type, tuple[str, ...]] = {}


def _with(c: Any, **changes: Any) -> Any:
    """dataclasses.replace for a dataclass whose fields are all init fields, without its per-call introspection (a
    chain rebuilds ~10k rows)."""
    cls = type(c)
    names = _FIELD_NAMES.get(cls)
    if names is None:
        names = _FIELD_NAMES[cls] = tuple(f.name for f in fields(cls))
    return cls(*[changes[k] if k in changes else getattr(c, k) for k in names])


@dataclass(frozen=True, eq=False)
class ChainArrays:
    symbol: str
    spot: float
    asof: datetime
    r: float
    q: float
    hv30: float | None
    iv_rank: float | None
    next_earnings: date | None
    expiries: tuple[date, ...]      # unique, ascending
    exp_idx: np.ndarray             # int index into expiries, per row
    strike: np.ndarray
    is_call: np.ndarray             # bool
    bid: np.ndarray
    ask: np.ndarray
    last: np.ndarray
    mid: np.ndarray
    volume: np.ndarray              # float (0 when missing)
    oi: np.ndarray                  # float (0 when missing)
    iv: np.ndarray                  # NaN when unknown
    delta: np.ndarray
    gamma: np.ndarray
    theta: np.ndarray
    vega: np.ndarray
    t: np.ndarray                   # years to expiry
    dte: np.ndarray                 # int calendar days
    osi: np.ndarray                 # object: OSI codes (None when not supplied)
    src: "np.ndarray | LazyRows"     # object: the source contract rows (None when not supplied; LazyRows)
    next_reaction: date | None = None   # expected reaction session of the next earnings (timing-aware)
    iv_computed: np.ndarray | None = None   # bool: the row's IV was solved from its price (iv_rule); None = none
    iv_spot: np.ndarray | None = None       # the underlying price the row's IV was solved at (its quote's time)
    iv_t: np.ndarray | None = None          # years to expiry from the row's quote's time (the IV's T)
    iv_reason: np.ndarray | None = None     # object: why a row has no IV (iv_rule.REASONS), else None
    vol_forecast: VolForecast | None = None  # the symbol's fitted volatility forecast (services/vol_forecast.py)
    flow_buy: np.ndarray | None = None      # customer buys per row over the flow window (analytics/flow.py; GEX)
    flow_sell: np.ndarray | None = None     # customer sells per row (NaN: no flow recorded)

    @property
    def forecast(self) -> VolForecast:
        """The volatility forecast of EV (forecast): the fitted one, else trailing HV30."""
        return self.vol_forecast or VolForecast.trailing(self.hv30)

    def __len__(self) -> int:
        return len(self.strike)

    @property
    def asof_date(self) -> date:
        return self.asof.astimezone(NY).date() if self.asof.tzinfo else self.asof.date()

    @property
    def exp_t(self) -> np.ndarray:
        """Year fraction per unique expiry."""
        out = np.full(len(self.expiries), np.nan)
        out[self.exp_idx] = self.t
        return out

    @property
    def exp_dte(self) -> np.ndarray:
        out = np.zeros(len(self.expiries), dtype=int)
        out[self.exp_idx] = self.dte
        return out

    def earnings_before_expiry(self) -> np.ndarray:
        """bool per unique expiry: the next earnings REACTION session falls between the as-of date
        and that expiry (an amc report on expiry day reacts after it, so it does not count). Falls
        back to the event date when no reaction day is known."""
        ev = self.next_reaction or self.next_earnings
        return np.array([ev is not None and self.asof_date <= ev <= e for e in self.expiries], dtype=bool)

    def iv_layer(self, computed: bool) -> "ChainArrays":
        """This chain with only the IVs solved from prices (computed=True) or only the sources' fallback IVs (False);
        the other rows' IV is NaN. IV metrics are computed on one layer at a time, never on a mix (vol.atm_iv_layered)."""
        flag = self.iv_computed if self.iv_computed is not None else np.zeros(len(self), dtype=bool)
        return replace(self, iv=np.where(flag == computed, self.iv, np.nan))

    def expiry_slices(self) -> list[slice]:
        """Contiguous row slice per unique expiry (rows are expiry-sorted)."""
        bounds = np.searchsorted(self.exp_idx, np.arange(len(self.expiries) + 1))
        return [slice(int(bounds[i]), int(bounds[i + 1])) for i in range(len(self.expiries))]

    @classmethod
    def from_columns(cls, *, expiry: Sequence[date], strike, right, bid, ask, last, volume, oi, iv,
                     delta, gamma, theta, vega, spot: float, asof: datetime, symbol: str = "",
                     osi: Sequence[str] | None = None, src: Sequence[Any] | None = None,
                     r: float = 0.0, q: float = 0.0, hv30: float | None = None,
                     iv_rank: float | None = None, next_earnings: date | None = None,
                     next_reaction: date | None = None, iv_source: Sequence[str | None] | None = None,
                     last_ts: Sequence[Any] | None = None, quote_ts: Sequence[Any] | None = None,
                     quote_underlying: Sequence[float | None] | None = None) -> "ChainArrays":
        """Build from column sequences (e.g. a DB result). ``right`` holds "C"/"P"; None entries
        become NaN (volume/oi: 0); iv <= 0 means unknown. ``src`` (optional) are the source rows used
        by OptionRow outputs (chainmetrics.top_contracts / oi_changes).

        IV and greeks follow the IV rule (analytics/iv_rule.py): each row's IV is solved from its price at the
        underlying price and time of its quote (``quote_ts`` / ``quote_underlying``: None = the as-of time and
        ``spot``; a quote time without an underlying price gives no IV), its greeks computed from that IV. A given ``iv``
        labelled engine-computed by ``iv_source`` is the rule's own, solved where its inputs were known (ingest, the
        live hub: computed_iv / services/live_iv.py): kept with its greeks. Another given ``iv`` (a source's) is used
        only for a row without a price. ``src`` rows carry the same IV, greeks and labels."""
        exp_list = list(expiry)
        expiries = tuple(sorted(set(exp_list)))
        pos = {e: i for i, e in enumerate(expiries)}
        exp_idx = np.array([pos[e] for e in exp_list], dtype=int)

        def col(x):
            a = np.asarray(x, dtype=object) if not isinstance(x, np.ndarray) or x.dtype == object else x
            if a.dtype == object:
                return np.array([np.nan if v is None else float(v) for v in a], dtype=float)
            return a.astype(float)

        k = col(strike)
        n = len(k)
        is_call = np.asarray([str(v).upper() == "C" for v in right], dtype=bool)
        order = np.lexsort((~is_call, k, exp_idx))
        asof_day = asof.astimezone(NY).date() if asof.tzinfo else asof.date()
        exp_t = np.array([year_fraction_to_expiry(e, asof) for e in expiries])
        exp_dte = np.array([(e - asof_day).days for e in expiries], dtype=int)
        bid_a, ask_a, last_a = col(bid)[order], col(ask)[order], col(last)[order]
        both = (bid_a > 0) & (ask_a > 0)
        given_iv = col(iv)[order]
        labels = np.array([None] * n if iv_source is None else list(iv_source), dtype=object)[order] if n else \
            np.zeros(0, dtype=object)
        osi_a = np.empty(n, dtype=object)
        if osi is not None:
            osi_a[:] = list(osi)
        ei = exp_idx[order]
        k_o, call_o, vol_o = k[order], is_call[order], np.nan_to_num(col(volume)[order])

        # the IV rule: price, its quote's time and underlying, T from that time (per distinct time / expiry)
        when, qi = iv_rule.times(None if quote_ts is None else np.asarray(quote_ts, dtype=object)
                                 if not isinstance(quote_ts, np.ndarray) else quote_ts, n)
        qi = qi[order]
        qu = col(quote_underlying)[order] if quote_underlying is not None else np.full(n, np.nan)
        dated = np.array([t is not None for t in when])[qi] if n else np.zeros(0, bool)
        S_q = np.where(dated, qu, spot) if n else np.zeros(0)
        pair, back = np.unique(ei * len(when) + qi, return_inverse=True) if n else (np.zeros(0, int), np.zeros(0, int))
        T_q = np.array([iv_rule.years_to_expiry(expiries[p // len(when)], when[p % len(when)] or asof)
                        for p in pair], dtype=float)[back.reshape(-1)] if n else np.zeros(0)
        try:
            cal = markets.calendar_for(symbol) if symbol else markets.calendar_for("SPY")
        except Exception:  # noqa: BLE001 - an unknown market: the US calendar
            cal = markets.calendar_for("SPY")
        start = iv_rule.session_start(asof, cal)
        lts = (np.asarray(last_ts) if isinstance(last_ts, np.ndarray) else np.array(list(last_ts), dtype=object))[order] \
            if last_ts is not None and n else None
        computed = np.array([iv_rule.is_computed(v) for v in labels], dtype=bool) if n else np.zeros(0, bool)
        rule_iv, rule_label, reason = iv_rule.chain_ivs(
            bid_a, ask_a, last_a, np.where(~computed & (given_iv > 0), given_iv, np.nan), S_q, k_o, T_q, r, q,
            call_o, volume=vol_o, last_ts=lts, session_start=start)
        # an IV the rule already solved where its inputs were known (ingest, the live hub) is kept as stored
        kept = computed & (given_iv > 0)
        rule_iv = np.where(kept, given_iv, rule_iv)
        rule_label = np.where(kept, labels, rule_label).astype(object) if n else rule_label
        reason = np.where(kept, None, reason).astype(object) if n else reason
        from_price = np.array([v in (iv_rule.FROM_MID, iv_rule.FROM_LAST) for v in rule_label], dtype=bool)
        given_g = {g: col(x)[order] for g, x in (("delta", delta), ("gamma", gamma), ("theta", theta), ("vega", vega))}
        has_src_greeks = np.isfinite(given_g["delta"]) & (kept | ~from_price) & np.isfinite(rule_iv)
        live = np.isfinite(rule_iv) & (T_q > 0)
        g = bs.greeks(np.where(live, S_q, 1.0), k_o, np.where(live, T_q, 1.0), r, q, np.where(live, rule_iv, 0.2),
                      call_o) if n else {x: np.zeros(0) for x in given_g}
        greeks = {x: np.where(has_src_greeks, given_g[x], np.where(live, np.asarray(g[x], dtype=float), np.nan))
                  for x in given_g}
        out_labels = np.where(rule_label == "source", labels, rule_label) if n else labels
        def rows() -> np.ndarray:
            """The source rows in chain order with the rule's IV, greeks and labels (built on first use: LazyRows)."""
            src_a = np.empty(n, dtype=object)
            src_a[:] = list(src() if callable(src) else src)
            src_a = src_a[order]
            # the per-row values as Python lists once (finite floats, else None), then each row rebuilt with them
            has_iv = np.isfinite(rule_iv).tolist()
            iv_l = _finite_list(rule_iv)
            g_l = {x: _finite_list(greeks[x]) for x in greeks}
            src_g, live_l, lab_l, why_l = has_src_greeks.tolist(), live.tolist(), list(out_labels), list(reason)
            for i in range(n):
                c = src_a[i]
                if c is None or not hasattr(c, "iv_reason"):
                    continue
                gs = (getattr(c, "greeks_source", None) or iv_rule.COMPUTED if src_g[i] else
                      iv_rule.COMPUTED if live_l[i] else None)
                src_a[i] = _with(c, iv=iv_l[i], iv_source=lab_l[i] if has_iv[i] else None, iv_reason=why_l[i],
                                 greeks_source=gs, **{x: g_l[x][i] for x in g_l})
            return src_a
        src_rows = LazyRows(rows) if src is not None else np.empty(n, dtype=object)
        return cls(
            symbol=symbol, spot=float(spot), asof=asof, r=float(r), q=float(q), hv30=hv30,
            iv_rank=iv_rank, next_earnings=next_earnings, expiries=expiries, exp_idx=ei,
            strike=k_o, is_call=call_o, bid=bid_a, ask=ask_a, last=last_a,
            mid=np.where(both, (bid_a + ask_a) / 2.0, last_a),
            volume=vol_o, oi=np.nan_to_num(col(oi)[order]),
            iv=rule_iv, delta=greeks["delta"], gamma=greeks["gamma"], theta=greeks["theta"], vega=greeks["vega"],
            t=exp_t[ei] if n else np.zeros(0), dte=exp_dte[ei] if n else np.zeros(0, int),
            osi=osi_a[order], src=src_rows, next_reaction=next_reaction,
            iv_computed=from_price, iv_spot=S_q, iv_t=T_q, iv_reason=reason,
        )

    @classmethod
    def from_contracts(cls, contracts: Iterable[Any], spot: float, asof: datetime, *,
                       symbol: str | None = None, **kw) -> "ChainArrays":
        """Build from OptionContract-like rows (attribute access: osi, expiry, strike, right, bid,
        ask, last, volume, oi, iv, delta, gamma, theta, vega). Keyword args as from_columns."""
        rows = list(contracts)
        cols = {name: [getattr(c, name, None) for c in rows]
                for name in ("expiry", "strike", "right", "bid", "ask", "last", "volume", "oi", "iv",
                             "delta", "gamma", "theta", "vega", "osi", "iv_source", "last_ts", "quote_ts",
                             "quote_underlying")}
        return cls.from_columns(**cols, spot=spot, asof=asof, src=rows,
                                symbol=symbol or (rows[0].symbol if rows else ""), **kw)

    @classmethod
    def from_snapshot(cls, chain, now: datetime | None = None, **kw) -> "ChainArrays":
        """Build from a ChainSnapshot (spot = quote.price, as-of = now or chain.fetched_at)."""
        return cls.from_contracts(chain.contracts, chain.quote.price, now or chain.fetched_at,
                                  symbol=chain.quote.symbol, **kw)


def option_row(c: Any, spot: float) -> dict:
    """OptionRow (types.ts) from an OptionContract-like row."""
    mid = getattr(c, "mid", None)
    if mid is None and not hasattr(type(c), "mid"):
        b, a = c.bid, c.ask
        mid = (b + a) / 2.0 if b and a and b > 0 and a > 0 else c.last
    itm = (c.strike < spot) if c.right == "C" else (c.strike > spot)
    return {
        "osi": c.osi, "expiry": c.expiry, "strike": float(c.strike), "right": c.right,
        "bid": c.bid, "ask": c.ask, "mid": mid, "last": c.last, "change": c.change,
        "volume": None if c.volume is None else int(c.volume), "oi": None if c.oi is None else int(c.oi), "iv": c.iv,
        "delta": c.delta, "gamma": c.gamma, "theta": c.theta, "vega": c.vega, "rho": c.rho,
        "theo": c.theo, "itm": bool(itm),
        "last_ts": getattr(c, "last_ts", None), "iv_source": getattr(c, "iv_source", None),
        "greeks_source": getattr(c, "greeks_source", None), "iv_reason": getattr(c, "iv_reason", None),
    }
