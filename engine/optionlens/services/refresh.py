"""On-demand chain refresh of one symbol from every connected chain source at once (docs/INTEGRATION.md §7).

`start` (the user opened the symbol or clicked Retry) begins a round: each connected server-side ChainSource
(Questrade) is fetched in the background here, and the IBKR bridge — fetched by the app itself, which asks it right
after starting the round — is marked pending while the bridge is connected; the bridge reports its outcome with
`report` (POST /api/ingest/refresh-result). Each chain is stored as it arrives (jobs.chains.store_chain), so the
first one is served at once and a better second one replaces it (jobs/precedence.py). `status` is the round's
one source-neutral view: pending / ok / no_options / unavailable / failed per source, and the served chain.

A round can be of one `expiry` (the user picked a listed expiry without a stored chain): each source fetches that
expiry alone, strikes within ±`moneyness` (analytics/expiries.band: wider for far expiries, from the stored ATM IV
term structure), and stores it for that expiry only (jobs.chains.refresh_expiry); the app asks the bridge for the same
expiry and band. Rounds of the symbol and of each of its expiries are separate.

Rounds live in memory (they are about the last minutes only)."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from typing import Literal

from ..analytics import expiries as expiries_a
from ..analytics import vol
from ..analytics.calendar import now_ny, year_fraction_to_expiry
from ..jobs import chains, ondemand
from ..models import normalize_symbol
from ..net import FetchError
from ..repo import metrics as metrics_repo
from ..repo import options as options_repo
from ..sources import chain_source
from . import context as ctx
from . import system
from .errors import BadRequest

log = logging.getLogger(__name__)

State = Literal["pending", "ok", "no_options", "unavailable", "failed"]
IBKR = "ibkr"
FRESH_S = 120               # a source that delivered a chain this recently is not asked again
BRIDGE_TIMEOUT_S = 300      # a pending IBKR refresh without a report after this long is reported as failed
LABELS = {IBKR: "IBKR", "questrade": "Questrade"}


@dataclass
class Attempt:
    state: State
    at: datetime
    message: str | None = None       # what happened / what to do, in full
    waiting_for: str | None = None   # IBKR "unavailable": "contract-server" | "market-hours"
    reason: str | None = None        # failed: the short form, e.g. "403 code 1016 (missing market-data permission)"


@dataclass
class Round:
    started_at: datetime
    attempts: dict[str, Attempt] = field(default_factory=dict)
    moneyness: float | None = None   # a round of one expiry: its strike band (± fraction of spot)


Key = tuple[str, date | None]   # (symbol, expiry: None = the symbol's chain)
_rounds: dict[Key, Round] = {}
_tasks: set[asyncio.Task] = set()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def label(source: str) -> str:
    return LABELS.get(source, source)


def _recent_ok(prev: Round | None, source: str, now: datetime) -> Attempt | None:
    a = prev.attempts.get(source) if prev else None
    return a if a is not None and a.state == "ok" and (now - a.at).total_seconds() < FRESH_S else None


def _pending(r: Round) -> bool:
    return any(a.state == "pending" for a in r.attempts.values())


async def start(symbol: str, expiry: date | None = None) -> dict:
    """Begin a refresh round of `symbol`, or of one of its listed `expiry` (a round still pending is joined, not
    repeated). Raises UnknownSymbol; BadRequest for an expiry no source lists."""
    sym = normalize_symbol(symbol)
    await ondemand.visit(sym)
    key = (sym, expiry)
    now = _now()
    prev = _rounds.get(key)
    if prev is not None and _pending(prev) and (now - prev.started_at).total_seconds() < BRIDGE_TIMEOUT_S:
        return await asyncio.to_thread(status, sym, expiry)
    r = Round(now, moneyness=None if expiry is None else await asyncio.to_thread(expiry_band, sym, expiry))
    if (await asyncio.to_thread(system.bridge))["connected"]:
        r.attempts[IBKR] = Attempt("pending", now)
    for src in chain_source.server_sources():
        if not src.connected():
            continue   # not set up: not part of the round
        if (ok := _recent_ok(prev, src.name, now)) is not None:
            r.attempts[src.name] = ok
            continue
        why = src.unavailable()
        if why is not None:   # set up but unusable (needs attention, token expired, login failing): say why
            r.attempts[src.name] = Attempt("failed", now, why, reason=src.problem())
            continue
        r.attempts[src.name] = Attempt("pending", now)
        task = asyncio.get_running_loop().create_task(_fetch(sym, src, r, expiry))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    _rounds[key] = r
    return await asyncio.to_thread(status, sym, expiry)


def expiry_band(sym: str, expiry: date) -> float:
    """The strike band of one expiry fetched on demand (analytics/expiries.band): its time to expiry and the ATM IV of
    the stored expiry nearest to it (else the symbol's latest IV30). BadRequest unless a source lists the expiry or a
    chain of it is stored."""
    now = now_ny()
    today = now.date()
    if expiry < today or expiry not in {*options_repo.listed_expiries(sym, today), *options_repo.expiries(sym)}:
        raise BadRequest(f"{expiry} is not a listed expiry for {sym}")
    iv = None
    ca = ctx.load_chain_arrays(sym, ensure_fresh=False)
    if ca is not None:
        term = [(abs((e - expiry).days), a["atm_iv"]) for e, a in zip(ca.expiries, vol.atm_iv_by_expiry(ca))
                if a["atm_iv"]]
        iv = min(term)[1] if term else None
    if iv is None:
        iv = (metrics_repo.get_metrics(sym) or {}).get("iv30")
    return expiries_a.band(year_fraction_to_expiry(expiry, now), iv)


async def _fetch(sym: str, src: chain_source.ChainSource, r: Round, expiry: date | None) -> None:
    try:
        if expiry is None:
            snap = await chains.refresh_chain(src, sym, monthlies=True)
            a = Attempt("ok" if snap is not None else "no_options", _now())
        else:
            snap = await chains.refresh_expiry(src, sym, expiry, r.moneyness or expiries_a.BASE_BAND)
            a = Attempt("ok", _now()) if snap is not None else \
                Attempt("unavailable", _now(), f"{label(src.name)} does not list {sym} {expiry}")
    except chain_source.NotListed:
        a = Attempt("unavailable", _now(), f"{label(src.name)} does not list {sym}")
    except FetchError as e:
        reason = chains.failure_reason(e)
        if getattr(e, "kind", None) == "entitlement":   # the source may not quote it (not in the user's data package)
            a = Attempt("unavailable", _now(), f"{label(src.name)}: {getattr(e, 'meaning', reason)}", reason=reason)
        else:
            a = Attempt("failed", _now(), getattr(e, "attention", None) or reason, reason=reason)
    except Exception as e:  # noqa: BLE001 - reported, never raised into the loop
        log.exception("refresh %s%s from %s failed", sym, f" {expiry}" if expiry else "", src.name)
        a = Attempt("failed", _now(), chains.failure_reason(e), reason=chains.failure_reason(e))
    r.attempts[src.name] = a
    if a.state == "ok":
        ctx.invalidate()


BRIDGE_STATES: dict[str, State] = {"pending": "pending", "refreshed": "ok", "fresh": "ok", "no-options": "no_options",
                                   "unavailable": "unavailable", "failed": "failed"}


def report(symbol: str, source: str, result: str, message: str | None = None, waiting_for: str | None = None,
           expiry: date | None = None) -> dict:
    """A client source's state for the current round of the symbol (or of its `expiry`): "pending" when the bridge
    accepted the refresh, then its outcome (RefreshResult status). A report without a current round starts one."""
    sym = normalize_symbol(symbol)
    now = _now()
    r = _rounds.get((sym, expiry))
    if r is None or (now - r.started_at).total_seconds() >= BRIDGE_TIMEOUT_S:
        r = _rounds[(sym, expiry)] = Round(now)
    r.attempts[source] = Attempt(BRIDGE_STATES[result], now, message, waiting_for)
    return status(sym, expiry)


def status(symbol: str, expiry: date | None = None) -> dict:
    """GET /api/symbol/{sym}/refresh[?expiry=]: {symbol, expiry, moneyness, started_at, pending, sources: [{name, state,
    message, waiting_for, reason, at}], served: {source, fetched_at, delayed} | null}; `served` is the stored chain's (of
    `expiry` alone for an expiry round, which also gives its strike band `moneyness`). Without a round: no sources,
    pending false."""
    sym = normalize_symbol(symbol)
    now = _now()
    r = _rounds.get((sym, expiry))
    if r is not None:
        a = r.attempts.get(IBKR)
        if a is not None and a.state == "pending" and (now - a.at).total_seconds() >= BRIDGE_TIMEOUT_S:
            r.attempts[IBKR] = Attempt("failed", now, f"IBKR did not answer within {BRIDGE_TIMEOUT_S // 60} min")
    q = options_repo.latest_quality(sym, None if expiry is None else [expiry])
    return {
        "symbol": sym, "expiry": expiry, "moneyness": r.moneyness if r else None,
        "started_at": r.started_at if r else None, "pending": bool(r and _pending(r)),
        "sources": [{"name": n, **asdict(a)} for n, a in sorted((r.attempts if r else {}).items())],
        "served": None if q is None else {"source": q["source"], "fetched_at": q["fetched_at"], "delayed": q["delayed"]},
    }
