"""The engine's session VWAP (docs/INTEGRATION.md §5 "VWAP", services/vwap.py): one rule over the stored and live 1m
bars, anchored at the current trade date, None without the bars from where it starts counting; what the quote, the
reports and the live patches carry — never a source's VWAP field. Clocks pinned."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from optionlens import db, live
from optionlens.analytics.calendar import NY
from optionlens.live.hub import LiveHub
from optionlens.models import Bar, IntradayBar, Quote
from optionlens.repo import bars as bars_repo
from optionlens.repo import intraday as repo
from optionlens.repo import quotes as quotes_repo
from optionlens.repo import symbols as symbols_repo
from optionlens.services import context
from optionlens.services import intraday as intraday_svc
from optionlens.services import vwap
from optionlens.sources import chain_source
from optionlens.sources.questrade.source import QuestradeSource

from .questrade_fake import FakeQuestrade
from .test_live import Bridge, Clock, FakeDriver


def ny(*a) -> datetime:
    return datetime(*a, tzinfo=NY)


NOW = ny(2026, 11, 17, 14, 0)          # Tuesday, regular hours (before US 23/5 trading)


def bar(hh: int, mm: int, h: float, lo: float, c: float, v: int, d: int = 17) -> IntradayBar:
    return IntradayBar(ny(2026, 11, d, hh, mm), c, h, lo, c, v)


def tp(b: IntradayBar) -> float:
    return (b.high + b.low + b.close) / 3


@pytest.fixture
def tmpdb(tmp_path, monkeypatch):
    db.close()
    db.connect(tmp_path / "t.duckdb")
    symbols_repo.upsert_symbols([{"symbol": "AAPL", "kind": "stock"}, {"symbol": "SPY", "kind": "etf"}])
    bars_repo.upsert_bars([Bar("AAPL", date(2026, 11, 16), 1, 1, 1, 1, 1)])
    intraday_svc._locks.clear()
    vwap._filled_at.clear()
    monkeypatch.setattr(vwap, "_now", lambda: NOW)
    monkeypatch.setattr(live, "pending_bars", lambda sym: [])
    monkeypatch.setattr(live, "tracked_since", lambda sym: None)
    yield
    db.close()


PRE = bar(7, 0, 9.0, 7.0, 8.0, 100)
REG = [bar(9, 30, 11.0, 9.0, 10.0, 100), bar(9, 31, 13.0, 11.0, 12.0, 300), bar(13, 59, 15.0, 13.0, 14.0, 100)]


def store_candles(span_start: datetime, bars=(PRE, *REG)) -> None:
    repo.store("AAPL", "1m", list(bars), [(span_start, NOW - timedelta(minutes=20))], "questrade", False, NOW,
               NOW - timedelta(days=10))


def weighted(bars) -> float:
    return sum(tp(b) * b.volume for b in bars) / sum(b.volume for b in bars)


def test_no_1m_bars_no_vwap(tmpdb):
    assert vwap.session_vwaps(["AAPL", "SPY"]) == {"AAPL": {"vwap": None, "vwap_extended": None},
                                                   "SPY": {"vwap": None, "vwap_extended": None}}


def test_fetched_candles_from_the_session_start_give_both_vwaps(tmpdb):
    store_candles(ny(2026, 11, 17, 4, 0))
    got = vwap.session_vwaps(["AAPL"])["AAPL"]
    assert got["vwap"] == pytest.approx(weighted(REG))                    # regular hours only
    assert got["vwap_extended"] == pytest.approx(weighted([PRE, *REG]))   # the pre-market counts


def test_bars_that_start_after_the_anchor_give_no_vwap_never_a_partial_one(tmpdb):
    store_candles(ny(2026, 11, 17, 9, 31), REG[1:])                       # fetched from 09:31 only
    assert vwap.session_vwaps(["AAPL"])["AAPL"] == {"vwap": None, "vwap_extended": None}
    store_candles(ny(2026, 11, 17, 9, 0), REG)                            # holds 09:30, not the 04:00 pre-market start
    assert vwap.session_vwaps(["AAPL"])["AAPL"] == {"vwap": pytest.approx(weighted(REG)), "vwap_extended": None}


def test_live_bars_built_since_before_the_open_give_the_regular_vwap(tmpdb, monkeypatch):
    repo.store_live({"AAPL": REG[:2]}, NOW)                               # closed live minutes, stored
    forming = bar(13, 59, 15.0, 13.0, 14.0, 100)
    monkeypatch.setattr(live, "pending_bars", lambda sym: [forming] if sym == "AAPL" else [])
    monkeypatch.setattr(live, "tracked_since", lambda sym: ny(2026, 11, 17, 9, 0) if sym == "AAPL" else None)
    got = vwap.session_vwaps(["AAPL"])["AAPL"]
    assert got == {"vwap": pytest.approx(weighted(REG)), "vwap_extended": None}   # live since 09:00, not since 04:00


def test_the_pre_market_vwap_is_the_last_regular_sessions(tmpdb, monkeypatch):
    mon = [bar(9, 30, 51.0, 49.0, 50.0, 100, d=16), bar(15, 59, 53.0, 51.0, 52.0, 100, d=16)]
    repo.store("AAPL", "1m", [*mon, PRE], [(ny(2026, 11, 16, 4, 0), ny(2026, 11, 17, 7, 1))], "questrade", False,
               NOW, NOW - timedelta(days=10))
    got = vwap.session_vwaps(["AAPL"], ny(2026, 11, 17, 7, 30))["AAPL"]
    assert got == {"vwap": pytest.approx(weighted(mon)), "vwap_extended": pytest.approx(tp(PRE))}


def test_the_quote_carries_the_computed_vwap_never_the_sources(tmpdb):
    """Questrade's quote VWAP equals the last price (SPY 739.92 at 739.92): the quote's vwap is the bars'."""
    quotes_repo.upsert_quotes([Quote("AAPL", NOW, 14.0, 0.5, 0.037, 10.0, 15.0, 9.0, 13.5, 600, 13.9, 14.1, None)],
                              "questrade")
    assert context.quote_dict("AAPL")["vwap"] is None                    # no 1m bars: unknown, not the price
    store_candles(ny(2026, 11, 17, 4, 0))
    q = context.quote_dict("AAPL")
    assert q["vwap"] == pytest.approx(weighted(REG)) and q["vwap"] != q["price"]


async def test_refresh_fetches_the_candles_of_a_live_symbol_opened_mid_session(tmpdb, tmp_path, monkeypatch):
    fake = FakeQuestrade()
    fake.listed["AAPL"] = 1000
    fake.candle_vwap = True                                              # sent, never read
    src = QuestradeSource(tmp_path, expiries=2, moneyness=0.25, http=fake.http)
    src.gate.interval = 0.0
    await src.tokens.connect("pasted-token")
    monkeypatch.setattr(chain_source, "REGISTRY", {"questrade": lambda: src})
    monkeypatch.setattr(live, "tracked_since", lambda sym: NOW - timedelta(minutes=1))   # live from 13:59 only
    calls = lambda: [r for r in fake.requests if r.url.path.startswith("/v1/markets/candles/")]   # noqa: E731
    got = (await vwap.refresh(["AAPL"]))["AAPL"]
    n = len(calls())
    assert n >= 1 and got["vwap"] is not None and got["vwap_extended"] is not None
    rows = repo.bars("AAPL", "1m", ny(2026, 11, 17, 9, 30), NOW)
    reg = [r for r in rows if r["ts"] < ny(2026, 11, 17, 16, 0)]
    assert got["vwap"] == pytest.approx(sum((r["high"] + r["low"] + r["close"]) / 3 * r["volume"] for r in reg)
                                        / sum(r["volume"] for r in reg))
    await vwap.refresh(["AAPL"])                                         # complete now: nothing fetched again
    assert len(calls()) == n


async def test_the_hub_patches_the_engines_vwaps_not_the_quotes():
    values = {"AAPL": {"vwap": 738.9, "vwap_extended": 738.5}}

    async def vwaps(symbols):
        return {s: values[s] for s in symbols if s in values}
    h = LiveHub(lambda: FakeDriver(), Bridge(), None, clock=Clock(NOW.timestamp()), vwaps=vwaps)
    h.publish("questrade", {"AAPL": {"price": 739.92, "volume": 1000}}, {})
    h._pending_q.clear()
    await h.refresh_vwaps()
    assert h._pending_q["AAPL"] == {"vwap": 738.9, "vwap_extended": 738.5}
    assert h.snapshot(["AAPL"])["quotes"]["AAPL"]["vwap"] == 738.9
    h._pending_q.clear()
    await h.refresh_vwaps()
    assert h._pending_q == {}                                            # unchanged: no patch
    values["AAPL"] = {"vwap": None, "vwap_extended": None}
    await h.refresh_vwaps()
    assert h._pending_q["AAPL"] == {"vwap": None, "vwap_extended": None}   # explicit null: unknown now
    h.publish("questrade", {"AAPL": {"price": 740.0}}, {})
    assert h.snapshot(["AAPL"])["quotes"]["AAPL"]["vwap"] is None           # a quote never brings its own
