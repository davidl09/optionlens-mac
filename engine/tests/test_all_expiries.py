"""Every listed expiry (docs/INTEGRATION.md §6 "Expiries", §7): which expiries a chain covers (first N + the standard
monthlies within a year, holiday-shifted ones included), the widened strike band of one expiry fetched on demand,
Questrade's single-expiry fetch end to end (fake HTTP), storage that keeps the other expiries of the session, the
expiry list with `stored` flags, refresh rounds of one expiry, and the per-symbol views on a sparse set of stored
expiries. Clocks are pinned."""
from __future__ import annotations

import dataclasses
import json
from datetime import date, datetime, timezone

import pytest

from optionlens.analytics import expiries
from optionlens.analytics.calendar import NY, NYSE, TSX
from optionlens.jobs import bridge_plan, chains
from optionlens.mcp.catalog import CURATED
from optionlens.models import ChainSnapshot
from optionlens.repo import metrics as metrics_repo
from optionlens.repo import options as options_repo
from optionlens.services import context as ctx
from optionlens.services import refresh, symbol_gex, symbol_options, symbol_vol
from optionlens.services.errors import BadRequest, ExpiryNotStored
from optionlens.sources import chain_source
from optionlens.sources.osi import format_osi
from optionlens.sources.questrade import mapping, source as source_mod
from optionlens.sources.questrade.source import QuestradeSource

from .questrade_fake import FakeQuestrade
from .test_chain_sources import ny, payload, snap, tmpdb  # noqa: F401  (fixtures)

TODAY = date(2026, 12, 1)


# ----------------------------------------------------------------------------- which expiries a chain covers
def _fridays_and_dailies(start: date, end: date) -> list[date]:
    """Listed expiries like SPY's: every weekday through ~2 months out, then the Fridays (the June 2027 monthly on
    Thursday the 17th: Juneteenth is observed on Friday the 18th, which lists nothing)."""
    out, d = [], start
    while d <= end:
        near = (d - start).days < 60
        if (near and d.weekday() < 5) or d.weekday() == 4:
            out.append(d)
        d = date.fromordinal(d.toordinal() + 1)
    out = [d for d in out if d != date(2027, 6, 18)] + [date(2027, 6, 17)]
    return sorted(set(out))


def test_first_eight_plus_the_monthlies_within_a_year_holiday_shifted_included():
    listed = _fridays_and_dailies(TODAY, date(2028, 1, 31))
    picks = expiries.chain_expiries(listed, TODAY, 8, NYSE)
    first8 = [date(2026, 12, d) for d in (1, 2, 3, 4, 7, 8, 9, 10)]
    monthlies = [date(2026, 12, 18), date(2027, 1, 15), date(2027, 2, 19), date(2027, 3, 19), date(2027, 4, 16),
                 date(2027, 5, 21), date(2027, 6, 17), date(2027, 7, 16), date(2027, 8, 20), date(2027, 9, 17),
                 date(2027, 10, 15), date(2027, 11, 19)]
    assert picks == first8 + monthlies                          # 2027-12-17 is past the year
    assert expiries.chain_expiries(listed, TODAY, 8) == first8  # without monthlies: the first 8 alone
    assert expiries.monthly_expiries(NYSE, TODAY) == monthlies  # what the bridge is told (wants.monthly_expiries)
    # the Montréal Exchange's June 2027 monthly stays on Friday the 18th (no Juneteenth in Canada)
    assert date(2027, 6, 18) in expiries.monthly_expiries(TSX, TODAY)


def test_one_expiry_on_demand_gets_a_band_widened_with_time():
    assert expiries.band(7 / 365, 0.20) == expiries.BASE_BAND                 # near: 2.5σ√T is under 25%
    assert expiries.band(2.0, 0.20) == pytest.approx(2.5 * 0.20 * 2 ** 0.5)   # a 2-year LEAPS: ±71%
    assert expiries.band(2.0, 0.90) == expiries.MAX_BAND                      # the lower edge stays above 0
    assert expiries.band(2.0, None) == expiries.BASE_BAND                     # IV unknown: the base band


# ----------------------------------------------------------------------------- the Dec 10 coarse-strike question
def test_structure_with_a_dollar_grid_and_a_five_dollar_grid_keeps_every_strike():
    """SPY 2026-12-01 had 154 strikes $1 apart while 2026-12-10 had 30 $5 apart: the structure parse (root filter,
    multiplier filter, strike parsing, dedupe) keeps each expiry's grid exactly as listed."""
    def per_strike(strikes, base):
        return [{"strikePrice": k, "callSymbolId": base + i * 2, "putSymbolId": base + i * 2 + 1}
                for i, k in enumerate(strikes)]
    dollar = [600 + i for i in range(154)]
    five = [610 + 5 * i for i in range(30)]
    payload_ = {"optionChain": [
        {"expiryDate": "2026-12-01T00:00:00.000000-05:00",
         "chainPerRoot": [{"optionRoot": "SPY", "multiplier": 100, "chainPerStrikePrice": per_strike(dollar, 1000)}]},
        {"expiryDate": "2026-12-10T00:00:00.000000-05:00",
         "chainPerRoot": [{"optionRoot": "SPY", "multiplier": 100, "chainPerStrikePrice": per_strike(five, 5000)}]}]}
    exps, listed = mapping.listed_contracts(payload_, "SPY")
    assert sorted(exps) == [date(2026, 12, 1), date(2026, 12, 10)]
    strikes = {d: sorted({c.strike for c in listed.values() if c.expiry == d}) for d in exps}
    assert strikes[date(2026, 12, 1)] == [float(k) for k in dollar]
    assert strikes[date(2026, 12, 10)] == [float(k) for k in five]
    assert len(listed) == 2 * (154 + 30)


# ----------------------------------------------------------------------------- Questrade (fake HTTP)
NOW = datetime(2026, 11, 19, 15, 0, tzinfo=timezone.utc)


class _Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


@pytest.fixture
def qt(tmp_path, monkeypatch, tmpdb):
    fake = FakeQuestrade()
    src = QuestradeSource(tmp_path, expiries=2, moneyness=0.25, http=fake.http)
    monkeypatch.setattr(source_mod, "now_ny", lambda: NOW.astimezone(NY))
    monkeypatch.setattr(source_mod, "datetime", _Clock)
    monkeypatch.setattr(chains, "now_ny", lambda: NOW.astimezone(NY))
    return fake, src


def _filters(fake) -> list[list[dict]]:
    return [json.loads(r.content)["filters"] for r in fake.requests if r.url.path == "/v1/markets/quotes/options"]


def _stored(symbol: str) -> dict[date, int]:
    rows = options_repo.latest_by_symbol([symbol])[symbol]
    out: dict[date, int] = {}
    for e in rows["expiry"]:
        d = e.astype("datetime64[D]").item()
        out[d] = out.get(d, 0) + 1
    return out


async def test_questrade_chain_with_monthlies_lists_every_expiry(qt):
    fake, src = qt
    await src.tokens.connect("pasted-token")
    snap_ = await src.fetch_chain("XYZ", monthlies=True)
    # first 2 (11-20, 11-27) plus the monthly 12-18; 11-13 expired; one markets/quotes/options call
    assert sorted({c.expiry for c in snap_.contracts}) == [date(2026, 11, 20), date(2026, 11, 27), date(2026, 12, 18)]
    assert snap_.listed_expiries == (date(2026, 11, 20), date(2026, 11, 27), date(2026, 12, 18))
    assert [[f["expiryDate"][:10] for f in fs] for fs in _filters(fake)] == [["2026-11-20", "2026-11-27", "2026-12-18"]]
    plain = await src.fetch_chain("XYZ")
    assert sorted({c.expiry for c in plain.contracts}) == [date(2026, 11, 20), date(2026, 11, 27)]


async def test_questrade_single_expiry_on_demand_stores_that_expiry_only(qt):
    fake, src = qt
    await src.tokens.connect("pasted-token")
    await chains.refresh_chain(src, "XYZ")                       # the sweep's chain: first 2 expiries
    assert _stored("XYZ") == {date(2026, 11, 20): 10, date(2026, 11, 27): 10}
    assert options_repo.listed_expiries("XYZ", date(2026, 11, 19)) == [date(2026, 11, 20), date(2026, 11, 27),
                                                                       date(2026, 12, 18)]
    metrics_before = metrics_repo.get_metrics("XYZ")
    n = len(fake.requests)
    got = await chains.refresh_expiry(src, "XYZ", date(2026, 12, 18), 0.4)
    assert {c.expiry for c in got.contracts} == {date(2026, 12, 18)}
    # one filter, of that expiry, its own band (±40% of 100.2): every strike 70..130
    assert [(f["expiryDate"][:10], f["minstrikePrice"], f["maxstrikePrice"]) for f in _filters(fake)[-1]] == \
        [("2026-12-18", 60.12, 140.28)]
    assert len(fake.requests) - n == 3                           # symbol info cached: structure, quote, option quotes
    assert _stored("XYZ") == {date(2026, 11, 20): 10, date(2026, 11, 27): 10, date(2026, 12, 18): 14}
    assert metrics_repo.get_metrics("XYZ") == metrics_before    # one expiry is not the symbol's chain
    # the next sweep's chain of the same session keeps it; an expiry Questrade does not list is not stored
    await chains.refresh_chain(src, "XYZ")
    assert _stored("XYZ")[date(2026, 12, 18)] == 14
    assert await chains.refresh_expiry(src, "XYZ", date(2027, 1, 15), 0.4) is None
    assert date(2027, 1, 15) not in _stored("XYZ")


# ----------------------------------------------------------------------------- storage across sessions
def _expiry_snap(base: ChainSnapshot, expiry: date, fetched: datetime) -> ChainSnapshot:
    """The contracts of base's last expiry as a chain of `expiry` (a far expiry fetched on demand)."""
    last = max(c.expiry for c in base.contracts)
    rows = tuple(dataclasses.replace(c, expiry=expiry, osi=format_osi(c.symbol, expiry, c.right, c.strike))
                 for c in base.contracts if c.expiry == last)
    return dataclasses.replace(base, contracts=rows, fetched_at=fetched)


def _near(base: ChainSnapshot, n: int, fetched: datetime) -> ChainSnapshot:
    keep = sorted({c.expiry for c in base.contracts})[:n]
    return dataclasses.replace(base, contracts=tuple(c for c in base.contracts if c.expiry in keep), fetched_at=fetched)


def test_other_expiries_stay_served_within_their_session_only(tmpdb, payload):
    full = snap(payload, ny(2026, 11, 19, 10, 0))
    leaps = date(2029, 1, 19)
    chains.store_chain(_near(full, 3, ny(2026, 11, 19, 10, 0)), ny(2026, 11, 19, 10, 0), source="questrade")
    assert chains.store_expiry_chain(_expiry_snap(full, leaps, ny(2026, 11, 19, 10, 5)), source="questrade")
    assert leaps in _stored("AAPL")
    chains.store_chain(_near(full, 3, ny(2026, 11, 19, 11, 0)), ny(2026, 11, 19, 11, 0), source="ibkr")
    assert leaps in _stored("AAPL")                              # same session: kept, the near ones replaced
    chains.store_chain(_near(full, 3, ny(2026, 11, 20, 10, 0)), ny(2026, 11, 20, 10, 0), source="ibkr")
    assert leaps not in _stored("AAPL")                          # next session: an older expiry is not served on


# ----------------------------------------------------------------------------- views on sparse stored expiries
@pytest.fixture
def sparse(tmpdb, payload, monkeypatch):
    """AAPL: the first 8 expiries and one LEAPS stored, all 24 listed."""
    monkeypatch.setattr(ctx, "refresh", lambda s: {"symbol": s})
    monkeypatch.setattr(symbol_gex, "now_ny", lambda: ny(2026, 11, 19, 15, 0))
    fetched = ny(2026, 11, 19, 15, 0)
    full = snap(payload, fetched)
    listed = sorted({c.expiry for c in full.contracts})
    keep = set(listed[:8]) | {date(2028, 12, 15)}
    sparse_ = dataclasses.replace(full, contracts=tuple(c for c in full.contracts if c.expiry in keep),
                                  listed_expiries=tuple(listed))
    chains.store_chain(sparse_, fetched, source="questrade")
    ctx.invalidate()
    return listed, keep


def test_the_expiry_list_has_every_listed_expiry_with_stored_flags(sparse):
    listed, keep = sparse
    ch = symbol_options.chain("AAPL")
    assert [e["expiry"] for e in ch["expiries"]] == listed
    assert {e["expiry"] for e in ch["expiries"] if e["stored"]} == keep
    far = next(e for e in ch["expiries"] if e["expiry"] == date(2027, 6, 17))
    assert far["stored"] is False and far["fetched_at"] is None and far["is_monthly"] is True and far["dte"] == 210
    assert far["atm_iv"] is None and far["call_oi"] is None
    near = next(e for e in ch["expiries"] if e["stored"])
    assert near["fetched_at"] == ny(2026, 11, 19, 15, 0) and near["source"] == "questrade" and near["call_oi"] >= 0
    with pytest.raises(ExpiryNotStored) as e:
        symbol_options.chain("AAPL", "2027-06-17")
    assert e.value.code == "expiry_not_stored" and e.value.extra == {"expiry": "2027-06-17"}
    with pytest.raises(BadRequest):
        symbol_options.chain("AAPL", "2027-06-18")              # not listed at all
    assert symbol_options.chain("AAPL", "2028-12-15")["calls"]   # the stored LEAPS


def test_views_cope_with_sparse_stored_expiries(sparse):
    listed, keep = sparse
    for f in ("all", "near", "week", "30d", "2028-12-15"):
        g = symbol_gex.exposure("AAPL", f)
        assert set(g["selected_expiries"]) <= keep and len(g["expiries"]) == len(listed)
    assert symbol_gex.exposure("AAPL", "30d")["selected_expiries"] == sorted(keep)[:8]
    assert symbol_vol.skew("AAPL")["expiry"] in keep                         # default: the stored one nearest 30 DTE
    assert symbol_vol.skew("AAPL", "2028-12-15")["points"]
    term = symbol_vol.volatility("AAPL")["term_today"]
    assert [t["expiry"] for t in term] == sorted(keep)
    assert symbol_vol.iv_surface("AAPL", "delta", "iv")["expiries"]
    oi = symbol_options.open_interest("AAPL", "all")
    assert {m["expiry"] for m in oi["max_pain"]} == keep and len(oi["expiries"]) == len(listed)
    act = symbol_options.activity("AAPL", "all")
    assert {e["expiry"] for e in act["by_expiry"]} == keep and "stored" not in act["by_expiry"][0]


# ----------------------------------------------------------------------------- refresh rounds of one expiry
class ExpirySrc:
    name = "questrade"

    def __init__(self):
        self.calls: list[tuple] = []

    def connected(self):
        return True

    def unavailable(self):
        return None

    def problem(self):
        return None

    def status(self):
        return {}

    async def keepalive(self):
        return None

    async def fetch_chain(self, symbol, final=False, monthlies=False):
        raise AssertionError("an expiry round asks for the expiry only")

    async def fetch_expiry(self, symbol, expiry, moneyness):
        self.calls.append((symbol, expiry, moneyness))
        return self.snap(symbol, expiry)


async def test_an_expiry_round_fetches_that_expiry_with_a_widened_band(sparse, payload, monkeypatch):
    src = ExpirySrc()
    full = snap(payload, datetime.now(timezone.utc))
    src.snap = lambda s, e: _expiry_snap(full, e, datetime.now(timezone.utc))
    monkeypatch.setitem(chain_source.REGISTRY, "questrade", lambda: src)
    monkeypatch.setattr(refresh, "now_ny", lambda: ny(2026, 11, 19, 15, 0))

    async def no_visit(sym):
        return None
    monkeypatch.setattr(refresh.ondemand, "visit", no_visit)
    st = await refresh.start("AAPL", date(2028, 1, 21))
    await asyncio_gather()
    (sym, exp, band), = src.calls
    assert (sym, exp) == ("AAPL", date(2028, 1, 21)) and band > expiries.BASE_BAND   # 14 months: wider than ±25%
    st = refresh.status("AAPL", date(2028, 1, 21))
    assert st["expiry"] == date(2028, 1, 21) and st["moneyness"] == band and not st["pending"]
    assert [s["state"] for s in st["sources"]] == ["ok"] and st["served"]["source"] == "questrade"
    assert refresh.status("AAPL")["started_at"] is None          # the symbol's own round is separate
    assert date(2028, 1, 21) in {e["expiry"] for e in symbol_options.chain("AAPL")["expiries"] if e["stored"]}
    with pytest.raises(BadRequest):
        await refresh.start("AAPL", date(2028, 1, 22))           # no source lists it


async def asyncio_gather():
    import asyncio
    await asyncio.gather(*list(refresh._tasks))


# ----------------------------------------------------------------------------- the deep set and the MCP description
async def test_sweeps_ask_the_deep_symbols_for_monthlies(tmpdb, monkeypatch):
    asked: dict[str, bool] = {}

    class Src(ExpirySrc):
        async def fetch_chain(self, symbol, final=False, monthlies=False):
            asked[symbol] = monthlies
            return ChainSnapshot(snap_quote(symbol), (), NOW)
    src = Src()
    monkeypatch.setitem(chain_source.REGISTRY, "questrade", lambda: src)
    monkeypatch.setattr(bridge_plan, "deep_symbols", lambda now=None: ["AAPL"])
    await chains.sweep(["AAPL", "MSFT"])
    assert asked == {"AAPL": True, "MSFT": False}


def snap_quote(symbol):
    from optionlens.models import Quote
    return Quote(symbol=symbol, ts=NOW, price=100.0, change=None, change_pct=None, open=None, high=None, low=None,
                 prev_close=None, volume=None, bid=None, ask=None, iv30=None)


def test_mcp_chain_tool_documents_stored():
    d = CURATED["GET /api/symbol/{sym}/chain"].description
    assert "stored" in d and "expiry_not_stored" in d
    assert "expiry=" in CURATED["GET /api/symbol/{sym}/refresh"].description
