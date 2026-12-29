"""Index dailies / weeklies listed apart from the index (SPXW.IN beside SPX.IN): the Questrade source merges the PM
root's listing into the chain, so SPX does not come out as monthlies only. Stub API, pinned clock."""
from __future__ import annotations

from datetime import date, datetime

import pytest

from optionlens.analytics.calendar import NY
from optionlens.sources.questrade import source as source_mod
from optionlens.sources.questrade.source import QuestradeSource

SPX, SPXW = 10, 20
MONTHLIES = ("2026-12-18", "2027-01-15")
DAILIES = ("2026-12-01", "2026-12-02", "2026-12-18")     # 12-18 is also an SPX (AM) monthly: both are kept
STRIKES = (5800, 6000, 6200)


def _chain(root: str, days: tuple[str, ...], base: int) -> dict:
    return {"optionChain": [{"expiryDate": f"{d}T00:00:00.000000-05:00", "chainPerRoot": [{
        "optionRoot": root, "multiplier": 100, "chainPerStrikePrice": [
            {"strikePrice": k, "callSymbolId": base + i * 100 + j * 2, "putSymbolId": base + i * 100 + j * 2 + 1}
            for j, k in enumerate(STRIKES)]}]} for i, d in enumerate(days)]}


class StubApi:
    def __init__(self, pm_listed: bool = True):
        self.pm_listed = pm_listed
        self.posts: list[dict] = []

    async def get(self, path: str, params: dict | None = None) -> dict:
        if path == "symbols/search":
            hit = {"SPX": ("SPX.IN", SPX), "SPXW": ("SPXW.IN", SPXW)}.get(params["prefix"])
            if hit is None or (hit[1] == SPXW and not self.pm_listed):
                return {"symbols": []}
            return {"symbols": [{"symbol": hit[0], "symbolId": hit[1], "securityType": "Index", "currency": "USD",
                                 "listingExchange": "CBOE"}]}
        if path in (f"symbols/{SPX}", f"symbols/{SPXW}"):
            return {"symbols": [{"symbolId": int(path.split("/")[1]), "hasOptions": True, "prevDayClosePrice": 6000}]}
        if path == f"symbols/{SPX}/options":
            return _chain("SPX", MONTHLIES, 1_000_000)
        if path == f"symbols/{SPXW}/options":
            return _chain("SPXW", DAILIES, 2_000_000)
        if path == "markets/quotes":
            return {"quotes": [{"symbol": "SPX.IN", "symbolId": SPX, "lastTradePrice": 6000.0, "delay": 0}]}
        raise AssertionError(path)

    async def post(self, path: str, body: dict) -> dict:
        self.posts.append(body)
        out = []
        for f in body["filters"]:
            base = 1_000_000 if f["underlyingId"] == SPX else 2_000_000
            days = MONTHLIES if f["underlyingId"] == SPX else DAILIES
            i = days.index(f["expiryDate"][:10])
            for j, k in enumerate(STRIKES):
                for r in (0, 1):
                    out.append({"symbolId": base + i * 100 + j * 2 + r, "bidPrice": 10, "askPrice": 11,
                                "volatility": 15, "openInterest": 50, "volume": 5, "delay": 0})
        return {"optionQuotes": out}


@pytest.fixture
def src(tmp_path, monkeypatch):
    monkeypatch.setattr(source_mod, "now_ny", lambda: datetime(2026, 12, 1, 11, 0, tzinfo=NY))
    s = QuestradeSource(tmp_path, expiries=3, moneyness=0.1, http=lambda: None)
    s.ids.put("SPX", SPX, datetime(2026, 12, 1))
    return s


async def test_spx_chain_takes_the_dailies_from_the_spxw_listing(src):
    src.api = api = StubApi()
    snap = await src.fetch_chain("SPX")
    assert snap.listed_expiries == (date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 18), date(2027, 1, 15))
    by_day = {}
    for c in snap.contracts:
        by_day.setdefault(c.expiry, set()).add(c.osi[:4])
    assert by_day == {date(2026, 12, 1): {"SPXW"}, date(2026, 12, 2): {"SPXW"}, date(2026, 12, 18): {"SPXW", "SPX2"}}
    assert all(c.bid == 10 and c.oi == 50 for c in snap.contracts)
    # one request; expiries SPXW.IN lists are filtered under its id
    (body,) = api.posts
    assert [(f["underlyingId"], f["expiryDate"][:10]) for f in body["filters"]] == [
        (SPX, "2026-12-18"), (SPXW, "2026-12-01"), (SPXW, "2026-12-02"), (SPXW, "2026-12-18")]
    src.expiries = 4      # the January monthly only SPX.IN lists: under SPX.IN's id, in the same request
    await src.fetch_chain("SPX")
    assert [(f["underlyingId"], f["expiryDate"][:10]) for f in api.posts[-1]["filters"]] == [
        (SPX, "2026-12-18"), (SPX, "2027-01-15"), (SPXW, "2026-12-01"), (SPXW, "2026-12-02"), (SPXW, "2026-12-18")]
    ids = await src.option_ids("SPX")
    assert ids["SPXW261218C06000000"][0] == 2_000_202      # the shared day has both contracts' ids
    assert ids["SPX261218C06000000"][0] == 1_000_002
    assert ids["SPX270115C06000000"] == ids["SPXW270115C06000000"]     # AM only: the PM code (IBKR's) finds it too


async def test_without_a_pm_listing_the_main_one_alone(src):
    src.api = StubApi(pm_listed=False)
    snap = await src.fetch_chain("SPX")
    assert snap.listed_expiries == (date(2026, 12, 18), date(2027, 1, 15))
    assert {c.expiry for c in snap.contracts} == {date(2026, 12, 18), date(2027, 1, 15)}


async def test_a_refused_listing_leaves_the_other_ones_contracts_of_a_shared_day(src):
    src.api = StubApi()
    src.uncovered.add((SPX, "2026-12-18T00:00:00.000000-05:00"), "SPX monthly")
    snap = await src.fetch_chain("SPX")
    assert {c.osi[:4] for c in snap.contracts if c.expiry == date(2026, 12, 18)} == {"SPXW"}
