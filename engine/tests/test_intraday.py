"""Intraday bars: windows and sessions (pure), Questrade candle paging, the cache (only missing spans fetched,
retention) and the IBKR fallback (spans pushed by the bridge), offline."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

import pytest

from optionlens import db
from optionlens.analytics import intraday
from optionlens.analytics.calendar import NY
from optionlens.models import Bar, IntradayBar
from optionlens.repo import bars as bars_repo
from optionlens.repo import intraday as repo
from optionlens.repo import symbols as symbols_repo
from optionlens.services import intraday as service
from optionlens.sources import chain_source
from optionlens.sources.questrade.source import QuestradeSource

from .questrade_fake import FakeQuestrade

TUE = datetime(2026, 11, 17, 14, 0, tzinfo=NY)          # a Tuesday, mid-session
SAT = datetime(2026, 11, 21, 12, 0, tzinfo=NY)


def ny(*a) -> datetime:
    return datetime(*a, tzinfo=NY)


# ----------------------------------------------------------------------------- pure
def test_offered_combinations():
    intraday.check("1m", "1d")
    intraday.check("1h", "3m")
    for interval, rng in (("1m", "5d"), ("5m", "3m"), ("1d", "1d"), ("1m", "1y")):
        with pytest.raises(ValueError):
            intraday.check(interval, rng)


def test_window_starts_at_the_first_session_premarket():
    assert intraday.window("1d", TUE, False)[0] == ny(2026, 11, 17, 4, 0)
    assert intraday.window("5d", TUE, False)[0] == ny(2026, 11, 11, 4, 0)       # Wed..Tue (5 sessions)
    assert intraday.window("1d", SAT, False)[0] == ny(2026, 11, 20, 4, 0)       # weekend: Friday's session
    early = ny(2026, 11, 17, 8, 0)                                               # before the open
    assert intraday.window("1d", early, False)[0] == ny(2026, 11, 16, 4, 0)     # regular view: Monday
    assert intraday.window("1d", early, True)[0] == ny(2026, 11, 17, 4, 0)      # extended: today's pre-market
    assert intraday.window("1m", TUE, False)[0] == ny(2026, 10, 19, 4, 0)      # Sat Oct 17 -> its next trade date
    assert intraday.window("3m", ny(2026, 12, 31, 12), False)[0] == ny(2026, 9, 30, 4, 0)   # month-end clamps (Sep 31)


def test_regular_hours_and_missing_spans():
    assert intraday.is_regular(ny(2026, 11, 17, 9, 30)) and not intraday.is_regular(ny(2026, 11, 17, 9, 29))
    assert not intraday.is_regular(ny(2026, 11, 17, 16, 0)) and not intraday.is_regular(ny(2026, 11, 21, 12))
    assert not intraday.is_regular(ny(2026, 11, 27, 13, 0))                     # early close (day after Thanksgiving)
    a, b, c, d = (ny(2026, 11, 17, h) for h in (4, 8, 12, 20))
    assert intraday.missing([], (a, d)) == [(a, d)]
    assert intraday.missing([(b, c)], (a, d)) == [(a, b), (c, d)]
    assert intraday.missing([(a, c), (b, d)], (a, d)) == []


def test_request_windows_hold_at_most_the_limit_and_skip_nights():
    span = (ny(2026, 11, 16, 0), ny(2026, 11, 21, 0))                           # Mon..Fri
    for interval, cap in (("1m", 2000), ("5m", 2000), ("1m", 500)):
        wins = intraday.request_windows(span, interval, cap)
        step = intraday.INTERVAL_S[interval]
        assert all((b - a).total_seconds() / step <= cap for a, b in intraday.session_windows((wins[0][0], wins[0][1]))[:1])
        per_window = [sum(-(-(y - x).total_seconds() // step) for x, y in intraday.session_windows(w)) for w in wins]
        assert max(per_window) <= cap and sum(per_window) == 5 * 16 * 3600 / step
    assert len(intraday.request_windows(span, "1m", 2000)) == 3                 # 960 bars a day: 2 + 2 + 1 days
    assert len(intraday.request_windows(span, "5m", 2000)) == 1
    assert intraday.request_windows((ny(2026, 11, 21, 0), ny(2026, 11, 23, 0)), "1m", 2000) == []   # weekend


# ----------------------------------------------------------------------------- Questrade candles
@pytest.fixture
async def questrade(tmp_path):
    fake = FakeQuestrade()
    fake.listed["AAPL"] = 1000
    src = QuestradeSource(tmp_path, expiries=2, moneyness=0.25, http=fake.http)
    src.gate.interval = 0.0
    await src.tokens.connect("pasted-token")
    return fake, src


def candle_calls(fake: FakeQuestrade) -> list:
    return [r for r in fake.requests if r.url.path.startswith("/v1/markets/candles/")]


async def test_candles_are_paged_by_time_windows(questrade):
    fake, src = questrade
    start, end = ny(2026, 11, 16, 0), ny(2026, 11, 20, 23)
    bars = await src.fetch_candles("AAPL", "1m", start, end)
    calls = candle_calls(fake)
    assert len(calls) == 3 and len(bars) == 5 * 16 * 60
    p = calls[0].url.params
    assert p["interval"] == "OneMinute" and p["startTime"] == "2026-11-16T04:00:00-05:00"
    assert p["endTime"] == "2026-11-17T20:00:00-05:00"                          # two days: 1,920 candles
    assert bars == sorted(bars, key=lambda b: b.ts) and len({b.ts for b in bars}) == len(bars)
    assert all(b.ts.tzinfo is not None for b in bars)


async def test_a_full_response_is_continued_after_its_last_candle(questrade):
    fake, src = questrade
    fake.candle_hours = (0, 24)           # the source has night candles too: a two-day window overflows 2,000
    bars = await src.fetch_candles("AAPL", "1m", ny(2026, 11, 16, 4), ny(2026, 11, 17, 20))
    calls = candle_calls(fake)
    assert len(calls) == 2 and len(bars) == 40 * 60 + 1
    assert calls[1].url.params["startTime"] == "2026-11-17T13:20:00-05:00"      # after the 2,000th candle


# ----------------------------------------------------------------------------- the cache
@pytest.fixture
def tmpdb(tmp_path):
    db.close()
    db.connect(tmp_path / "t.duckdb")
    symbols_repo.upsert_symbols([{"symbol": "AAPL", "kind": "stock"}])
    bars_repo.upsert_bars([Bar("AAPL", date(2026, 11, 13), 1, 1, 1, 1, 1)])
    service._locks.clear()
    yield
    db.close()


async def test_only_missing_spans_are_fetched(tmpdb, questrade, monkeypatch):
    fake, src = questrade
    monkeypatch.setattr(chain_source, "REGISTRY", {"questrade": lambda: src})
    r = await service.bars("AAPL", "5m", "5d", False, now=TUE)
    assert r["sources"] == ["questrade"] and r["missing"] == [] and r["problem"] is None
    assert all(intraday.is_regular(b["ts"]) and b["session"] == "regular" for b in r["bars"])
    assert r["bars"][0]["ts"] == ny(2026, 11, 11, 9, 30) and r["bars"][-1]["ts"] <= TUE
    n = len(candle_calls(fake))
    again = await service.bars("AAPL", "5m", "5d", False, now=TUE + timedelta(minutes=5))
    later = candle_calls(fake)[n:]
    assert len(later) == 1                                                       # only the unsettled tail
    assert datetime.fromisoformat(later[0].url.params["startTime"]) >= TUE - intraday.RECENT
    assert len(again["bars"]) == len(r["bars"]) + 1
    ext = await service.bars("AAPL", "5m", "5d", True, now=TUE + timedelta(minutes=5))
    assert len(candle_calls(fake)) == n + 2 and len(ext["bars"]) > len(again["bars"])
    assert ext["bars"][0]["ts"] == ny(2026, 11, 11, 4, 0)


async def test_retention_drops_old_bars(tmpdb):
    old = IntradayBar(TUE - timedelta(days=11), 1, 1, 1, 1, 1)
    new = IntradayBar(TUE - timedelta(hours=1), 1, 1, 1, 1, 1)
    repo.store("AAPL", "1m", [old, new], [(old.ts, new.ts)], "ibkr", None, TUE, TUE - intraday.RETENTION["1m"])
    assert [b["ts"] for b in repo.bars("AAPL", "1m", TUE - timedelta(days=30), TUE)] == [new.ts]
    assert repo.spans("AAPL", "1m") == [(old.ts, new.ts)]                        # still reaches into the kept part


async def test_without_questrade_the_spans_are_missing_until_the_bridge_pushes_them(tmpdb):
    r = await service.bars("AAPL", "15m", "1d", False, now=TUE)
    assert r["bars"] == [] and r["sources"] == [] and r["problem"] is None      # (tests: an offline stand-in source)
    assert [(m["start"], m["end"]) for m in r["missing"]] == [(ny(2026, 11, 17, 4), TUE)]
    pushed = [{"ts": ny(2026, 11, 17, 9, 30) + timedelta(minutes=15 * i), "open": 10, "high": 11, "low": 9, "close": 10.5,
               "volume": 100} for i in range(18)]
    out = service.store_pushed({"source": "ibkr", "symbol": "AAPL", "interval": "15m", "delayed": False,
                                "spans": [{"start": m["start"], "end": m["end"]} for m in r["missing"]], "bars": pushed}, now=TUE)
    assert out == {"stored": 18, "symbol": "AAPL"}
    r = await service.bars("AAPL", "15m", "1d", False, now=TUE)
    assert len(r["bars"]) == 18 and r["sources"] == ["ibkr"] and r["delayed"] is False
    assert [(m["start"], m["end"]) for m in r["missing"]] == [(TUE - intraday.RECENT, TUE)]   # the unsettled tail


async def test_an_unusable_questrade_is_named(tmpdb, tmp_path, monkeypatch):
    src = QuestradeSource(tmp_path, expiries=2, moneyness=0.25, http=FakeQuestrade().http)   # no token pasted
    monkeypatch.setattr(chain_source, "REGISTRY", {"questrade": lambda: src})
    r = await service.bars("AAPL", "1h", "3m", False, now=SAT)
    assert r["problem"].startswith("questrade: ") and len(r["missing"]) == 1


# ----------------------------------------------------------------------------- session VWAP
def _gaps(newest, first_live, now, interval="1m", extended=False, missing=(), bars=None):
    """chart_gaps with every bar of `interval` shown from 09:30 up to `newest` (and from `first_live` to now)."""
    step = timedelta(seconds=intraday.INTERVAL_S[interval])
    def run(a, b):
        out, t = [], a
        while t <= b:
            out.append(t)
            t += step
        return out
    if bars is None:
        bars = run(newest.replace(hour=9, minute=30), newest) + (run(first_live, now - step) if first_live else [])
    return [(k, (a.astimezone(NY).strftime("%d %H:%M"), b.astimezone(NY).strftime("%d %H:%M")))
            for k, (a, b) in intraday.chart_gaps(bars, newest, first_live, list(missing), interval, now, extended)]


def test_chart_gaps_mark_the_candles_lag_before_the_first_live_bar():
    # Questrade's candles end at 12:01 at 12:17; live bars from 12:16 (the symbol was opened then)
    assert _gaps(ny(2026, 11, 17, 12, 1), ny(2026, 11, 17, 12, 16), ny(2026, 11, 17, 12, 17, 10)) == [
        ("lag", ("17 12:02", "17 12:16"))]
    # no live bar yet: up to the bar forming now
    assert _gaps(ny(2026, 11, 17, 12, 1), None, ny(2026, 11, 17, 12, 17, 10)) == [("lag", ("17 12:02", "17 12:17"))]
    # live bars right after the source's newest one (the symbol was live already): no hole
    assert _gaps(ny(2026, 11, 17, 12, 1), ny(2026, 11, 17, 12, 2), ny(2026, 11, 17, 12, 17, 10)) == []
    # current candles (no lag): the forming bar is not a hole
    assert _gaps(ny(2026, 11, 17, 12, 16), None, ny(2026, 11, 17, 12, 17, 10)) == []
    # a hole starting long ago is not the candles' lag (nothing traded, or the source stopped)
    assert _gaps(ny(2026, 11, 17, 11, 0), None, ny(2026, 11, 17, 12, 17, 10)) == []
    # 15m bars: the source's 11:45 bar ends 12:00, the live-built 12:15 bar follows
    assert _gaps(ny(2026, 11, 17, 11, 45), ny(2026, 11, 17, 12, 15), ny(2026, 11, 17, 12, 17), "15m") == [
        ("lag", ("17 12:00", "17 12:15"))]


def test_chart_gaps_never_mark_nights_and_stop_at_the_hours_shown():
    # yesterday's last candle 15:59, live bars from 09:45: only 09:30-09:45 is a hole, not the night
    bars = [ny(2026, 11, 16, 15, 59)] + [ny(2026, 11, 17, 9, 45) + timedelta(minutes=i) for i in range(5)]
    assert _gaps(ny(2026, 11, 16, 15, 59), ny(2026, 11, 17, 9, 45), ny(2026, 11, 17, 9, 50), bars=bars) == [
        ("lag", ("17 09:30", "17 09:45"))]
    # after the close (regular hours): the candles' last 15 minutes up to 16:00 only
    assert _gaps(ny(2026, 11, 17, 15, 45), None, ny(2026, 11, 17, 16, 20)) == [("lag", ("17 15:46", "17 16:00"))]
    assert _gaps(ny(2026, 11, 17, 15, 45), None, ny(2026, 11, 17, 16, 20), extended=True) == [
        ("lag", ("17 15:46", "17 16:20"))]
    assert _gaps(ny(2026, 11, 17, 15, 59), None, ny(2026, 11, 18, 3, 0)) == []               # night


def test_chart_gaps_mark_missing_spans_in_the_hours_shown_without_bars():
    newest = ny(2026, 11, 17, 11, 0)
    bars = [ny(2026, 11, 17, 9, 30) + timedelta(minutes=i) for i in range(60)] + [ny(2026, 11, 17, 10, 33)]
    missing = [(ny(2026, 11, 16, 18, 0), ny(2026, 11, 17, 12, 0))]           # no source could fill it
    got = _gaps(newest, None, ny(2026, 11, 17, 12, 0), missing=missing, bars=bars)
    assert got == [("missing", ("17 10:34", "17 12:00"))]                     # the 10:30-10:33 minutes are too short
    assert _gaps(newest, None, ny(2026, 11, 17, 12, 0), extended=True, missing=missing, bars=bars) == [
        ("missing", ("16 18:00", "16 20:00")), ("missing", ("17 04:00", "17 09:30")),
        ("missing", ("17 10:34", "17 12:00"))]


def test_day_vwap_is_typical_price_times_volume_and_resets_each_session():
    from optionlens.analytics.calendar import NY as _NY

    def bar(d, hh, mm, vol, h=11.0, lo=9.0, c=10.0, **extra):
        return {"ts": datetime(2026, 11, d, hh, mm, tzinfo=_NY), "high": h, "low": lo, "close": c, "volume": vol,
                **extra}
    bars = [bar(17, 9, 30, 100), bar(17, 9, 35, 300, h=13.0, lo=11.0, c=12.0), bar(17, 16, 5, 50),   # 16:05: after hours
            bar(18, 9, 30, 10, h=21.0, lo=19.0, c=20.0)]
    assert intraday.day_vwap(bars) == [10.0, pytest.approx((1000 + 3600) / 400), None, 20.0]    # a new session restarts
    assert intraday.day_vwap([bar(17, 9, 30, None)]) == [None]                                  # no volume: unknown


def test_day_vwap_never_uses_a_sources_vwap_field_the_running_vwap_shape():
    """Questrade's candle `VWAP` behaves as the running session VWAP: weighting it by each candle's volume (the old
    rule) lags and flattens the line, as on SPY 2026-12-02 (738.879 vs 739.228 at 19:45Z). The rule ignores it."""
    from optionlens.analytics.calendar import NY as _NY
    closes = [100.0, 104.0, 108.0, 112.0]
    bars, pv, v = [], 0.0, 0
    for i, c in enumerate(closes):
        pv, v = pv + c * 1000, v + 1000
        bars.append({"ts": datetime(2026, 11, 17, 9, 30 + i, tzinfo=_NY), "high": c, "low": c, "close": c,
                     "volume": 1000, "vwap": pv / v})                        # the running VWAP, as the candle sends it
    assert intraday.day_vwap(bars) == [100.0, 102.0, 104.0, 106.0]
    double = [sum(b["vwap"] for b in bars[:i + 1]) / (i + 1) for i in range(4)]   # what weighting the field gave
    assert double[-1] == pytest.approx(103.0) and double[-1] < intraday.day_vwap(bars)[-1]


def test_day_vwap_with_extended_hours_runs_from_the_pre_market_through_after_hours():
    from optionlens.analytics.calendar import NY as _NY

    def bar(d, hh, mm, vol, p):
        return {"ts": datetime(2026, 11, d, hh, mm, tzinfo=_NY), "high": p, "low": p, "close": p, "volume": vol}
    bars = [bar(17, 7, 0, 100, 8.0), bar(17, 9, 30, 100, 10.0), bar(17, 16, 5, 200, 13.0), bar(18, 4, 0, 10, 20.0)]
    assert intraday.day_vwap(bars) == [None, 10.0, None, None]                                      # regular hours only
    assert intraday.day_vwap(bars, extended=True) == [8.0, 9.0, pytest.approx((800 + 1000 + 2600) / 400), 20.0]


def test_session_vwap_is_anchored_at_the_current_trade_date():
    from optionlens.analytics.calendar import NY as _NY

    def bar(d, hh, mm, p, vol=100):
        return {"ts": datetime(2026, 11, d, hh, mm, tzinfo=_NY), "high": p, "low": p, "close": p, "volume": vol}
    bars = [bar(16, 9, 30, 50.0), bar(16, 15, 59, 52.0), bar(17, 7, 0, 8.0), bar(17, 9, 30, 10.0),
            bar(17, 9, 31, 12.0), bar(17, 16, 5, 13.0)]
    at = lambda hh, mm, d=17: datetime(2026, 11, d, hh, mm, tzinfo=_NY)   # noqa: E731
    # regular hours: today's regular session; extended: today from the pre-market on
    assert intraday.session_vwap(bars, at(9, 30) + timedelta(seconds=30), False) == 10.0   # 09:31 has not started
    assert intraday.session_vwap(bars, at(10, 0), False) == 11.0
    assert intraday.session_vwap(bars, at(10, 0), True) == pytest.approx(10.0)
    # after hours: the regular VWAP stays today's; the extended one counts the after-hours bar
    assert intraday.session_vwap(bars, at(16, 30), False) == 11.0
    assert intraday.session_vwap(bars, at(16, 30), True) == pytest.approx((8 + 10 + 12 + 13) / 4)
    # pre-market: the regular VWAP is the last regular session's (yesterday's), the extended one today's so far
    assert intraday.session_vwap(bars, at(7, 30), False) == 51.0
    assert intraday.session_vwap(bars, at(7, 30), True) == 8.0
    assert intraday.session_vwap(bars, at(4, 0, 18), True) is None                   # a new trade date, no bar yet
    assert intraday.vwap_anchor(at(7, 30), False) == (date(2026, 11, 16), at(9, 30, 16))
    assert intraday.vwap_anchor(at(7, 30), True) == (date(2026, 11, 17), at(4, 0))


async def test_after_the_switch_the_extended_view_includes_the_overnight_session(tmpdb, questrade, monkeypatch):
    """US 23/5 (analytics/sessions.py): Tuesday's trade date starts Monday 21:00 ET; its bars are asked for, shown in
    the extended view only (with Monday's, the trade date that just closed), and carry Tuesday's VWAP from 21:00."""
    fake, src = questrade
    fake.candle_hours = (0, 24)                                                  # a source with overnight candles
    monkeypatch.setattr(chain_source, "REGISTRY", {"questrade": lambda: src})
    now = ny(2026, 12, 15, 1, 0)                                                 # Tuesday 01:00 ET
    ext = await service.bars("AAPL", "15m", "1d", True, now=now)
    assert ext["start"] == ny(2026, 12, 13, 21, 0) and ext["has_overnight"] is True    # Monday from its night on
    assert ext["bars"][0]["ts"] == ny(2026, 12, 14, 0, 0) and ext["bars"][-1]["ts"] <= now   # the fake: no Sunday candles
    assert ext["gaps"] == [] and ext["missing"] == []
    tue = next(b for b in ext["bars"] if b["ts"] == ny(2026, 12, 14, 21, 0))
    assert tue["vwap"] == pytest.approx((tue["high"] + tue["low"] + tue["close"]) / 3)   # restarts at 21:00
    kinds = {b["ts"].astimezone(NY).time(): b["session"] for b in ext["bars"] if b["ts"] >= ny(2026, 12, 14, 0, 0)}
    assert (kinds[time(0, 0)], kinds[time(4, 0)], kinds[time(9, 30)], kinds[time(16, 0)], kinds[time(21, 0)]) \
        == ("overnight", "pre", "regular", "post", "overnight")                  # each bar's session (sessions.py)
    assert ext["trade_date_end"] == ny(2026, 12, 15, 20, 0)
    assert candle_calls(fake)[0].url.params["startTime"] == "2026-12-13T21:00:00-05:00"     # overnight hours asked for
    reg = await service.bars("AAPL", "15m", "1d", False, now=now)
    assert reg["has_overnight"] is False and reg["bars"]                         # Monday's regular session
    assert all(intraday.is_regular(b["ts"]) for b in reg["bars"])
    assert reg["bars"][0]["ts"] == ny(2026, 12, 14, 9, 30)
