"""Volume profile service (services/volume_profile.py): which bars feed which range (1m for 1d/5d whatever the chart
shows, 5m for 1m, 15m for 3m, daily from 6m on), live-built bars included, extended hours on/off, and
bad requests. Offline: bars stored directly, the clock pinned."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from optionlens import db, live
from optionlens.analytics import intraday
from optionlens.analytics.calendar import NY
from optionlens.models import Bar, IntradayBar
from optionlens.repo import bars as bars_repo
from optionlens.repo import intraday as repo
from optionlens.repo import symbols as symbols_repo
from optionlens.services import context as ctx
from optionlens.services import intraday as intraday_svc
from optionlens.services import volume_profile as service
from optionlens.services.errors import BadRequest

NOW = datetime(2026, 11, 17, 12, 0, 30, tzinfo=NY)          # a Tuesday, mid-session


def ny(*a) -> datetime:
    return datetime(*a, tzinfo=NY)


def minute(t: datetime, lo: float, hi: float, v: int, up: bool = True) -> IntradayBar:
    return IntradayBar(t.astimezone(timezone.utc), lo if up else hi, hi, lo, hi if up else lo, v)


@pytest.fixture
def tmpdb(tmp_path, monkeypatch):
    db.close()
    db.connect(tmp_path / "t.duckdb")
    symbols_repo.upsert_symbols([{"symbol": "AAPL", "kind": "stock"}])
    # a year of daily bars: price 100 + i/10, volume 1,000 a day
    days = [date(2025, 11, 17) + timedelta(days=i) for i in range(366)]
    bars_repo.upsert_bars([Bar("AAPL", d, 100 + i / 10, 101 + i / 10, 99 + i / 10, 100.5 + i / 10, 1000)
                           for i, d in enumerate(days) if d.weekday() < 5])
    monkeypatch.setattr(ctx, "today", lambda: NOW.date())
    monkeypatch.setattr(live, "pending_bars", lambda sym: [])
    intraday_svc._locks.clear()
    yield
    db.close()


def store_session(day: int = 17, until: datetime = ny(2026, 11, 17, 11, 30)) -> None:
    """1m bars of the 17th from 08:00 (pre-market 08:00-09:29 at 50-51, volume 10) and the regular session from 09:30
    to `until` (at 200-202, volume 100), stored as fetched from 04:00 to `until`."""
    bars, t = [], ny(2026, 11, day, 8, 0)
    while t < until:
        regular = intraday.is_regular(t.astimezone(timezone.utc))
        bars.append(minute(t, 200, 202, 100) if regular else minute(t, 50, 51, 10))
        t += timedelta(minutes=1)
    repo.store("AAPL", "1m", bars, [(ny(2026, 11, day, 4, 0), until)], "ibkr", None, NOW,
               NOW - intraday.RETENTION["1m"])


async def test_intraday_ranges_use_1m_bars_regular_hours_unless_extended(tmpdb):
    store_session()
    p = await service.profile("aapl", "1d", now=NOW)
    n = 120                                                   # 09:30..11:29
    assert (p["symbol"], p["interval"], p["approximate"], p["bars"]) == ("AAPL", "1m", False, n)
    assert p["total_volume"] == pytest.approx(100 * n) and len(p["bins"]) == service.DEFAULT_BINS
    assert p["bins"][0]["low"] == 200 and p["bins"][-1]["high"] == 202
    assert p["start"] == ny(2026, 11, 17, 9, 30) and p["sources"] == ["ibkr"]
    assert p["value_area_high"] - p["value_area_low"] == pytest.approx(1.4, abs=0.05)   # 70% of a flat profile
    ext = await service.profile("AAPL", "1d", extended=True, now=NOW)
    assert ext["bars"] == n + 90 and ext["total_volume"] == pytest.approx(100 * n + 10 * 90)
    assert ext["bins"][0]["low"] == 50 and ext["poc"] > 199                   # most volume in the regular session
    assert ext["bins"][0]["volume"] == pytest.approx(900)                     # the pre-market at 50-51
    five = await service.profile("AAPL", "5d", now=NOW)                       # the 5D chart shows 5m: still 1m bars
    assert five["interval"] == "1m" and five["missing"]                       # earlier sessions not stored here


async def test_live_built_bars_are_included(tmpdb, monkeypatch):
    store_session()
    before = await service.profile("AAPL", "1d", now=NOW)
    live_1m = [minute(ny(2026, 11, 17, 11, 30) + timedelta(minutes=i), 210, 211, 50) for i in range(30)]
    repo.store_live({"AAPL": live_1m}, NOW)
    monkeypatch.setattr(live, "pending_bars", lambda sym: [minute(ny(2026, 11, 17, 12, 0), 211, 212, 7, up=False)])
    p = await service.profile("AAPL", "1d", now=NOW)
    assert p["bars"] == before["bars"] + 31 and p["total_volume"] == pytest.approx(before["total_volume"] + 30 * 50 + 7)
    assert p["bins"][-1]["high"] == 212 and p["bins"][-1]["down_volume"] > 0    # the forming minute closed down
    assert p["sources"] == ["ibkr", "live"]


async def test_a_window_of_the_range_profiles_only_its_bars(tmpdb):
    store_session()
    late = minute(ny(2026, 11, 17, 11, 0), 300, 302, 1000)               # a busy half hour at a higher price
    repo.store("AAPL", "1m", [minute(ny(2026, 11, 17, 11, 0) + timedelta(minutes=i), 300, 302, 1000) for i in range(30)],
               [(ny(2026, 11, 17, 11, 0), ny(2026, 11, 17, 11, 30))], "ibkr", None, NOW, NOW - intraday.RETENTION["1m"])
    whole = await service.profile("AAPL", "1d", now=NOW)
    assert whole["bars"] == 120 and whole["poc"] > 300
    early = await service.profile("AAPL", "1d", now=NOW, end=ny(2026, 11, 17, 10, 59).isoformat())
    assert (early["bars"], early["start"], early["end"]) == (90, ny(2026, 11, 17, 9, 30), ny(2026, 11, 17, 10, 59))
    assert early["bins"][-1]["high"] == 202 and 200 < early["poc"] < 202
    tail = await service.profile("AAPL", "1d", now=NOW, start=late.ts.isoformat().replace("+00:00", "Z"))
    assert tail["bars"] == 30 and tail["bins"][0]["low"] == 300 and tail["total_volume"] == pytest.approx(30_000)
    assert (await service.profile("AAPL", "1d", now=NOW, start="2026-11-18T00:00:00Z"))["bins"] == []
    days = await service.profile("AAPL", "6m", now=NOW, start="2026-11-02", end="2026-11-06")
    assert days["bars"] == 5 and (days["start"], days["end"]) == (date(2026, 11, 2), date(2026, 11, 6))
    with pytest.raises(BadRequest):
        await service.profile("AAPL", "1d", now=NOW, start="yesterday")


async def test_long_ranges_use_daily_bars_and_say_it_is_approximate(tmpdb):
    p = await service.profile("AAPL", "6m", now=NOW)
    assert (p["interval"], p["approximate"], p["extended"], p["missing"]) == ("1d", True, False, [])
    assert p["start"] >= NOW.date() - timedelta(days=183) and p["end"] == NOW.date()
    assert p["total_volume"] == pytest.approx(1000 * p["bars"]) and 120 <= p["bars"] <= 135
    y = await service.profile("AAPL", "1y", bins=20, now=NOW)
    assert len(y["bins"]) == 20 and y["bars"] > p["bars"]


async def test_without_intraday_bars_the_profile_is_empty_with_the_missing_spans(tmpdb):
    for rng, interval in (("1d", "1m"), ("1m", "5m"), ("3m", "15m")):
        p = await service.profile("AAPL", rng, now=NOW)
        assert (p["interval"], p["bars"], p["bins"], p["poc"]) == (interval, 0, [], None) and p["missing"]


async def test_bad_range_or_bins(tmpdb):      # an unknown symbol: tests/api/test_volume_profile_api.py
    with pytest.raises(BadRequest):
        await service.profile("AAPL", "2d", now=NOW)
    with pytest.raises(BadRequest):
        await service.profile("AAPL", "1d", bins=5, now=NOW)
