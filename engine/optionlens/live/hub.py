"""LiveHub: the engine's live-quote subsystem behind a narrow contract (docs/INTEGRATION.md §9).

- `subscribe(client_id, wanted)`: a renderer window's visible set, replacing its previous one (Registry);
- `events(client_id)`: that window's push channel (Server-Sent Event frames): `status` and coalesced `patch` events
  holding only the keys the window subscribed to; an underlying's patch carries `session`, its market's session when
  the quote arrived (live/session.py), so the renderer never needs session hours of its own;
- `publish(...)`: a driver's quotes. The Questrade driver (live/questrade.py) runs while it is usable and keeps exactly
  the union of all windows' sets live; when Questrade is unavailable (or failing) and the IBKR bridge is connected, the
  bridge is asked for snapshots of the visible symbols instead (`bridge_wants`, its pushes arrive via
  `ingested_quotes`); outside market hours nothing is fetched (`market_closed`);
- updates are coalesced: each key reaches a window at most once per TICK_S (4 per second);
- the latest live values are kept in memory and persisted every PERSIST_S (quotes_latest field-wise, the served
  option_latest rows' market fields) by the injected `persist`, so non-live views stay consistent; never archives;
- the symbols' quotes are aggregated into 1-minute bars (live/bars.py): closed ones are handed to the injected
  `store_bars` every PERSIST_S, the rest are served by `pending_bars` (the intraday charts' latest minutes);
- overnight change basis: in the overnight session (the US 23/5 trading, analytics/sessions.py) a quote belongs to the
  next trade date, so its change is measured against the regular close of the session that just closed. The injected
  `basis` reads those stored closes (in a thread, once per symbol and basis session); until it has answered for a
  symbol its overnight patches carry no change, and where no close is stored the source's own change stands;
- background symbols (live/background.py, read from the injected `background` every background.REFRESH_S): while
  Questrade is usable the driver also keeps the followed symbols live that no window shows (equity quotes only, in
  their market's session, on the same one stream), so their 1-minute bars exist before a chart opens. They never
  reach a window (patches go to the windows that subscribed), never start the driver alone outside their sessions,
  and are not asked of the IBKR bridge; their values are kept and persisted like the windows'.

No I/O here: the drivers, the bridge check, the clock, the session calendar and persistence are injected.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, AsyncIterator, Awaitable, Callable, Iterable, Literal, Mapping, Protocol

from ..models import IntradayBar
from . import background as bg
from .bars import MinuteBars
from ..analytics import sessions
from ..analytics.markets import MARKETS, market_of
from .session import Session, next_live_start, options_trade, session_at
from .subscriptions import EMPTY, Registry, Wanted, diff, for_sessions

log = logging.getLogger("optionlens.live")

TICK_S = 0.25            # coalescing window: at most 4 updates per second per key to a window
CONTROL_S = 1.0          # driver selection / status re-check
PERSIST_S = 60.0         # live values -> quotes_latest / option_latest
CLIENT_TTL_S = 30.0      # a window without an open stream this long is dropped (its set no longer kept live)
KEEPALIVE_S = 15.0       # SSE comment when nothing else was sent
FRESH_S = 30.0           # values younger than this are sent as a snapshot to a window that newly subscribes to them
STALE_MIN_S = 10.0       # live data older than max(this, 3 x the poll interval) is stale
BRIDGE_STALE_S = 30.0    # IBKR fallback: no snapshot pushed this long -> stale
FAILING_S = 30.0         # Questrade failing this long (no success) -> fall back to IBKR when it is connected
BRIDGE_INTERVAL_S = 5.0  # how often the bridge is asked to snapshot the visible symbols
MAX_BRIDGE_SYMBOLS = 50

State = Literal["live", "delayed", "connecting", "stale", "market_closed", "not_connected", "idle"]
Source = Literal["questrade", "ibkr"]
Fields = dict[str, Any]


class Driver(Protocol):
    """A live source the hub runs while it is the active one (live/questrade.py)."""
    name: str

    def usable(self) -> str | None:
        """Why it cannot fetch now (not connected, needs attention), or None."""
        ...

    def set_wanted(self, w: Wanted) -> None: ...

    def set_mode(self, mode: str) -> None:
        """The user's live mode ("stream" | "poll"), in effect at once."""
        ...

    def health(self) -> dict:
        """{ok_at: float | None (last success), error: str | None, mode: str, interval_s: float | None,
        fallback: str | None (why it polls although streaming is chosen)}"""
        ...

    def diagnostics(self) -> dict:
        """Details for Settings and the status endpoint (live/questrade.py)."""
        ...

    async def run(self) -> None:
        """Keep the wanted set live until cancelled."""
        ...


def rebased(fields: Mapping[str, Any], basis: float) -> dict[str, Any]:
    """A quote's fields with its change measured against `basis` (the previous close it is compared with)."""
    p = fields.get("price")
    ch = p - basis if p is not None else None
    return {**fields, "prev_close": basis, "change": ch, "change_pct": ch / basis if ch is not None else None}


def iso(ts: float | None) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds")


def sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


@dataclass
class Client:
    id: str
    wanted: Wanted = EMPTY
    quotes: dict[str, Fields] = field(default_factory=dict)     # pending patches, merged
    options: dict[str, Fields] = field(default_factory=dict)
    status: dict | None = None                                  # pending status event
    event: asyncio.Event = field(default_factory=asyncio.Event)
    streams: int = 0
    gone_at: float | None = None                                # last stream closed (or never opened) at


def _merge(into: dict[str, Fields], key: str, fields: Fields) -> None:
    cur = into.get(key)
    into[key] = fields if cur is None else {**cur, **fields}


_SESSION_RANK: tuple[Session, ...] = ("closed", "overnight", "extended", "regular")


class LiveHub:
    def __init__(self, questrade: Callable[[], Driver | None], bridge_connected: Callable[[], bool],
                 persist: Callable[[list[Fields], list[Fields]], Awaitable[None]] | None = None,
                 clock: Callable[[], float] = time.time, session: Callable[[datetime, str], Session] = session_at,
                 store_bars: Callable[[dict[str, list[IntradayBar]]], Awaitable[None]] | None = None,
                 background: Callable[[], Iterable[str]] | None = None,
                 basis: Callable[[list[str], datetime], Mapping[str, float]] | None = None):
        self._questrade_factory, self._bridge_connected = questrade, bridge_connected
        self._persist, self.clock, self._session_at = persist, clock, session
        self._store_bars = store_bars
        self._read_background = background
        self._background: frozenset[str] = frozenset()   # the followed symbols (background.compose)
        self._bg_read: asyncio.Future | None = None       # the background read in progress (a thread)
        self._read_basis = basis
        self._basis: dict[tuple[str, date], float | None] = {}   # (symbol, basis session) -> its stored close
        self._basis_read: asyncio.Future | None = None             # the basis read in progress (a thread)
        self.bars = MinuteBars()
        self._questrade: Driver | None = None
        self._qtask: asyncio.Task | None = None
        self.registry = Registry()
        self._clients: dict[str, Client] = {}
        self._latest_q: dict[str, Fields] = {}       # key -> fields incl. source, delayed, ts (epoch: _at)
        self._latest_o: dict[str, Fields] = {}
        self._pending_q: dict[str, Fields] = {}
        self._pending_o: dict[str, Fields] = {}
        self._dirty_q: dict[str, Fields] = {}
        self._dirty_o: dict[str, Fields] = {}
        self._last_data: dict[str, float] = {}
        self._delayed: dict[str, bool] = {}
        self.active: Source | None = None
        self.session: Session = "closed"            # the most open session of the markets shown (status)
        self.sessions: dict[str, Session] = {}      # market code -> its session
        self._status: dict = {}
        self._tasks: list[asyncio.Task] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake = asyncio.Event()
        self._closing = False

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._tasks:
            return
        self._loop = asyncio.get_running_loop()
        self.reconcile()
        self._tasks = [asyncio.create_task(self._control(), name="live:control"),
                       asyncio.create_task(self._ticker(), name="live:tick"),
                       asyncio.create_task(self._persister(), name="live:persist")]
        if self._read_background is not None:
            self._tasks.append(asyncio.create_task(self._backgrounder(), name="live:background"))

    def close_streams(self) -> None:
        """End every open stream (engine shutdown: uvicorn waits for open responses before it stops)."""
        self._closing = True
        for c in self._clients.values():
            c.event.set()

    async def stop(self) -> None:
        tasks = [*self._tasks, *([self._qtask] if self._qtask else [])]
        self._tasks, self._qtask = [], None
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for read in (self._bg_read, self._basis_read):
            if read is not None:
                await asyncio.gather(read, return_exceptions=True)
        self._bg_read = self._basis_read = None
        await self.flush()
        self._loop = None

    # ------------------------------------------------------------------ the renderer's side
    def subscribe(self, client_id: str, wanted: Wanted) -> dict:
        """Replace the window's set. Fresh values of keys it newly asks for are queued at once (a snapshot)."""
        c = self._client(client_id)
        d = diff(c.wanted, wanted)
        c.wanted = wanted
        now = self.clock()
        for k in d.added_symbols:
            if (v := self._latest_q.get(k)) and now - v["_at"] <= FRESH_S:
                _merge(c.quotes, k, self._public(v))
        for k in d.added_contracts:
            if (v := self._latest_o.get(k)) and now - v["_at"] <= FRESH_S:
                _merge(c.options, k, self._public(v))
        if c.quotes or c.options:
            c.event.set()
        if self.registry.set(client_id, wanted):
            self._wake.set()
            self.reconcile()
        return {"client_id": client_id, "symbols": len(wanted.symbols), "contracts": len(wanted.contracts),
                "status": self._status}

    async def events(self, client_id: str) -> AsyncIterator[str]:
        """The window's SSE frames until it disconnects: the current status, then status changes and patches."""
        c = self._client(client_id)
        c.streams += 1
        c.gone_at = None
        c.status = None                     # the current one is sent first
        try:
            if self._closing:
                return
            yield sse("status", self._status)
            while not self._closing:
                try:
                    await asyncio.wait_for(c.event.wait(), KEEPALIVE_S)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                c.event.clear()
                if self._closing:
                    return
                if c.status is not None:
                    status, c.status = c.status, None
                    yield sse("status", status)
                if c.quotes or c.options:
                    quotes, options = c.quotes, c.options
                    c.quotes, c.options = {}, {}
                    yield sse("patch", {"quotes": quotes, "options": options})
        finally:
            c.streams -= 1
            if c.streams == 0:
                c.gone_at = self.clock()

    def status(self) -> dict:
        return self._status

    def snapshot(self, symbols: list[str] | None = None, contracts: list[str] | None = None) -> dict:
        """The latest live values in memory ({status, quotes: {SYM: fields}, options: {OSI: fields}}, each with its
        `ts`): of the given keys, or of every key that has one. Only what some window (or the background set) kept
        live has values."""
        def pick(latest: dict[str, Fields], keys: list[str] | None) -> dict[str, Fields]:
            ks = latest.keys() if keys is None else [k for k in keys if k in latest]
            return {k: self._public(latest[k]) for k in ks}
        return {"status": self._status, "quotes": pick(self._latest_q, symbols),
                "options": pick(self._latest_o, contracts)}

    def set_mode(self, mode: str) -> None:
        """The user switched the Questrade live mode: passed to the driver at once (when there is one)."""
        if (d := self._driver()) is not None:
            d.set_mode(mode)
        self._wake.set()

    def diagnostics(self) -> dict | None:
        """The Questrade driver's details (streams, messages/s, fallback), or None without a driver."""
        d = self._driver()
        return d.diagnostics() if d is not None else None

    # ------------------------------------------------------------------ the sources' side
    def publish(self, source: Source, quotes: Mapping[str, Fields], options: Mapping[str, Fields],
                persist: bool = True) -> None:
        """A driver's quotes (event loop). Only changed values are passed on; every value counts as fresh data. An
        underlying's values are tagged with its market's session (shown, not stored)."""
        now = self.clock()
        self._last_data[source] = now
        if quotes or options:
            self._delayed[source] = any(bool(f.get("delayed")) for f in (*quotes.values(), *options.values()))
        for latest, pending, dirty, items in ((self._latest_q, self._pending_q, self._dirty_q, quotes),
                                              (self._latest_o, self._pending_o, self._dirty_o, options)):
            for k, f in items.items():
                f = {k2: v for k2, v in f.items() if v is not None}
                if latest is self._latest_q:
                    f = self._overnight_change(k, f, now)
                shown = {**f, "session": s} if latest is self._latest_q and (s := self._session_of(k)) else f
                old = latest.get(k)
                entry = {**(old or {}), **shown, "source": source, "_at": now}
                latest[k] = entry
                if old is not None and all(old.get(k2) == v for k2, v in shown.items()) and old.get("source") == source:
                    continue      # unchanged: nothing to show or store
                if latest is self._latest_q:
                    self.bars.tick(k, entry.get("price"), entry.get("volume"), bool(entry.get("delayed")), now)
                _merge(pending, k, {**shown, "source": source, "ts": iso(now)})
                if persist:
                    _merge(dirty, k, {**f, "source": source, "_at": now})

    def ingested_quotes(self, source: str, delayed: bool | None, rows: list[Mapping]) -> None:
        """Quotes pushed through the ingest API (any thread). While the IBKR fallback is active they are live
        patches (already stored by the ingest itself)."""
        loop = self._loop
        if loop is None or source != "ibkr":
            return
        patches = {r["symbol"]: {k: r.get(k) for k in ("price", "change", "change_pct", "bid", "ask", "open", "high",
                                                     "low", "prev_close", "volume")} | {"delayed": bool(delayed)}
                   for r in rows}

        def apply() -> None:
            if self.active == "ibkr":
                wanted = self.registry.union().symbols
                self.publish("ibkr", {k: v for k, v in patches.items() if k in wanted}, {}, persist=False)
        loop.call_soon_threadsafe(apply)

    def pending_bars(self, symbol: str) -> list[IntradayBar]:
        """The live 1m bars of `symbol` not stored yet (closed ones, then the forming one)."""
        return self.bars.pending(symbol)

    def bridge_wants(self) -> dict:
        """What the IBKR bridge should snapshot now: the visible symbols while it is the live fallback, else none; and
        per market whether its listed options trade now (`options_open`: the bridge's only notion of session hours)."""
        syms = sorted(for_sessions(self.registry.union(), self.sessions).symbols) \
            if self.active == "ibkr" else []
        return {"symbols": syms[:MAX_BRIDGE_SYMBOLS], "interval_s": BRIDGE_INTERVAL_S,
                "options_open": {m: options_trade(s) for m, s in self.sessions.items()}}

    def _basis_key(self, symbol: str, now: float) -> tuple[str, date]:
        market = market_of(symbol).code
        return symbol, sessions.change_basis(datetime.fromtimestamp(now, timezone.utc), market)

    def _overnight_change(self, symbol: str, f: Fields, now: float) -> Fields:
        """`f` with its change against the overnight basis (module doc) while the symbol's market is overnight."""
        if self._read_basis is None or self._session_of(symbol) != "overnight" or "price" not in f:
            return f
        key = self._basis_key(symbol, now)
        if key not in self._basis:                        # not read yet: no change rather than a wrong one
            return {k: v for k, v in f.items() if k not in ("change", "change_pct", "prev_close")}
        basis = self._basis[key]
        return rebased(f, basis) if basis else f

    def _read_overnight_basis(self, symbols: Iterable[str], now: float) -> None:
        """Start reading the overnight basis of the symbols in an overnight session that have none yet (one read at a
        time, in a thread; a failed read leaves the sources' own change)."""
        if self._read_basis is None or self._loop is None or self._basis_read is not None:
            return
        need = sorted(s for s in symbols
                      if self._session_of(s) == "overnight" and self._basis_key(s, now) not in self._basis)
        if not need:
            return
        keys = {s: self._basis_key(s, now) for s in need}
        at = datetime.fromtimestamp(now, timezone.utc)
        self._basis_read = fut = asyncio.ensure_future(asyncio.to_thread(self._read_basis, need, at))

        def done(f: asyncio.Future) -> None:
            self._basis_read = None
            try:
                got = {} if f.cancelled() else f.result()
            except Exception:  # noqa: BLE001 - e.g. no database: the sources' own change stands
                log.exception("live: reading the overnight change basis failed")
                got = {}
            days = {d for _, d in keys.values()}
            self._basis = {k: v for k, v in self._basis.items() if k[1] in days}   # older basis sessions: done
            self._basis.update({keys[s]: got.get(s) for s in need})
            self._wake.set()
        fut.add_done_callback(done)

    def _session_of(self, symbol: str) -> Session | None:
        """The current session of the symbol's market (None before the first reconcile)."""
        return self.sessions.get(market_of(symbol).code)

    # ------------------------------------------------------------------ control
    def _client(self, client_id: str) -> Client:
        c = self._clients.get(client_id)
        if c is None:
            c = self._clients[client_id] = Client(client_id, gone_at=self.clock())
        return c

    def _expire_clients(self, now: float) -> None:
        for cid, c in list(self._clients.items()):
            if c.streams == 0 and c.gone_at is not None and now - c.gone_at > CLIENT_TTL_S:
                del self._clients[cid]
                self.registry.drop(cid)

    def _driver(self) -> Driver | None:
        if self._questrade is None:
            self._questrade = self._questrade_factory()
        return self._questrade

    def _questrade_failing(self, d: Driver, now: float) -> bool:
        h = d.health()
        return h.get("error") is not None and (h.get("ok_at") is None or now - h["ok_at"] > FAILING_S)

    def reconcile(self) -> None:
        """Pick the active source for the current session and wanted set, run / stop the Questrade driver, and
        broadcast the status when it changed."""
        now = self.clock()
        self._expire_clients(now)
        at = datetime.fromtimestamp(now, timezone.utc)
        self.sessions = {m: self._session_at(at, m) for m in MARKETS}
        shown = self._markets_shown()
        self.session = max((self.sessions[m] for m in shown), key=_SESSION_RANK.index)
        want = for_sessions(self.registry.union(), self.sessions)
        kept = self._kept_live(want)
        self.bars.forget(set(kept.symbols))
        self._read_overnight_basis(kept.symbols | want.symbols, now)
        q = self._driver()
        q_reason = q.usable() if q is not None else "not configured"
        active: Source | None = None
        if not want.empty:
            if q is not None and q_reason is None and not (self._questrade_failing(q, now) and self._bridge_connected()):
                active = "questrade"
            elif self._bridge_connected():
                active = "ibkr"
        run_q = q is not None and q_reason is None and not kept.empty
        if q is not None:
            q.set_wanted(kept if run_q else EMPTY)
        if run_q and self._qtask is None and self._loop is not None:
            self._qtask = asyncio.create_task(self._run_driver(q), name="live:questrade")  # type: ignore[arg-type]
        elif not run_q and self._qtask is not None:
            self._qtask.cancel()
            self._qtask = None
        if active != self.active:
            log.info("live: source %s -> %s", self.active, active)
        self.active = active
        self._set_status(self._compute_status(now, want, q, q_reason)
                         | {"background": len(kept.symbols - want.symbols) if run_q else 0})

    def set_background(self, symbols: Iterable[str]) -> None:
        """The followed symbols to keep live in the background (background.compose: capped, in priority order)."""
        new = frozenset(list(symbols)[:bg.BACKGROUND_MAX])
        if new != self._background:
            self._background = new
            self._wake.set()

    def _background_possible(self) -> bool:
        """Whether background symbols can be kept live now: Questrade usable and some market not closed."""
        q = self._driver()
        return q is not None and q.usable() is None and any(s != "closed" for s in self.sessions.values())

    async def _backgrounder(self) -> None:
        """Re-read the background set every REFRESH_S while it can be kept live (no database reads otherwise). The read
        runs in a thread: one in progress is waited for by stop(), so it never outlives the hub."""
        while True:
            if self._background_possible():
                self._bg_read = asyncio.ensure_future(asyncio.to_thread(self._read_background))  # type: ignore[arg-type]
                try:
                    self.set_background(await asyncio.shield(self._bg_read))
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - e.g. no database yet: the previous set stays, read again later
                    log.exception("live: reading the background symbols failed")
            await asyncio.sleep(bg.REFRESH_S)

    def _background_live(self) -> frozenset[str]:
        """The background symbols in their market's session that no window shows."""
        return for_sessions(Wanted(self._background - self.registry.union().symbols), self.sessions).symbols

    def _kept_live(self, want: Wanted) -> Wanted:
        """What the Questrade driver keeps live: the windows' set in its sessions (`want`) plus the background
        symbols in theirs (equity quotes only)."""
        extra = self._background_live()
        return Wanted(want.symbols | extra, want.contracts) if extra else want

    async def _run_driver(self, d: Driver) -> None:
        try:
            await d.run()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a driver bug must not kill the hub; reconcile restarts it
            log.exception("live: the Questrade driver stopped")
        finally:
            if self._qtask is asyncio.current_task():
                self._qtask = None

    def _compute_status(self, now: float, want: Wanted, q: Driver | None, q_reason: str | None) -> dict:
        union = self.registry.union()
        st: dict[str, Any] = {"session": self.session, "source": self.active, "mode": None, "interval_s": None,
                              "fallback": None, "symbols": len(want.symbols), "contracts": len(want.contracts),
                              "detail": None}
        if self.session == "closed":
            at = datetime.fromtimestamp(now, timezone.utc)
            shown = self._markets_shown()
            nxt = min(next_live_start(at, m) for m in shown)
            where = {("US",): "US markets", ("CA",): "Canadian markets"}.get(tuple(shown), "Markets")
            return {**st, "state": "market_closed", "detail": f"{where} are closed: showing the last stored values. "
                    f"Live quotes resume {nxt:%a %H:%M} ET."}
        if union.empty:
            return {**st, "state": "idle"}
        if not options_trade(self.session) and want.empty:
            return {**st, "state": "market_closed", "detail": "Options trade 09:30-16:00 ET: showing the last stored "
                    "option quotes."}
        if self.active is None:
            why = q_reason or "unavailable"
            return {**st, "state": "not_connected",
                    "detail": f"No live source: Questrade {why}; IB Gateway not connected."}
        if self.active == "questrade" and q is not None:
            h = q.health()
            st |= {"mode": h.get("mode"), "interval_s": h.get("interval_s"), "fallback": h.get("fallback")}
            ok_at, stale_after = h.get("ok_at"), max(STALE_MIN_S, 3 * (h.get("interval_s") or 0))
            if ok_at is None:
                return {**st, "state": "stale" if h.get("error") else "connecting", "detail": h.get("error")}
            if now - ok_at > stale_after:
                return {**st, "state": "stale", "detail": h.get("error") or "no update from Questrade recently"}
        else:
            st |= {"mode": "snapshots", "interval_s": BRIDGE_INTERVAL_S,
                   "detail": "Questrade unavailable: IBKR snapshots of the visible symbols (option quotes from the "
                             "last stored chain)."}
            at = self._last_data.get("ibkr")
            if at is None:
                return {**st, "state": "connecting"}
            if now - at > BRIDGE_STALE_S:
                return {**st, "state": "stale"}
        partial = not options_trade(self.session)
        state: State = "delayed" if self._delayed.get(self.active) else "live"
        if partial and st["detail"] is None:
            st["detail"] = ("Overnight session" if self.session == "overnight" else "Extended hours") + \
                ": stock quotes only."
        return {**st, "state": state}

    def _markets_shown(self) -> list[str]:
        """Codes of the markets of the wanted underlyings and contracts (US when nothing is wanted)."""
        union = self.registry.union()
        codes = {market_of(s).code for s in (*union.symbols, *union.contracts.values())}
        return [m for m in MARKETS if m in codes] or ["US"]

    def _set_status(self, st: dict) -> None:
        if st == self._status:
            return
        self._status = st
        for c in self._clients.values():
            c.status = st
            c.event.set()

    async def _control(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), CONTROL_S)
            except TimeoutError:
                pass
            self._wake.clear()
            try:
                self.reconcile()
            except Exception:  # noqa: BLE001
                log.exception("live: reconcile failed")

    def tick(self) -> None:
        """Hand the pending (coalesced) patches to the windows that subscribed to them."""
        if not self._pending_q and not self._pending_o:
            return
        pq, po = self._pending_q, self._pending_o
        self._pending_q, self._pending_o = {}, {}
        for c in self._clients.values():
            hit = False
            for k in pq.keys() & c.wanted.symbols:
                _merge(c.quotes, k, pq[k])
                hit = True
            for k in po.keys() & c.wanted.contracts.keys():
                _merge(c.options, k, po[k])
                hit = True
            if hit:
                c.event.set()

    async def _ticker(self) -> None:
        while True:
            await asyncio.sleep(TICK_S)
            self.tick()

    async def flush(self) -> None:
        """Persist the live values changed since the last flush, and the live bars closed since."""
        if self._store_bars is not None and (closed := self.bars.take_closed(self.clock())):
            try:
                await self._store_bars(closed)
            except Exception:  # noqa: BLE001 - those minutes stay unstored (the source's candles fill them later)
                log.exception("live: storing live bars failed")
        if self._persist is None or (not self._dirty_q and not self._dirty_o):
            return
        dq, do = self._dirty_q, self._dirty_o
        self._dirty_q, self._dirty_o = {}, {}
        try:
            await self._persist([{"symbol": k, **v} for k, v in dq.items()], [{"osi": k, **v} for k, v in do.items()])
        except Exception:  # noqa: BLE001 - the next flush tries again with newer values
            log.exception("live: persisting live quotes failed")

    async def _persister(self) -> None:
        while True:
            await asyncio.sleep(PERSIST_S)
            await self.flush()

    @staticmethod
    def _public(v: Fields) -> Fields:
        return {**{k: x for k, x in v.items() if k != "_at"}, "ts": iso(v["_at"])}
