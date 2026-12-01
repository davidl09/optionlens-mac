"""Overnight-session quotes (US 23/5, analytics/sessions.py) on the stored side: the change basis is the stored close of
the session that just closed (analytics/overnight.py, repo/regular_closes.py), IBKR pushes are rebased where stored, an overnight quote is not
"after hours" (frozen closing data) and never becomes a daily bar, and the overnight movers measure against that
close."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from optionlens import db
from optionlens.analytics.calendar import NY
from optionlens.models import Bar, ExtendedQuote
from optionlens.repo import bars as bars_repo
from optionlens.repo import extended as extended_repo
from optionlens.repo import quotes as quotes_repo
from optionlens.repo import symbols as symbols_repo
from optionlens.services import context as ctx
from optionlens.services import ingest
from optionlens.services.reports import stocks


def ny(*a) -> datetime:
    return datetime(*a, tzinfo=NY)


MON, FRI = date(2026, 12, 14), date(2026, 12, 11)


@pytest.fixture
def tmpdb(tmp_path):
    db.close()
    db.connect(tmp_path / "t.duckdb")
    symbols_repo.upsert_symbols([{"symbol": s, "kind": "stock"} for s in ("AAPL", "MSFT", "RY.TO")])
    bars_repo.upsert_bars([Bar("AAPL", FRI, 190, 196, 189, 195.0, 1000), Bar("AAPL", MON, 196, 201, 195, 200.0, 1000),
                           Bar("MSFT", FRI, 400, 401, 399, 400.0, 1000), Bar("RY.TO", MON, 150, 151, 149, 150.0, 1000)])
    yield
    db.close()


def test_the_overnight_basis_is_the_close_that_just_closed(tmpdb):
    from optionlens.analytics.overnight import basis_day
    from optionlens.repo.regular_closes import CLOSES
    assert basis_day(ny(2026, 12, 14, 22, 0), "US") == MON and basis_day(ny(2026, 12, 15, 2, 0), "US") == MON
    assert basis_day(ny(2026, 12, 13, 22, 0), "US") == FRI                       # Sunday night: Friday's close
    assert basis_day(ny(2026, 12, 14, 18, 0), "US") is None                      # post-market: not overnight
    assert basis_day(ny(2026, 11, 30, 22, 0), "US") is None                      # before the switch: closed
    assert basis_day(ny(2026, 12, 14, 22, 0), "CA") is None
    assert CLOSES.lookup(MON, "AAPL") == 200.0 and CLOSES.lookup(MON, "MSFT") is None


def test_ibkr_quotes_pushed_overnight_change_against_that_close(tmpdb):
    body = {"source": "ibkr", "delayed": False, "quotes": [
        {"symbol": "AAPL", "price": 210.0, "change": 15.0, "change_pct": 0.0769, "prev_close": 195.0,
         "ts": ny(2026, 12, 14, 22, 0).astimezone(timezone.utc)},
        {"symbol": "MSFT", "price": 410.0, "change": 10.0, "change_pct": 0.025, "prev_close": 400.0,
         "ts": ny(2026, 12, 14, 22, 0).astimezone(timezone.utc)}]}
    ingest.quotes(body, now=ny(2026, 12, 14, 22, 0))
    a, m = quotes_repo.get_quote("AAPL"), quotes_repo.get_quote("MSFT")
    assert (a.change, a.prev_close) == (10.0, 200.0) and a.change_pct == pytest.approx(0.05)
    assert (m.change, m.prev_close) == (None, None)                                 # no close known: unknown


def test_an_overnight_quote_is_live_data_not_an_after_hours_close(tmpdb):
    ts = ny(2026, 12, 15, 1, 0).astimezone(timezone.utc)
    quotes_repo.merge_quotes([{"symbol": "MSFT", "ts": ts, "price": 410.0, "change": 10.0, "change_pct": 0.025}],
                             "questrade", False)
    bars = ctx.load_bars("MSFT", FRI - timedelta(days=5))
    assert [b.date for b in bars] == [FRI]                     # no Monday bar from an overnight price
    q = ctx.quote_dict("MSFT", bars)
    assert q["price"] == 410.0 and q["after_hours"] is False
    post = ny(2026, 12, 14, 17, 0).astimezone(timezone.utc)    # an after-hours quote (unchanged behaviour)
    quotes_repo.merge_quotes([{"symbol": "AAPL", "ts": post, "price": 201.0}], "ibkr", False)
    assert ctx.quote_dict("AAPL", ctx.load_bars("AAPL", FRI - timedelta(days=5)))["after_hours"] is True


def test_overnight_movers_measure_against_the_stored_close(tmpdb):
    tue = date(2026, 12, 15)
    at = ny(2026, 12, 15, 1, 0).astimezone(timezone.utc)
    extended_repo.upsert("overnight", tue, [
        ExtendedQuote("AAPL", at, 210.0, 199.0, 5000, at - timedelta(minutes=2), False, False),
        ExtendedQuote("MSFT", at, 404.0, 401.0, 100, ny(2026, 12, 14, 15, 59).astimezone(timezone.utc), False, False),
    ], "questrade")
    rows = stocks.questrade_extended("overnight")
    assert set(rows) == {"AAPL"}                                 # MSFT's last trade was not overnight
    assert rows["AAPL"]["ext_change"] == 10.0 and rows["AAPL"]["ext_change_pct"] == pytest.approx(0.05)
    assert rows["AAPL"]["ext_updated"] == "00:58 ET"
