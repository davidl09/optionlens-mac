"""The volatility forecast over HTTP on the seeded AAPL fixtures (10 years of daily bars, earnings 2027-01-28 after the
close): GET /api/symbol/{sym}/vol-forecast, EV (forecast) in the screeners and the calculator (one pricing model, to
the cent), the scorecard's vol_forecast signal and the nightly job."""
from __future__ import annotations

import asyncio
import math
import re
from datetime import date

import pytest

from optionlens.analytics import strategies as st
from optionlens.jobs import scheduler, vol_forecast as job
from optionlens.repo import vol_forecasts as repo
from optionlens.analytics.calendar import NY
from optionlens.services import calc as calc_service, context, vol_forecast as svc


def test_term_structure(client):
    r = client.get("/api/symbol/AAPL/vol-forecast")
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["method"] == "har_blend" and v["asof"] == "2026-11-18" and 0 < v["weight_har"] <= 1
    assert [p["days"] for p in v["points"]] == list(svc.DEFAULT_HORIZONS)
    for p in v["points"]:
        assert 0.05 < p["forecast_vol"] < 1.0 and p["iv"] > 0
        # the blend of its components, in variance
        w = p["weight_har"]
        assert p["forecast_vol"] ** 2 == pytest.approx(w * p["har_vol"] ** 2 + (1 - w) * p["vrp_vol"] ** 2, rel=1e-9)
    # earnings 2027-01-28 (amc) react 2027-01-29: inside the 90-day horizon, not the 60-day one
    by = {p["days"]: p for p in v["points"]}
    assert not by[60]["earnings"] and by[60]["vol_with_earnings"] is None
    assert by[90]["earnings"] and by[90]["vol_with_earnings"] > by[90]["forecast_vol"]
    d = v["diagnostics"]
    assert d["n_origins"] >= 50 and d["n"] > 1000
    assert d["qlike_oos"] < d["qlike_hv30_oos"] and d["rmse_oos"] < d["rmse_hv30_oos"]


def test_horizons_param(client):
    v = client.get("/api/symbol/AAPL/vol-forecast?horizons=36,7").json()
    assert [p["days"] for p in v["points"]] == [7, 36]
    for bad in ("0", "7,9999", ",".join(str(i) for i in range(1, 30)), "x"):
        assert client.get(f"/api/symbol/AAPL/vol-forecast?horizons={bad}").status_code in (400, 422), bad


def test_screener_and_calculator_agree_on_the_forecast(client, monkeypatch):
    ca = context.load_chain_arrays("AAPL", ensure_fresh=False)
    monkeypatch.setattr(calc_service, "now_ny", lambda: ca.asof.astimezone(NY))   # the screener's "now": the as-of
    assert ca.vol_forecast is not None and ca.forecast.method == "har_blend"
    res = st.screen("strangles", ca, st.ScreenParams(dte_min=20, dte_max=40, pricing="mid"))
    rows = [r for r in res.rows() if r["ev_hv"] is not None]
    assert rows
    row = max(rows, key=lambda r: r["ev_hv"])
    assert row["ev_hv_basis"] == "har_blend"
    b = row["ev_vol_basis"]
    assert b["method"] == "har_blend" and not b["earnings"] and b["horizon"] == row["dte"]
    assert b["forecast_vol"] == pytest.approx(row["forecast_vol"]) and b["hv30"] == pytest.approx(ca.hv30)
    legs = [{**leg, "price": None} for leg in row["leg_list"]]
    idx = {(ca.expiries[e], float(k), "C" if c else "P"): i for i, (e, k, c) in enumerate(zip(ca.exp_idx, ca.strike, ca.is_call))}
    for leg in legs:
        leg["price"] = float(ca.mid[idx[(date.fromisoformat(leg["expiry"]), float(leg["strike"]), leg["right"])]])
    r = client.post("/api/calc/strategy", json={"symbol": "AAPL", "legs": legs})
    assert r.status_code == 200, r.text
    out = r.json()
    assert round(out["ev_hv"], 2) == round(row["ev_hv"], 2) and round(out["ev_iv"], 2) == round(row["ev_iv"], 2)
    assert out["ev_hv_basis"] == "har_blend" and out["ev_vol_basis"]["forecast_vol"] == pytest.approx(b["forecast_vol"])
    assert out["ev_vol_basis"]["iv"] == pytest.approx(b["iv"]) and out["ev_vol_basis"]["horizon"] == b["horizon"]


def test_ideas_carry_the_basis(client):
    ideas = client.get("/api/symbol/AAPL/ideas").json()
    rows = [i for i in ideas["by_edge"] + ideas["by_win_rate"] if i["ev_hv"] is not None]
    assert rows and all(i["ev_vol_basis"]["method"] == "har_blend" for i in rows)
    assert all(i["vol_flag"] in (None, st.VOL_FLAG) for i in rows)


def test_scorecard_vol_forecast_signal(client):
    assert svc.fit_symbol("AAPL") is not None
    sc = client.get("/api/signals/scorecard").json()
    vol = [s for s in sc["signals"] if s["signal"] == "vol_forecast"]
    pooled = next(s for s in vol if s["symbol"] is None)
    aapl = next(s for s in vol if s["symbol"] == "AAPL")
    d = repo.get("AAPL")["diagnostics"]
    assert aapl["metric"] == "qlike_reduction" and aapl["baseline"] == 0 and aapl["n"] == d["n_origins"]
    assert aapl["value"] == pytest.approx(1 - d["qlike_oos"] / d["qlike_hv30_oos"], rel=1e-4)
    assert aapl["ci"][0] <= aapl["value"] <= aapl["ci"][1]
    assert aapl["verdict"] in ("useful", "weak") and "HV30" in aapl["note"]
    assert pooled["n"] >= aapl["n"] and sc["available"] is True


def test_nightly_job_fits_served_symbols(client):
    assert scheduler.JOBS["vol_forecast"].catch_up
    msg = asyncio.run(job.nightly())
    assert re.match(r"fitted \d+ symbols in [0-9.]+s \(har_blend \d+", msg), msg
    row = repo.get_many(["AAPL"], losses=True)["AAPL"]
    assert row["method"] == "har_blend" and str(row["asof"]) == "2026-11-18" and len(row["loss"]) == len(row["origins"])
    assert math.isfinite(row["params"]["weight"])
