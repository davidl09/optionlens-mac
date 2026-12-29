"""GET /api/symbol/{sym}/volume-profile over HTTP on the fixtures: the daily path, intraday bars pushed by the bridge,
the VolumeProfile shape of types.ts, and errors like GET /bars."""
from __future__ import annotations

from datetime import datetime, time, timedelta

import pytest

from optionlens.analytics.calendar import NY, is_early_close, prev_trading_day
from optionlens.analytics.sessions import trade_date
from optionlens.services import intraday as intraday_svc

from .tsschema import load_types, mismatches


@pytest.fixture(autouse=True)
def _fresh_locks():
    intraday_svc._locks.clear()


def test_daily_ranges_are_approximate_and_match_the_types(client):
    schema = load_types().parse("VolumeProfile")
    r = client.get("/api/symbol/AAPL/volume-profile?range=1y&bins=40")
    body = r.json()
    assert r.status_code == 200 and mismatches(body, schema) == []
    assert body["interval"] == "1d" and body["approximate"] is True and len(body["bins"]) == 40
    assert body["value_area_low"] <= body["poc"] <= body["value_area_high"]
    assert body["value_area_volume"] >= 0.7 * body["total_volume"]
    assert sum(b["volume"] for b in body["bins"]) == pytest.approx(body["total_volume"])
    assert sum(b["up_volume"] + b["down_volume"] for b in body["bins"]) == pytest.approx(body["total_volume"])


def test_intraday_profile_from_bars_the_bridge_pushed(client):
    schema = load_types().parse("VolumeProfile")
    body = client.get("/api/symbol/DELL/volume-profile?range=1d").json()
    assert mismatches(body, schema) == [] and body["interval"] == "1m" and body["bins"] == [] and body["missing"]
    # the window's trade date: its end's (the window starts at the overnight session, 21:00 ET the day before)
    today = trade_date(datetime.fromisoformat(body["missing"][0]["end"]))
    day = today
    if datetime.fromisoformat(body["missing"][0]["end"]) < datetime.combine(day, time(10, 30), NY):
        day = prev_trading_day(day)     # (the trade date's 10:30 ET is still ahead, also from 20:00 ET the evening before)
    while is_early_close(day):
        day = prev_trading_day(day)
    # 60 one-minute bars 09:30..10:29 ET: 59 at 50-51 and one high-volume bar at 55
    bars = [{"ts": (datetime.combine(day, time(9, 30), NY) + timedelta(minutes=i)).isoformat(), "open": 50, "high": 51,
             "low": 50, "close": 51, "volume": 10} for i in range(59)]
    bars.append({"ts": datetime.combine(day, time(10, 29), NY).isoformat(), "open": 55, "high": 55, "low": 55,
                 "close": 55, "volume": 10_000})
    start = datetime.combine(day, time(4), NY).isoformat()
    end = datetime.combine(day, time(10, 30), NY).isoformat()
    push = {"source": "ibkr", "symbol": "DELL", "interval": "1m", "delayed": None,
            "spans": [{"start": start, "end": end}], "bars": bars}
    assert client.post("/api/ingest/intraday-bars", json=push).status_code == 200
    rng = "1d" if day == today else "5d"
    body = client.get(f"/api/symbol/DELL/volume-profile?range={rng}").json()
    assert mismatches(body, schema) == [] and body["sources"] == ["ibkr"] and body["bars"] == 60
    assert body["total_volume"] == 59 * 10 + 10_000 and body["bins"][0]["low"] == 50 and body["bins"][-1]["high"] == 55
    assert body["poc"] > 54.9 and body["value_area_high"] == 55                 # the 10,000 shares at 55


def test_errors_like_the_bars_endpoint(client):
    assert client.get("/api/symbol/ZZZZZ/volume-profile?range=1d").status_code == 404
    assert client.get("/api/symbol/AAPL/volume-profile?range=2d").status_code == 422
    assert client.get("/api/symbol/AAPL/volume-profile?range=1d&bins=5").status_code == 422
    assert client.get("/api/symbol/AAPL/volume-profile?range=1d&bins=x").status_code == 422
