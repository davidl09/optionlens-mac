"""US 23/5 trading (analytics/sessions.py): the overnight session from trade date US_OVERNIGHT_FROM (Sunday 2026-12-06
21:00 ET) and everything that follows the one session definition: live sessions and status, option gating, the
overnight change basis, intraday windows / day boundaries / VWAP / gaps, live-built bars, the extended-hours schedule
and collection. The same instants before the switch keep the 04:00-20:00 schedule."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta, timezone

import pytest

from optionlens.analytics import intraday, sessions
from optionlens.analytics.calendar import NY
from optionlens.jobs import extended as extended_job
from optionlens.jobs.scheduler import extended_hours
from optionlens.live.bars import MinuteBars
from optionlens.live.hub import LiveHub
from optionlens.live.session import next_live_start, options_trade, session_at
from optionlens.live.subscriptions import Wanted, for_sessions
from optionlens.models import ExtendedQuote, IntradayBar
from optionlens.repo.regular_closes import RegularCloses

from .test_live import Bridge, Clock, FakeDriver


def ny(*a) -> datetime:
    return datetime(*a, tzinfo=NY)


def kind(ts: datetime, market: str = "US"):
    w = sessions.window_at(ts, market)
    return (w.kind, w.day) if w else None


# ----------------------------------------------------------------------------- the definition
def test_the_switch_is_one_dated_constant():
    assert sessions.US_OVERNIGHT_FROM == date(2026, 12, 7)
    first = sessions.window(date(2026, 12, 7), "overnight")
    assert (first.start, first.end) == (ny(2026, 12, 6, 21, 0), ny(2026, 12, 7, 4, 0))
    assert sessions.window(date(2026, 12, 4), "overnight") is None                  # the Friday before: none


@pytest.mark.parametrize("ts, expected", [
    (ny(2026, 12, 6, 20, 59), None),                                    # Sunday before the first overnight session
    (ny(2026, 12, 6, 21, 0), ("overnight", date(2026, 12, 7))),         # Sunday 21:00 belongs to Monday
    (ny(2026, 12, 7, 0, 30), ("overnight", date(2026, 12, 7))),
    (ny(2026, 12, 7, 3, 59), ("overnight", date(2026, 12, 7))),
    (ny(2026, 12, 7, 4, 0), ("pre", date(2026, 12, 7))),
    (ny(2026, 12, 7, 9, 29), ("pre", date(2026, 12, 7))),
    (ny(2026, 12, 7, 9, 30), ("regular", date(2026, 12, 7))),
    (ny(2026, 12, 7, 15, 59), ("regular", date(2026, 12, 7))),
    (ny(2026, 12, 7, 16, 0), ("post", date(2026, 12, 7))),
    (ny(2026, 12, 7, 19, 59), ("post", date(2026, 12, 7))),
    (ny(2026, 12, 7, 20, 0), None),                                     # the pause
    (ny(2026, 12, 7, 20, 59), None),
    (ny(2026, 12, 7, 21, 0), ("overnight", date(2026, 12, 8))),         # Monday 21:00 belongs to Tuesday
    (ny(2026, 12, 10, 23, 0), ("overnight", date(2026, 12, 11))),       # Thursday night -> Friday
    (ny(2026, 12, 11, 20, 0), None),                                    # Friday 20:00: closed for the weekend
    (ny(2026, 12, 11, 21, 0), None),                                    # no overnight session before a Saturday
    (ny(2026, 12, 12, 2, 0), None),
    (ny(2026, 12, 12, 12, 0), None),                                    # Saturday
    (ny(2026, 12, 13, 21, 0), ("overnight", date(2026, 12, 14))),       # Sunday again
])
def test_a_week_after_the_switch(ts, expected):
    assert kind(ts) == expected


@pytest.mark.parametrize("ts, expected", [
    (ny(2026, 12, 24, 12, 59), ("regular", date(2026, 12, 24))),        # Christmas Eve: early close 13:00
    (ny(2026, 12, 24, 13, 0), ("post", date(2026, 12, 24))),            # post-market to 17:00
    (ny(2026, 12, 24, 16, 59), ("post", date(2026, 12, 24))),
    (ny(2026, 12, 24, 17, 0), None),                                    # post ends 4 h after the 13:00 close
    (ny(2026, 12, 24, 21, 0), None),                                    # no overnight session into Christmas
    (ny(2026, 12, 25, 22, 0), None),                                    # Christmas evening: Saturday next
    (ny(2026, 12, 27, 21, 0), ("overnight", date(2026, 12, 28))),
    (ny(2026, 12, 31, 21, 0), None),                                    # New Year's Eve: no session into the holiday
    (ny(2027, 1, 17, 21, 0), None),                                     # Sunday before MLK day (a holiday)
    (ny(2027, 1, 18, 21, 0), ("overnight", date(2027, 1, 19))),         # the holiday's evening leads into Tuesday
])
def test_holidays_and_early_closes(ts, expected):
    assert kind(ts) == expected


@pytest.mark.parametrize("ts, expected", [                              # the same instants before the switch
    (ny(2026, 11, 29, 21, 0), None),                                    # Sunday 21:00
    (ny(2026, 11, 30, 3, 59), None),
    (ny(2026, 11, 30, 4, 0), ("pre", date(2026, 11, 30))),
    (ny(2026, 11, 30, 9, 30), ("regular", date(2026, 11, 30))),
    (ny(2026, 11, 30, 16, 0), ("post", date(2026, 11, 30))),
    (ny(2026, 11, 30, 20, 0), None),
    (ny(2026, 11, 30, 21, 0), None),                                    # Monday 21:00: closed until 04:00
    (ny(2026, 12, 4, 21, 0), None),
])
def test_before_the_switch_the_old_schedule_applies(ts, expected):
    assert kind(ts) == expected


def test_canada_and_options_do_not_change():
    assert kind(ny(2026, 12, 7, 22, 0), "CA") is None
    assert sessions.live_kind_at(ny(2026, 12, 8, 5, 0), "CA") is None                # data hours only, no live session
    assert kind(ny(2026, 12, 8, 9, 30), "CA") == ("regular", date(2026, 12, 8))
    assert [w.kind for w in sessions.windows(date(2026, 12, 8), "CA")] == ["pre", "regular", "post"]
    assert options_trade("regular") and not options_trade("overnight") and not options_trade("extended")


def test_trade_date_change_basis_and_next_start():
    assert sessions.trade_date(ny(2026, 12, 6, 22, 0)) == date(2026, 12, 7)
    assert sessions.change_basis(ny(2026, 12, 6, 22, 0)) == date(2026, 12, 4)     # Monday's quote vs Friday's close
    assert sessions.change_basis(ny(2026, 12, 7, 21, 30)) == date(2026, 12, 7)    # Tuesday's quote vs Monday's close
    assert sessions.change_basis(ny(2026, 12, 7, 18, 0)) == date(2026, 12, 4)     # post-market: still Monday's
    assert next_live_start(ny(2026, 12, 7, 20, 30)) == ny(2026, 12, 7, 21, 0)     # the pause ends at 21:00
    assert next_live_start(ny(2026, 12, 11, 20, 30)) == ny(2026, 12, 13, 21, 0)   # Friday -> Sunday 21:00
    assert next_live_start(ny(2026, 12, 24, 20, 30)) == ny(2026, 12, 27, 21, 0)   # over Christmas
    assert next_live_start(ny(2026, 11, 30, 20, 30)) == ny(2026, 12, 1, 4, 0)     # before the switch: 04:00
    assert next_live_start(ny(2026, 12, 7, 20, 30), "CA") == ny(2026, 12, 8, 9, 30)


def test_live_sessions():
    assert session_at(ny(2026, 12, 6, 21, 0)) == "overnight"
    assert session_at(ny(2026, 12, 7, 5, 0)) == "extended"
    assert session_at(ny(2026, 12, 7, 10, 0)) == "regular"
    assert session_at(ny(2026, 12, 7, 20, 30)) == "closed"
    assert session_at(ny(2026, 11, 30, 22, 0)) == "closed"
    assert session_at(ny(2026, 12, 7, 22, 0), "CA") == "closed"
    w = Wanted(frozenset({"AAPL", "RY.TO"}), {"AAPL261218C00200000": "AAPL"})
    at = ny(2026, 12, 7, 22, 0)
    sess = {m: session_at(at, m) for m in ("US", "CA")}
    assert for_sessions(w, sess) == Wanted(frozenset({"AAPL"}))            # US stocks overnight; no options, no Canada


# ----------------------------------------------------------------------------- the hub
def hub_at(ts: datetime, driver=None, closes=None):
    clock = Clock(ts.timestamp())
    h = LiveHub(lambda: driver, Bridge(), None, clock=clock, closes=closes)
    return h, clock


def test_hub_status_and_gating_in_each_window():
    c = "AAPL261218C00200000"
    for ts, state, detail in [
        (ny(2026, 12, 6, 21, 30), "live", "Overnight session: stock quotes only."),
        (ny(2026, 12, 7, 5, 0), "live", "Extended hours: stock quotes only."),
        (ny(2026, 12, 7, 10, 0), "live", None),
        (ny(2026, 12, 7, 17, 0), "live", "Extended hours: stock quotes only."),
        (ny(2026, 12, 7, 20, 30), "market_closed", "Live quotes resume Mon 21:00 ET."),
        (ny(2026, 12, 12, 12, 0), "market_closed", "Live quotes resume Sun 21:00 ET."),
        (ny(2026, 11, 30, 22, 0), "market_closed", "Live quotes resume Tue 04:00 ET."),   # before the switch
    ]:
        d = FakeDriver()
        h, clock = hub_at(ts, d)
        h.subscribe("w", Wanted(frozenset({"AAPL"}), {c: "AAPL"}))
        d.ok_at = clock.t
        h.reconcile()
        st = h.status()
        assert st["state"] == state, ts
        assert (st["detail"] or "").endswith(detail or "") and (detail is not None or st["detail"] is None), ts
        live_opts = ts.hour == 10
        assert d.wanted == (Wanted(frozenset({"AAPL"}), {c: "AAPL"}) if live_opts else
                            Wanted(frozenset({"AAPL"})) if state == "live" else Wanted()), ts
        assert h.bridge_wants()["options_open"] == {"US": live_opts, "CA": live_opts}, ts


def test_hub_options_only_overnight_is_market_closed_and_background_runs():
    d = FakeDriver()
    h, clock = hub_at(ny(2026, 12, 7, 23, 0), d)
    h.subscribe("w", Wanted(frozenset(), {"AAPL261218C00200000": "AAPL"}))
    st = h.status()
    assert st["state"] == "market_closed" and st["detail"].startswith("Options trade 09:30-16:00 ET")
    assert h._background_possible() is True                                     # followed symbols stay live overnight
    h.set_background(["MSFT"])
    h.reconcile()
    assert d.wanted.symbols == {"MSFT"}


def test_patches_carry_the_session_and_overnight_change_is_against_the_close_that_just_closed():
    reads = []
    closes = RegularCloses(read=lambda day: reads.append(day) or {"AAPL": 200.0})

    async def go():
        d = FakeDriver()
        h, clock = hub_at(ny(2026, 12, 7, 21, 30), d, closes)
        await h.start()
        try:
            h.subscribe("w", Wanted(frozenset({"AAPL", "MSFT"})))
            # before the closes are read: an explicit null change rather than one against Friday's close
            h.publish("questrade", {"AAPL": {"price": 210.0, "change": 15.0, "change_pct": 0.077, "prev_close": 195.0}}, {})
            first = h._pending_q["AAPL"]
            assert first["session"] == "overnight" and first["change"] is None and first["prev_close"] is None
            for _ in range(50):
                if not closes.stale(date(2026, 12, 7)):
                    break
                await asyncio.sleep(0.01)
            assert reads == [date(2026, 12, 7)]
            h.publish("questrade", {"AAPL": {"price": 211.0, "change": 16.0}, "MSFT": {"price": 400.0, "change": 3.0}}, {})
            a, m = h._pending_q["AAPL"], h._pending_q["MSFT"]
            assert (a["change"], a["prev_close"]) == (11.0, 200.0) and a["change_pct"] == pytest.approx(0.055)
            assert m["change"] is None                    # no close known: unknown, never the source's own change
        finally:
            await h.stop()
    asyncio.run(go())


def test_regular_session_patches_are_not_rebased():
    h, _ = hub_at(ny(2026, 12, 8, 10, 0), FakeDriver(), RegularCloses(read=lambda day: {"AAPL": 1.0}))
    h.subscribe("w", Wanted(frozenset({"AAPL"})))
    h.publish("questrade", {"AAPL": {"price": 210.0, "change": 15.0}}, {})
    assert h._pending_q["AAPL"]["change"] == 15.0 and h._pending_q["AAPL"]["session"] == "regular"


# ----------------------------------------------------------------------------- intraday
def test_window_day_boundary_and_session_windows():
    sun = ny(2026, 12, 13, 22, 0)
    assert intraday.window("1d", sun, True)[0] == ny(2026, 12, 10, 21, 0)          # Friday + Monday's night so far
    assert intraday.window("1d", sun, False)[0] == ny(2026, 12, 10, 21, 0)         # regular view: Friday (from its night)
    assert intraday.window("1d", ny(2026, 11, 29, 22, 0), True)[0] == ny(2026, 11, 27, 4, 0)   # before: Friday 04:00
    mon_noon, tue_noon = ny(2026, 12, 14, 12, 0), ny(2026, 12, 15, 12, 0)
    assert intraday.session_windows((mon_noon, tue_noon)) == [(mon_noon, ny(2026, 12, 14, 20, 0)),
                                                              (ny(2026, 12, 14, 21, 0), tue_noon)]
    assert intraday.session_windows((mon_noon, tue_noon), extended=False) == [
        (mon_noon, ny(2026, 12, 14, 16, 0)), (ny(2026, 12, 15, 9, 30), tue_noon)]
    assert intraday.in_sessions(ny(2026, 12, 14, 22, 0)) and not intraday.in_sessions(ny(2026, 12, 14, 20, 30))
    assert not intraday.in_sessions(ny(2026, 11, 30, 22, 0))
    assert not intraday.is_regular(ny(2026, 12, 14, 22, 0))
    # sources are asked for the overnight hours too: Monday 00:00-04:00, 04:00-20:00, 21:00-04:00, 04:00-20:00,
    # 21:00-24:00 = 46 h of Monday and Tuesday (32 h before the switch)
    hours = lambda ws: sum((b - a for a, b in ws), timedelta()) / timedelta(hours=1)   # noqa: E731
    assert hours(intraday.session_windows((ny(2026, 12, 14, 0, 0), ny(2026, 12, 16, 0, 0)))) == 46
    assert hours(intraday.session_windows((ny(2026, 11, 30, 0, 0), ny(2026, 12, 2, 0, 0)))) == 32
    req = intraday.request_windows((ny(2026, 12, 14, 0, 0), ny(2026, 12, 16, 0, 0)), "1h", 5000)
    assert req == [(ny(2026, 12, 14, 0, 0), ny(2026, 12, 16, 0, 0))]                # grouped into one request


def b(ts: datetime, price: float, volume: int) -> dict:
    return {"ts": ts.astimezone(timezone.utc), "open": price, "high": price, "low": price, "close": price,
            "volume": volume, "vwap": None}


def test_vwap_restarts_at_the_overnight_session_and_gaps_skip_the_pause():
    bars = [b(ny(2026, 12, 14, 19, 58), 100.0, 10), b(ny(2026, 12, 14, 19, 59), 102.0, 10),
            b(ny(2026, 12, 14, 21, 0), 110.0, 5), b(ny(2026, 12, 14, 21, 1), 112.0, 5)]
    vw, how = intraday.day_vwap(bars, extended=True)
    assert vw == [100.0, 101.0, 110.0, 111.0] and how == "computed"               # Tuesday's VWAP starts at 21:00
    assert intraday.day_vwap(bars, extended=False)[0] == [None] * 4
    ts = [x["ts"] for x in bars]
    now = ny(2026, 12, 14, 21, 2)
    # nothing missing: the 20:00-21:00 pause is never a hole
    assert intraday.chart_gaps(ts, ts[-1], None, [], "1m", now, True) == []
    # a missing span across the pause marks only the session minutes
    miss = [(ny(2026, 12, 14, 19, 0).astimezone(timezone.utc), ny(2026, 12, 14, 21, 0).astimezone(timezone.utc))]
    gaps = intraday.chart_gaps(ts, ts[-1], None, miss, "1m", now, True)
    assert gaps == [("missing", (ny(2026, 12, 14, 19, 0), ny(2026, 12, 14, 19, 58)))]
    # overnight hours with no bars, unfilled: a hole in the extended view, none in the regular view
    miss = [(ny(2026, 12, 14, 22, 0).astimezone(timezone.utc), ny(2026, 12, 14, 23, 0).astimezone(timezone.utc))]
    assert intraday.chart_gaps([], None, None, miss, "1m", ny(2026, 12, 15, 1, 0), True) == [
        ("missing", (ny(2026, 12, 14, 22, 0), ny(2026, 12, 14, 23, 0)))]
    assert intraday.chart_gaps([], None, None, miss, "1m", ny(2026, 12, 15, 1, 0), False) == []


def test_live_bars_are_built_overnight_after_the_switch_only():
    def run(day_evening: datetime) -> list[IntradayBar]:
        mb = MinuteBars()
        t0 = day_evening.timestamp()
        mb.tick("AAPL", 100.0, 1000, False, t0)
        mb.tick("AAPL", 101.0, 1100, False, t0 + 10)
        return mb.pending("AAPL")
    assert [x.close for x in run(ny(2026, 12, 14, 22, 0))] == [101.0]
    assert run(ny(2026, 11, 30, 22, 0)) == []                                       # before: closed, anchors only
    assert run(ny(2026, 12, 14, 20, 30)) == []                                      # the pause


# ----------------------------------------------------------------------------- jobs
def test_extended_quotes_schedule_includes_the_overnight_session():
    s = extended_hours(5)
    mon = s.times_on(date(2026, 12, 14))
    assert mon[0] == time(0, 0) and time(3, 55) in mon and time(4, 0) in mon        # Monday's own overnight tail
    assert time(9, 25) in mon and time(9, 30) not in mon and time(16, 0) in mon and time(19, 55) in mon
    assert time(20, 0) not in mon and time(20, 55) not in mon and time(21, 0) in mon and mon[-1] == time(23, 55)
    assert time(21, 0) not in s.times_on(date(2026, 12, 18))                           # Friday evening
    assert s.times_on(date(2026, 12, 19)) == []                                        # Saturday
    sun = s.times_on(date(2026, 12, 20))
    assert sun[0] == time(21, 0) and len(sun) == 36                                 # Sunday 21:00-23:55
    old = s.times_on(date(2026, 11, 30))                                               # before the switch
    assert old[0] == time(4, 0) and old[-1] == time(19, 55) and time(21, 0) not in old
    assert "overnight" in s.label


def test_overnight_collection_is_stored_under_the_next_trade_date(monkeypatch):
    stored = []

    class Src:
        name = "questrade"

        def unavailable(self):
            return None

        async def fetch_extended(self, symbols):
            at = datetime.now(timezone.utc)
            return [ExtendedQuote("XYZ", at, 51.0, 50.0, 10, at, None, False)]

    monkeypatch.setattr(extended_job, "_sources", lambda: [Src()])
    monkeypatch.setattr(extended_job, "_symbols", lambda: ["XYZ"])
    monkeypatch.setattr(extended_job, "store", lambda market, day, quotes, source: (stored.append((market, day)), (1, []))[1])
    msg = asyncio.run(extended_job.collect(ny(2026, 12, 13, 22, 0)))
    assert msg == "questrade: 1 overnight quotes of 1 symbols" and stored == [("overnight", date(2026, 12, 14))]
    assert asyncio.run(extended_job.collect(ny(2026, 12, 14, 20, 30))).startswith("skipped")   # the pause
    assert asyncio.run(extended_job.collect(ny(2026, 11, 29, 22, 0))).startswith("skipped")    # before the switch
