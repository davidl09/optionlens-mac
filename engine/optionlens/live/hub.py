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
- session VWAPs: every VWAP_S the injected `vwaps` (services/vwap.refresh: the engine's one VWAP rule over the stored
  and live 1m bars) gives the live symbols' `vwap` / `vwap_extended`, patched like quote fields when they change
  (explicit null when unknown); never a source's VWAP field, never persisted (computed again on every read);
- overnight session (US 23/5 trading): an underlying's patch follows analytics/overnight.py — its change is against
  the close of the session that just closed (the injected `closes`, repo/regular_closes.py: stored closes read in a
  thread when stale, else the regular-hours price a source reports, `regular_price`), explicitly null while none is
  known, and a quote whose last trade (`last_trade_at`) is from before the session carries no trade fields;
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
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Awaitable, Callable, Iterable, Literal, Mapping, Protocol

from ..models import IntradayBar
from . import background as bg
from .bars import MinuteBars
from ..analytics import overnight
from ..repo.regular_closes import RegularCloses
from ..analytics.markets import MARKETS, market_of
from .session import Session, next_live_start, options_trade, session_at
from .subscriptions import EMPTY, Registry, Wanted, diff, for_sessions

log = logging.getLogger("optionlens.live")

TICK_S = 0.25            # coalescing window: at most 4 updates per second per key to a window
CONTROL_S = 1.0          # driver selection / status re-check
PERSIST_S = 60.0         # live values -> quotes_latest / option_latest
VWAP_S = 10.0            # the live symbols' session VWAPs recomputed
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


def _when(v: Any) -> datetime | None:
    if v is None or isinstance(v, datetime):
        return v
    return datetime.fromisoformat(str(v))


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
                 closes: RegularCloses | None = None,
                 vwaps: Callable[[list[str]], Awaitable[Mapping[str, Fields]]] | None = None,
                 option_iv: Callable[[str, Fields, str, float, float | None], Fields] | None = None):
        self._questrade_factory, self._bridge_connected = questrade, bridge_connected
        self._option_iv = option_iv
        self._persist, self.clock, self._session_at = persist, clock, session
        self._store_bars = store_bars
        self._vwaps = vwaps
        self._read_background = background
        self._background: frozenset[str] = frozenset()   # the followed symbols (background.compose)
        self._bg_read: asyncio.Future | None = None       # the background read in progress (a thread)
        self._closes = closes
        self._closes_read: asyncio.Future | None = None             # a stored-closes read in progress (a thread)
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
        if self._vwaps is not None:
            self._tasks.append(asyncio.create_task(self._vwapper(), name="live:vwap"))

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
        for read in (self._bg_read, self._closes_read):
            if read is not None:
                await asyncio.gather(read, return_exceptions=True)
        self._bg_read = self._closes_read = None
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
        underlying's values follow the overnight rules (module doc) and are tagged with its market's session at this
        moment (shown, not stored)."""
        now = self.clock()
        self._last_data[source] = now
        if quotes or options:
            self._delayed[source] = any(bool(f.get("delayed")) for f in (*quotes.values(), *options.values()))
        for latest, pending, dirty, items in ((self._latest_q, self._pending_q, self._dirty_q, quotes),
                                              (self._latest_o, self._pending_o, self._dirty_o, options)):
            for k, f in items.items():
                f = {k2: v for k2, v in f.items() if v is not None}
                shown = f
                if latest is self._latest_q:
                    f, session = self._quote_rules(k, f, now, (latest.get(k) or {}).get("price"))
                    shown = {**f, "session": session}
                else:
                    shown = f = {**f, **self._rule_iv(k, f, source, now)}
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

    def _rule_iv(self, osi: str, f: Fields, source: str, now: float) -> Fields:
        """An option patch's IV, greeks and quote time by the IV rule (the injected `option_iv`,
        services/live_iv.py): solved from the contract's price (this patch's over the held one) at the underlying
        price of its quote's time; the source's IV only without a price. {} without `option_iv` (or on its error)."""
        if self._option_iv is None:
            return {}
        held = self._latest_o.get(osi) or {}
        merged = {**held, **f, "iv": f.get("iv")}
        sym = merged.get("underlying")
        spot = (self._latest_q.get(sym) or {}).get("price") if sym else None
        try:
            return dict(self._option_iv(osi, merged, source, now, spot))
        except Exception:  # noqa: BLE001 - e.g. no database yet: the patch goes on without an IV
            log.exception("live: the IV of %s failed", osi)
            return {"iv": None, "delta": None, "gamma": None, "theta": None, "vega": None}

    async def refresh_vwaps(self) -> None:
        """Patch the live symbols' session VWAPs (injected `vwaps`) where they changed."""
        syms = self.bars.symbols()
        if self._vwaps is None or not syms:
            return
        try:
            values = await self._vwaps(syms)
        except Exception:  # noqa: BLE001 - e.g. no database yet: tried again after VWAP_S
            log.exception("live: computing the session VWAPs failed")
            return
        for k, f in values.items():
            old = self._latest_q.get(k)
            if old is None or all(x in old and old[x] == v for x, v in f.items()):
                continue      # no quote of it (yet), or unchanged
            self._latest_q[k] = {**old, **f}
            _merge(self._pending_q, k, dict(f))

    async def _vwapper(self) -> None:
        while True:
            await asyncio.sleep(VWAP_S)
            await self.refresh_vwaps()

    def ingested_quotes(self, source: str, delayed: bool | None, rows: list[Mapping]) -> None:
        """Quotes pushed through the ingest API (any thread). While the IBKR fallback is active they are live
        patches (already stored by the ingest itself)."""
        loop = self._loop
        if loop is None or source != "ibkr":
            return
        patches = {r["symbol"]: {k: r.get(k) for k in ("price", "change", "change_pct", "bid", "ask", "open", "high",
                                                     "low", "prev_close", "volume")} | {"delayed": bool(delayed)}
                   | {"last_trade_at": r.get("last_trade_at")} for r in rows}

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

    def _quote_rules(self, symbol: str, f: Fields, now: float, held: float | None) -> tuple[Fields, Session]:
        """An underlying's fields after the overnight rules (analytics/overnight.py), and its market's session now. In
        the overnight session every patch carries the change fields, against the overnight basis, of its price or (a
        tick without one, e.g. a stale trade) of the price the hub holds (`held`): a patch without them would leave the
        previous session's change in every field-wise merge (here and in the renderer)."""
        at = datetime.fromtimestamp(now, timezone.utc)
        market = market_of(symbol).code
        session = self._session_at(at, market)
        last_trade, regular = _when(f.pop("last_trade_at", None)), f.pop("regular_price", None)
        day = overnight.basis_day(at, market) if session == "overnight" else None
        if day is None:
            return f, session
        own = f.get("price")
        if overnight.stale_trade(last_trade, at, market):
            f = overnight.without_trade(f)
        if self._closes is not None:
            self._closes.note(day, symbol, regular)
        basis = self._closes.lookup(day, symbol, read=False) if self._closes else None
        # the change of the last price: this tick's, else the one the hub holds, else the stale tick's own last trade
        # (a hub that holds none yet, e.g. after a restart, must not blank a change that is known)
        last = f.get("price", held if held is not None else own)
        if last is None:   # no price at all (a bid/ask-only tick before any trade): leave the change on screen alone
            return f, session
        change = overnight.rebased({"price": last}, basis)
        return {**f, **{k: change[k] for k in overnight.CHANGE_FIELDS}}, session

    def _read_closes(self, at: datetime) -> None:
        """While a market is in its overnight session, (re)read the stored closes its quotes change against when they
        are stale (one read at a time, in a thread; a failed read is tried again on the next reconcile)."""
        if self._closes is None or self._loop is None or self._closes_read is not None:
            return
        days = {d for m, s in self.sessions.items() if s == "overnight" and (d := overnight.basis_day(at, m))}
        day = next((d for d in sorted(days) if self._closes.stale(d)), None)
        if day is None:
            return
        self._closes_read = fut = asyncio.ensure_future(asyncio.to_thread(self._closes.load, day))

        def done(f: asyncio.Future) -> None:
            self._closes_read = None
            if not f.cancelled() and f.exception() is not None:
                log.error("live: reading the stored closes of %s failed: %s", day, f.exception())
        fut.add_done_callback(done)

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
        self._read_closes(at)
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
