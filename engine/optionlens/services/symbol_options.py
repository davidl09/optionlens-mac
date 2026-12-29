"""Per-symbol option payloads (types.ts): Chain, Activity, OpenInterest, ContractHistory,
ImpliedMoves, StraddleInfo, TradeIdeas."""
from __future__ import annotations

import re
from datetime import date

import numpy as np

from ..analytics import chainmetrics as cm
from ..analytics import optbacktest, stats, strategies
from ..analytics.chain import ChainArrays, option_row
from ..analytics.markets import calendar_for
from ..analytics.roots import pm_code
from ..jobs._util import after_session
from ..repo import metrics as metrics_repo
from ..repo import options as options_repo
from . import context as ctx
from .symbol_earnings import next_reaction_date
from .errors import BadRequest, ExpiryNotStored, NoChain, NotFound

ALL = "all"
OSI_RE = re.compile(r"^([A-Z0-9.]+?)(\d{2})(\d{2})(\d{2})([CP])(\d{8})$")


def require_chain(symbol: str, ensure_fresh: bool = True) -> ChainArrays:
    """The symbol's ChainArrays, or NoChain when the symbol is known but no chain is stored."""
    sym = ctx.refresh(symbol)["symbol"] if ensure_fresh else symbol
    ca = ctx.load_chain_arrays(sym, ensure_fresh=False)
    if ca is None:
        raise NoChain(sym, ctx.optionable(sym))
    return ca


def parse_expiry(ca: ChainArrays, raw: str | None, default: date | None, allow_all: bool = False) -> date | None:
    """Expiry query param -> stored expiry (``default`` when omitted, None for 'all'); ExpiryNotStored for a listed
    expiry without a stored chain, BadRequest for anything else."""
    if raw is None or raw == "":
        return default
    if allow_all and raw == ALL:
        return None
    try:
        d = date.fromisoformat(raw)
    except ValueError:
        raise BadRequest(f"expiry must be YYYY-MM-DD{' or all' if allow_all else ''}") from None
    if d not in ca.expiries:
        if d in options_repo.listed_expiries(ca.symbol, ca.asof_date):
            raise ExpiryNotStored(ca.symbol, d)
        raise BadRequest(f"{d} is not a listed expiry for {ca.symbol}")
    return d


def nearest_expiry(ca: ChainArrays) -> date:
    """First expiry on/after the chain's as-of date."""
    return next((e for e in ca.expiries if e >= ca.asof_date), ca.expiries[-1])


def expiry_infos(ca: ChainArrays) -> list[dict]:
    """ExpiryInfo of the stored expiries (volume and OI of every root: ctx.all_roots)."""
    return ctx.derived(ca, "expiry_infos", lambda c: _with_all_roots(cm.expiry_infos(c), ctx.all_roots(c)))


def _with_all_roots(infos: list[dict], full: ChainArrays) -> list[dict]:
    """`infos` with the volume and OI counts of `full` (an index's AM and PM contracts together)."""
    out = []
    for e in infos:
        on = full.exp_idx == full.expiries.index(e["expiry"])
        c, p = on & full.is_call, on & ~full.is_call
        out.append({**e, "call_volume": int(full.volume[c].sum()), "put_volume": int(full.volume[p].sum()),
                    "call_oi": int(full.oi[c].sum()), "put_oi": int(full.oi[p].sum())})
    return out


UNSTORED = {"atm_iv": None, "atm_iv_computed": False, "straddle": None, "call_volume": None, "put_volume": None,
            "call_oi": None, "put_oi": None}


def expiry_list(ca: ChainArrays, full: ChainArrays | None = None) -> list[dict]:
    """ExpiryInfo of every expiry the chain sources list for the symbol, ascending (docs/INTEGRATION.md §6
    "Expiries"): the stored ones (`stored` true, `fetched_at` and `source` of that expiry's chain) and the listed ones
    without a stored chain (`stored` false, null figures; picking one fetches it: POST /refresh?expiry=). `full`: the
    contracts to count volume and OI on, when `ca` is not a chain ctx.all_roots knows."""
    sources = options_repo.expiry_sources(ca.symbol)
    have = [{**e, "stored": True, "fetched_at": sources.get(e["expiry"], {}).get("fetched_at"),
             **({"source": src} if (src := sources.get(e["expiry"], {}).get("source")) else {})}
            for e in (expiry_infos(ca) if full is None else _with_all_roots(cm.expiry_infos(ca), full))]
    stored = {e["expiry"] for e in have}
    cal = calendar_for(ca.symbol)
    rest = [{"expiry": d, "dte": (d - ca.asof_date).days, "is_monthly": cal.is_monthly_expiry(d), **UNSTORED,
             "stored": False, "fetched_at": None}
            for d in options_repo.listed_expiries(ca.symbol, ca.asof_date) if d not in stored]
    return sorted(have + rest, key=lambda e: e["expiry"])


def _prior_oi(ca: ChainArrays) -> tuple[date | None, dict[str, int] | None]:
    """(the symbol's own latest EOD date before the chain, its {osi: oi}); (None, None) without one,
    so no OI change is shown (never the full OI as 'change'). An archive from before AM index contracts had their own
    code: theirs is read from the PM code where that was the AM contract, else their change is unknown and shown as 0."""
    d = options_repo.prior_eod_date(ca.asof_date, ca.symbol)
    if d is None:
        return None, None
    prior = options_repo.prior_oi(ca.asof_date, ca.symbol)
    if not any(pm_code(o) for o in prior):
        old = ctx.old_codes(ca)
        for o, oi in zip(ca.osi, ca.oi):
            if o and pm_code(o):
                prior[o] = prior.get(old.get(o, ""), int(oi))
    return d, prior


# ----------------------------------------------------------------------------- chain
def chain(symbol: str, expiry: str | None = None) -> dict:
    ca = require_chain(symbol)
    exp = parse_expiry(ca, expiry, nearest_expiry(ca))
    sl = ca.expiry_slices()[ca.expiries.index(exp)]
    rows = [option_row(c, ca.spot) for c in ca.src[sl]]
    served = options_repo.expiry_sources(ca.symbol).get(exp, {})
    fetched = served.get("fetched_at")
    return {
        "symbol": ca.symbol, "underlying": ctx.quote_dict(ca.symbol), "asof": fetched or ca.asof,
        "expiries": expiry_list(ca), "expiry": exp,
        "strikes": sorted({r["strike"] for r in rows}),
        "calls": [r for r in rows if r["right"] == "C"], "puts": [r for r in rows if r["right"] == "P"],
        "delayed": bool(served.get("delayed")),
        # collected after the session's close (IBKR frozen data)
        "after_hours": after_session(fetched or ca.asof),
        **_contract_listing(ca.symbol), **({"source": served["source"]} if served.get("source") else {}),
    }


def source_info(symbol: str) -> dict:
    """Chain.source: who supplied the stored chain ("ibkr", "questrade", ...), when known."""
    src = options_repo.latest_source(symbol)
    return {"source": src} if src else {}


def _contract_listing(symbol: str) -> dict:
    """Chain.contracts_from_cache / contracts_listed_at: the client built the chain from a contract list it saved
    earlier (IBKR's contract server was unavailable), listed at that time."""
    listed = options_repo.latest_contracts_listed_at(symbol)
    return {"contracts_from_cache": listed is not None, "contracts_listed_at": listed}


# ----------------------------------------------------------------------------- activity / OI
def _flow_history(symbol: str) -> list[dict]:
    h = metrics_repo.history(symbol, cols=["call_volume", "put_volume", "call_oi", "put_oi"])
    keys = ("call_volume", "put_volume", "call_oi", "put_oi")
    return [{"date": ctx.as_date(d), **{k: ctx.num(h[k][i]) for k in keys}} for i, d in enumerate(h["date"])]


def activity(symbol: str, expiry: str | None = None) -> dict:
    priced = require_chain(symbol)
    ca = ctx.all_roots(priced)
    exp = parse_expiry(ca, expiry, None, allow_all=True)
    _, prior = _prior_oi(ca)
    t = cm.flow_totals(ca)
    return {
        "symbol": ca.symbol, "asof": ca.asof, "expiry": exp,
        "by_expiry": expiry_infos(priced),
        "by_strike": cm.by_strike(ca, exp, prior),
        "top_contracts": cm.top_contracts(ca, 20),
        "totals": {"call_volume": t["call_volume"], "put_volume": t["put_volume"], "call_oi": t["call_oi"],
                   "put_oi": t["put_oi"],
                   "pc_volume": t["put_volume"] / t["call_volume"] if t["call_volume"] else None,
                   "pc_oi": t["put_oi"] / t["call_oi"] if t["call_oi"] else None,
                   "call_premium": t["call_premium"], "put_premium": t["put_premium"]},
        "moneyness": {f"{s}_{b}": t[f"{s}_vol_{b}"] for s in ("call", "put") for b in ("otm", "atm", "itm")},
        "history": _flow_history(ca.symbol),
    }


def open_interest(symbol: str, expiry: str | None = None) -> dict:
    priced = require_chain(symbol)
    ca = ctx.all_roots(priced)
    exp = parse_expiry(ca, expiry, nearest_expiry(ca), allow_all=True)
    prior_date, prior = _prior_oi(ca)
    changes = cm.oi_changes(ca, prior, 20, exp) if prior is not None else {"top_increases": [], "top_decreases": []}
    return {
        "symbol": ca.symbol, "expiry": exp, "prior_date": prior_date,
        "expiries": expiry_list(priced),
        "by_strike": cm.by_strike(ca, exp, prior),
        "max_pain": ctx.derived(ca, "max_pain", cm.max_pain_all),
        **changes,
    }


def parse_osi(osi: str) -> tuple[str, date, str, float]:
    """OSI code -> (root, expiry, right, strike); BadRequest when malformed."""
    m = OSI_RE.match(osi.upper())
    if not m:
        raise BadRequest(f"malformed OSI code {osi!r}")
    root, yy, mm, dd, right, k = m.groups()
    try:
        exp = date(2000 + int(yy), int(mm), int(dd))
    except ValueError:
        raise BadRequest(f"malformed OSI code {osi!r}") from None
    return root, exp, right, int(k) / 1000.0


def contract(symbol: str, osi: str) -> dict:
    osi = osi.upper()
    _, exp, right, strike = parse_osi(osi)
    sym = ctx.refresh(symbol)["symbol"]
    ca = ctx.load_chain_arrays(sym, ensure_fresh=False)
    latest = None
    if ca is not None:
        ca = ctx.all_roots(ca)
        hit = np.nonzero(ca.osi == osi)[0]
        latest = option_row(ca.src[hit[0]], ca.spot) if len(hit) else None
    h = options_repo.eod_for_osi(osi)
    if latest is None and not len(h["date"]):
        if ca is None:
            raise NoChain(sym, ctx.optionable(sym))
        raise NotFound(f"no data for contract {osi}")
    bid, ask, last = h["bid"], h["ask"], h["last"]
    both = (bid > 0) & (ask > 0)
    mid = np.where(both, (bid + ask) / 2.0, last)
    history = [{"date": ctx.as_date(d), "bid": ctx.num(bid[i]), "ask": ctx.num(ask[i]), "mid": ctx.num(mid[i]),
                "iv": ctx.num(h["iv"][i]) if (h["iv"][i] or 0) > 0 else None,
                "volume": ctx.count(h["volume"][i]), "oi": ctx.count(h["oi"][i]),
                "delta": ctx.num(h["delta"][i]), "underlying": ctx.num(h["underlying"][i])}
               for i, d in enumerate(h["date"])]
    return {"osi": osi, "symbol": sym, "expiry": exp, "strike": strike, "right": right,
            "latest": latest, "history": history}


# ----------------------------------------------------------------------------- moves / straddle / ideas
def implied_moves(symbol: str) -> dict:
    ca = require_chain(symbol)
    return {"symbol": ca.symbol, "spot": ca.spot, "asof": ca.asof,
            "rows": cm.implied_moves(ca, next_reaction_date(ca.symbol))}


STRADDLE_BACKTEST_YEARS = 2.0


def straddle(symbol: str) -> dict:
    ca = require_chain(symbol)
    row = ctx.ensure_known(ca.symbol)
    bars_ = ctx.load_bars(ca.symbol, live=False)
    bt = optbacktest.straddle_backtest(ca.symbol, bars_, provider=ctx.DbPriceProvider(), rate=ctx.rate_fn_for(ca.symbol),
                                       div_yield=ca.q, years=STRADDLE_BACKTEST_YEARS,
                                       is_index=row["kind"] == "index") if bars_ else None
    return {"symbol": ca.symbol, "spot": ca.spot, "rows": cm.straddle_rows(ca), "backtest": bt}


# tradeable legs only; anchor |delta| 0.10–0.90 keeps out lottery tickets and deep-ITM calendars whose
# tiny, noisy debits make EV/risk meaningless
IDEA_PARAMS = strategies.ScreenParams(min_oi=50, max_spread_pct=0.20, delta_min=0.10, delta_max=0.90)


def _ideas(ca: ChainArrays) -> dict:
    bars_ = ctx.load_bars(ca.symbol, live=False)
    season = stats.seasonality(bars_, ctx.today())
    month = next((m for m in season["by_month"] if m["month"] == season["current_month"]), None)
    return strategies.rank_trade_ideas(ca, IDEA_PARAMS, n=10, seasonality=month)


def ideas(symbol: str) -> dict:
    ca = require_chain(symbol, ensure_fresh=False)
    return ctx.derived(ca, "ideas", _ideas)
