"""IV/HV z-score through the API and the reports: the universe frame's bulk column equals the per-symbol rule."""
from __future__ import annotations

from datetime import timedelta

import pytest

from optionlens.analytics import stats, vol
from optionlens.models import Bar
from optionlens.repo import bars, quotes, symbols, vol_history
from optionlens.services import context, symbol_vol
from optionlens.services.reports import universe

SYM = "IVZT"


@pytest.fixture
def ivzt(client):
    """A stock with AAPL's daily bars / 10 and 199 days of stored IV30 at a varying multiple of its HV20."""
    symbols.upsert_symbols([{"symbol": SYM, "name": "IV/HV z test", "kind": "stock"}])
    a = bars.get_bars("AAPL")
    bars.upsert_bars([Bar(SYM, d, o / 10, h / 10, lo / 10, c / 10, 1_000_000) for d, o, h, lo, c in zip(
        a["date"].astype(object).tolist(), a["open"].tolist(), a["high"].tolist(), a["low"].tolist(),
        a["close"].tolist())])
    b = stats.bar_arrays(context.load_bars(SYM))
    hv = vol.hv_series(b.close, 20)
    n = len(b)
    vol_history.upsert(SYM, "iv30", "test", [(b.dates[i], float(hv[i]) * (1.1 + 0.1 * ((i % 7) - 3)))
                                             for i in range(n - 199, n)])
    context.invalidate()
    return client


def test_summary_and_volatility_carry_the_z(ivzt):
    s = ivzt.get(f"/api/symbol/{SYM}/summary").json()
    z = s["iv_hv_z"]
    assert z["n"] == 199 and z["window"] == 252 and z["min_obs"] == 60 and z["reason"] is None
    assert s["iv_hv_ratio"] == pytest.approx(s["iv30"] / s["hv20"]) == pytest.approx(z["ratio"])
    assert z["z"] == pytest.approx((z["ratio"] - z["mean"]) / z["std"])
    v = ivzt.get(f"/api/symbol/{SYM}/volatility").json()
    assert v["iv_hv_z"] == z and v["iv_hv_ratio"] == s["iv_hv_ratio"]
    aapl = ivzt.get("/api/symbol/AAPL/summary").json()["iv_hv_z"]                    # one stored day
    assert aapl["z"] is None and aapl["reason"] == f"needs 60 days of IV history, has {aapl['n']}"


def test_report_column_equals_the_per_symbol_helper(ivzt):
    want = symbol_vol.iv_hv(SYM, stats.bar_arrays(context.load_bars(SYM)))["z"]
    start = context.today() - timedelta(days=universe.BARS_LOOKBACK_DAYS)
    series = {s: universe.with_live_bar(b, quotes.get_quote(s)) for s, b in bars.bars_since(start, [SYM]).items()}
    C: dict = {}
    universe._iv_hv_z_block(C, [SYM], {SYM: 0}, series)
    assert want is not None and C["ivhv_z"][0] == pytest.approx(want)


def test_iv_reports_show_the_column(client):
    cols = {r: {c["key"]: c for c in client.get(f"/api/reports/{r}").json()["columns"]}
            for r in ("iv-rankings", "iv-hv-premium", "stock-screener")}
    assert "default_hidden" not in cols["iv-rankings"]["ivhv_z"] and cols["iv-rankings"]["ivhv_z"]["fmt"] == "zscore"
    assert "default_hidden" not in cols["iv-hv-premium"]["ivhv_z"]
    assert cols["stock-screener"]["ivhv_z"]["default_hidden"] is True
