"""Strategy calculator (CalcRequest -> CalcResult) and strategy templates.

Leg IVs follow the IV rule (analytics/iv_rule.py): a pinned IV as given; else solved from the leg's price — the
stored chain's mid with the chain's IV of it (its quote's time and underlying), a price quoted at `price_at` (a delayed
quote) at the underlying price of that minute (services/underlying_at.py), any other given price (pinned, or a
real-time quote) at the current spot. Each leg says where its IV came from (`iv_from`: user | price | source, the
underlying it was solved at `iv_spot`); a leg the rule gives no IV for fails the request with code "no_iv", the leg's
index and the reason, unless it has expired.

Earnings: when the chain's next earnings reaction session (ChainArrays.next_reaction, else the event date) falls
inside the position's life, the event variance is estimated from the chain's ATM term structure
(event_vol.chain_event) and, unless the request sets earnings_crush=false, legs are valued through the IV crush
(event_vol.CrushVol). CalcResult.event reports the estimate and whether it was applied. The estimate also widens the
EV (forecast) distribution when the reaction falls before expiry_used (pricing.hv_distribution), crush on or off."""
from __future__ import annotations

import math
from dataclasses import replace
from datetime import date, datetime

from ..analytics import event_vol, iv_rule, payoff, strategies
from ..analytics.vol import atm_iv_layered
from ..analytics.pricing import Leg
from ..analytics.calendar import now_ny
from ..analytics.chain import ChainArrays
from ..models import normalize_symbol
from . import context as ctx
from .errors import BadRequest, NoChain
from .underlying_at import underlying_at

MAX_LEGS = 8
POINTS = (11, 1001)
MAX_IV_SHIFT = 0.5


def templates() -> list[dict]:
    return strategies.strategy_templates()


def _index(ca: ChainArrays) -> dict[tuple[date, float, str], int]:
    return {(ca.expiries[e], float(k), "C" if c else "P"): i
            for i, (e, k, c) in enumerate(zip(ca.exp_idx, ca.strike, ca.is_call))}


def _finite(x: float) -> float | None:
    return float(x) if x is not None and math.isfinite(x) else None


class NoIv(BadRequest):
    """An unexpired option leg whose price gives no IV (iv_rule.REASONS) -> 422 with code "no_iv", the leg's index
    and the reason: the calculator shows it at the leg (type an IV to value it)."""

    def __init__(self, index: int, what: str, reason: str):
        super().__init__(f"no IV for {what}: {reason}. Type an IV to value this leg.", code="no_iv")
        self.extra = {"leg": index, "reason": reason}


def _option_leg(ca: ChainArrays, leg: dict, index: int, now: datetime) -> tuple[Leg, dict]:
    """(the leg, its IV provenance {iv_from, iv_spot, iv_at}) by the IV rule (module doc)."""
    right, strike, expiry = leg.get("right"), leg.get("strike"), leg.get("expiry")
    if right not in ("C", "P") or strike is None or expiry is None:
        raise BadRequest("option legs need right (C|P), strike and expiry")
    i = ctx.derived(ca, "leg_index", _index).get((expiry, float(strike), right))
    what = f"{right} {strike:g} {expiry}"
    if i is None:
        raise BadRequest(f"{ca.symbol} {expiry} {right} {strike:g} is not a listed contract")
    mid = _finite(ca.mid[i])
    given = leg.get("price")
    price = given if given is not None else mid
    if price is None:
        raise BadRequest(f"no price for {what}: pass price")
    at = leg.get("price_at")
    reason = None
    if leg.get("iv") is not None:
        iv, info = float(leg["iv"]), {"iv_from": "user", "iv_spot": None, "iv_at": None}
    elif given is None:      # the stored quote: the chain's IV of it, at its quote's time and underlying
        iv = _finite(ca.iv[i])
        reason = ca.iv_reason[i] if ca.iv_reason is not None else None
        computed = ca.iv_computed is None or bool(ca.iv_computed[i])
        info = {"iv_from": None if iv is None else "price" if computed else "source",
                "iv_spot": _finite(ca.iv_spot[i]) if ca.iv_spot is not None else None, "iv_at": None}
    else:                    # a given price: at its quote's time (a delayed quote) or now
        when = at or now
        spot = underlying_at(ca.symbol, at) if at is not None else ca.spot
        T = iv_rule.years_to_expiry(expiry, when)
        iv, reason = iv_rule.leg_iv(float(price), spot, float(strike), T, ca.r, ca.q, right)
        info = {"iv_from": "price" if iv is not None else None, "iv_spot": spot, "iv_at": at}
    if iv is None and ca.dte[i] >= 0:
        raise NoIv(index, what, reason or iv_rule.NO_PRICE)
    return Leg("option", float(leg["qty"]), right, float(strike), expiry, float(price), iv, mid), {
        **info, "iv_reason": reason if iv is None else None}


def _legs(ca: ChainArrays, raw: list[dict], now: datetime) -> tuple[list[Leg], list[dict]]:
    if not 1 <= len(raw) <= MAX_LEGS:
        raise BadRequest(f"1..{MAX_LEGS} legs required")
    out, info = [], []
    for n, leg in enumerate(raw):
        if not leg.get("qty"):
            raise BadRequest("leg qty must be non-zero")
        if leg["kind"] == "stock":
            price = leg.get("price") if leg.get("price") is not None else ca.spot
            out.append(Leg("stock", float(leg["qty"]), price=float(price), mid=ca.spot))
            info.append({"iv_from": None, "iv_spot": None, "iv_at": None, "iv_reason": None})
        else:
            lg, d = _option_leg(ca, leg, n, now)
            out.append(lg)
            info.append(d)
    return out, info


def _earnings(ca: ChainArrays, legs: list[Leg], now: datetime
              ) -> tuple[date | None, event_vol.EventVol | None, str | None]:
    """(reaction session, estimate, why no estimate) of the next earnings when it falls inside the life of an option
    leg (now < reaction open <= the last option expiry), else (None, None, None)."""
    last = max((l.expiry for l in legs if l.kind == "option"), default=None)
    reaction, est, why = event_vol.chain_event(ca, now)
    if last is None or not event_vol.event_ahead(reaction, now, last):
        return None, None, None
    return reaction, est, why


def _atm_iv(ca: ChainArrays, legs: list[Leg]) -> float | None:
    """The chain's ATM IV of the legs' first option expiry (the PoP / EV(IV) distribution), None when unknown."""
    first = min((l.expiry for l in legs if l.kind == "option"), default=None)
    if first not in ca.expiries:
        return None
    atm = atm_iv_layered(ca)[0][ca.expiries.index(first)]
    return float(atm) if math.isfinite(atm) else None


def _event_block(ca: ChainArrays, reaction: date, est: event_vol.EventVol | None, reason: str | None) -> dict:
    """CalcResult.event: the earnings estimate and whether the crush was applied (reason when not)."""
    return {"earnings_date": ca.next_earnings, "reaction_date": reaction,
            "implied_move_pct": est.move if est else None, "base_iv": est.base_iv if est else None,
            "method": est.method if est else None, "expiries_used": list(est.expiries) if est else None,
            "applied": reason is None, "reason": reason}


def calculate(req: dict) -> dict:
    """CalcResult for a CalcRequest dict (dates already parsed)."""
    sym = normalize_symbol(req["symbol"])
    ca = ctx.load_chain_arrays(sym, ensure_fresh=False) or ctx.load_chain_arrays(sym)
    if ca is None:
        raise NoChain(sym, ctx.optionable(sym))
    if req.get("spot") is not None:          # the renderer's live underlying price
        ca = replace(ca, spot=float(req["spot"]))
    now = now_ny()
    legs, provenance = _legs(ca, req["legs"], now)
    shift = float(req.get("iv_shift") or 0.0)
    if abs(shift) > MAX_IV_SHIFT:
        raise BadRequest(f"iv_shift must be within ±{MAX_IV_SHIFT}")
    points = int(req.get("points") or 121)
    if not POINTS[0] <= points <= POINTS[1]:
        raise BadRequest(f"points must be {POINTS[0]}..{POINTS[1]}")
    rng = req.get("price_range")
    if rng is not None and not (0 < rng[0] < rng[1]):
        raise BadRequest("price_range must be [low, high] with 0 < low < high")
    reaction, est, why = _earnings(ca, legs, now)
    crush = req.get("earnings_crush") is not False
    vol = event_vol.CrushVol(legs, est, now) if est is not None and crush else None
    out = payoff.calculate(legs, ca.spot, now, ca.r, ca.q, hv30=ca.hv30, forecast=ca.forecast, iv_shift=shift,
                           eval_date=req.get("eval_date"), price_range=tuple(rng) if rng else None,
                           points=points, atm_iv=_atm_iv(ca, legs), asof=ca.asof, vol=vol, reaction=reaction,
                           event=est)
    if reaction is not None:
        off = None if crush else "switched off (earnings_crush=false)"
        out["event"] = _event_block(ca, reaction, est, why if est is None else off)
    else:
        out["event"] = None
    for leg, d, p in zip(legs, out["legs"], provenance):
        d.update(p)
        sp = vol.split(leg) if vol is not None else None
        d["iv_base"] = sp.base if sp else None
        d["base_floored"] = bool(sp and sp.floored)
    index = ctx.derived(ca, "leg_index", _index)
    for raw, leg in zip(req["legs"], out["legs"]):     # the contract's OSI: live quotes of the leg (renderer)
        i = index.get((raw.get("expiry"), float(raw["strike"]), raw.get("right"))) if raw["kind"] == "option" else None
        leg["osi"] = str(ca.osi[i]) if i is not None and ca.osi[i] is not None else None
    return out
