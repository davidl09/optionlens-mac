"""Questrade code 1022 ("You can't view quote information for this security with your current market data package",
HTTP 401): a refusal of ONE security, never of the token (errors.py "entitlement"). The live failure (v0.1.48,
2026-12-03): one uncovered symbol in an extended-hours batch flagged the source "needs attention" and stopped every
call. Now batch calls isolate the refused securities by bisection, remember them for the New York day and quote the
rest; one-symbol calls fail for that symbol only; a stored flag set by a 1022 is dropped on load."""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime

import pytest

from optionlens.analytics.calendar import NY
from optionlens.jobs import chains, source_health
from optionlens.live import questrade as qlive
from optionlens.live.subscriptions import Wanted
from optionlens.services import refresh
from optionlens.sources.questrade import errors
from optionlens.sources.questrade import source as source_mod
from optionlens.sources.questrade.auth import TokenManager, TokenStore
from optionlens.sources.questrade.errors import QuestradeError
from optionlens.sources.questrade.source import QuestradeSource

from .questrade_fake import FakeQuestrade
from .test_live_stream import FakeStreamServer, driver, stop, until

MSG_1022 = ("You can't view quote information for this security with your current market data package. Update your "
            "data package in myQuestrade to get access.")
REASON_1022 = "401 code 1022 (not included in your market data package)"


@pytest.fixture
async def qt(tmp_path, monkeypatch):
    fake = FakeQuestrade()
    src = QuestradeSource(tmp_path, expiries=2, moneyness=0.25, http=fake.http)
    monkeypatch.setattr(source_mod, "now_ny", lambda: datetime(2026, 11, 19, 10, 0, tzinfo=NY))
    await src.tokens.connect("pasted-token")
    source_health.reset("questrade")
    return fake, src


def cache_ids(src: QuestradeSource, ids: dict[str, int]) -> None:
    for sym, sid in ids.items():
        src.ids.put(sym, sid, datetime.now(NY))


def connected(fake: FakeQuestrade, src: QuestradeSource) -> bool:
    return src.tokens.state == "connected" and src.unavailable() is None and fake.logins == ["pasted-token"]


# ----------------------------------------------------------------------------- classification
def test_1022_is_a_per_security_refusal_never_auth():
    assert errors.classify(401, 1022) == "entitlement" and errors.classify(403, 1022) == "entitlement"
    assert errors.classify(None, 1022) == "entitlement"
    assert errors.reason(401, 1022, MSG_1022) == REASON_1022
    e = QuestradeError("u", 401, 1022, MSG_1022)
    assert e.kind == "entitlement" and e.attention is None and e.meaning == "not included in your market data package"
    # the token codes are unchanged
    assert errors.classify(403, 1016) == "auth" and errors.classify(401, 1017) == "auth"
    assert errors.classify(401, 1014) == "auth" and errors.classify(401, None) == "auth"
    # an unknown code with 401 / 403 refuses that request, not the token
    assert errors.classify(401, 1099) == "other" and errors.classify(403, 1099) == "other"
    assert errors.classify(503, 1099) == "transient" and errors.classify(429, 1099) == "rate"


async def test_a_1022_neither_refreshes_nor_flags_the_token(qt):
    fake, src = qt
    fake.not_in_package = {1000}
    with pytest.raises(QuestradeError) as e:
        await src.api.get("markets/quotes", {"ids": "1000"})
    assert e.value.kind == "entitlement" and e.value.reason == REASON_1022
    assert connected(fake, src)                                     # no refresh, no needs_attention


# ----------------------------------------------------------------------------- batch quotes: bisection
async def test_a_batch_with_one_uncovered_symbol_bisects_quotes_the_rest_and_remembers_it(qt, caplog):
    fake, src = qt
    syms = {f"S{i}": 3000 + i for i in range(8)}
    fake.quotable = {sid: s for s, sid in syms.items()}
    cache_ids(src, syms)
    fake.not_in_package = {3005}
    caplog.set_level(logging.WARNING, logger="optionlens.sources.questrade.source")
    got = await src.fetch_extended(list(syms))
    assert sorted(q.symbol for q in got) == sorted(s for s in syms if s != "S5")
    assert [r.message for r in caplog.records if "market data package" in r.message] == [
        "questrade: not in your market data package: S5 (code 1022); quoted the other 7"]
    assert connected(fake, src) and src.status()["not_in_package"] == ["S5"]
    n = fake.path_count("/v1/markets/quotes")
    assert n <= 1 + 2 * 3                                           # one try, then halves down to the one id
    got = await src.fetch_extended(list(syms))                      # remembered: skipped, one call
    assert len(got) == 7 and fake.path_count("/v1/markets/quotes") == n + 1
    assert len([r for r in caplog.records if "market data package" in r.message]) == 1


async def test_the_uncovered_cache_lasts_one_new_york_day(qt, monkeypatch):
    fake, src = qt
    cache_ids(src, {"XYZ": 1000})
    fake.not_in_package = {1000}
    assert await src.fetch_extended(["XYZ"]) == [] and 1000 in src.uncovered
    fake.not_in_package = set()                                     # the user changed the package
    monkeypatch.setattr(source_mod, "now_ny", lambda: datetime(2026, 11, 20, 10, 0, tzinfo=NY))
    assert 1000 not in src.uncovered and [q.symbol for q in await src.fetch_extended(["XYZ"])] == ["XYZ"]


async def test_extended_job_quotes_the_others_and_the_source_stays_connected(qt, monkeypatch):
    from optionlens.jobs import extended
    fake, src = qt
    syms = {"AAA": 3001, "BBB": 3002, "CCC": 3003}
    fake.quotable = {sid: s for s, sid in syms.items()}
    cache_ids(src, syms)
    fake.not_in_package = {3002}
    monkeypatch.setattr(extended, "_sources", lambda: [src])
    monkeypatch.setattr(extended, "_symbols", lambda: list(syms))
    monkeypatch.setattr(extended, "store", lambda market, day, quotes, source: (len(quotes), []))
    msg = await extended.collect(datetime(2026, 12, 3, 8, 0, tzinfo=NY))
    assert msg == "questrade: 2 pre-market quotes of 3 symbols"
    assert connected(fake, src)


# ----------------------------------------------------------------------------- chains: option filters, underlying
async def test_option_filters_bisect_and_drop_the_refused_expiry(qt):
    fake, src = qt
    fake.not_in_package = {(1000, "2026-11-27")}
    snap = await src.fetch_chain("XYZ")
    assert {c.expiry for c in snap.contracts} == {date(2026, 11, 20)}
    assert date(2026, 11, 27) in snap.listed_expiries and connected(fake, src)
    assert src.status()["not_in_package"] == ["XYZ options 2026-11-27"]


async def test_a_chain_whose_options_are_all_refused_fails_alone_and_is_not_marked_no_options(qt, monkeypatch):
    fake, src = qt
    fake.not_in_package = {(1000, "2026-11-20"), (1000, "2026-11-27")}
    confirmed = []
    monkeypatch.setattr(chains.optionable, "confirm_none", lambda *a: confirmed.append(a))
    with pytest.raises(QuestradeError) as e:
        await chains.refresh_chain(src, "XYZ")
    assert e.value.kind == "entitlement" and confirmed == []
    assert source_health.last("questrade", "XYZ").result == "failed" and connected(fake, src)
    assert not chains.retryable(e.value)


async def test_an_uncovered_underlying_fails_that_symbol_only_and_refresh_says_why(qt, monkeypatch):
    fake, src = qt
    fake.not_in_package = {1000}
    monkeypatch.setattr(chains.optionable, "confirm_none", lambda *a: None)
    r = refresh.Round(datetime.now(NY))
    await refresh._fetch("XYZ", src, r, None)
    a = r.attempts["questrade"]
    assert (a.state, a.message, a.reason) == ("unavailable", "Questrade: not included in your market data package",
                                              REASON_1022)
    assert connected(fake, src)


# ----------------------------------------------------------------------------- candles
async def test_candles_of_an_uncovered_symbol_fail_alone(qt):
    fake, src = qt
    cache_ids(src, {"SPY": 1001})
    fake.not_in_package = {1000}
    start, end = datetime(2026, 11, 18, 10, 0, tzinfo=NY), datetime(2026, 11, 18, 11, 0, tzinfo=NY)
    with pytest.raises(QuestradeError) as e:
        await src.fetch_candles("XYZ", "1m", start, end)
    assert e.value.kind == "entitlement"
    assert len(await src.fetch_candles("SPY", "1m", start, end)) > 0
    n = len(fake.requests)
    with pytest.raises(QuestradeError):
        await src.fetch_daily("XYZ", date(2026, 11, 2), date(2026, 11, 18))   # remembered: no call
    assert len(fake.requests) == n and connected(fake, src)


# ----------------------------------------------------------------------------- recovery
def test_a_stored_needs_attention_set_by_a_1022_is_cleared_on_load(tmp_path):
    store = TokenStore(tmp_path / "secrets" / "questrade.json")
    store.save({"refresh_token": "r", "state": "needs_attention", "refreshed_at": None,
                "detail": f"Questrade refused access (HTTP 401 code 1022: {MSG_1022}). Check your personal app's "
                          "permissions in Questrade's API Centre, generate a new manual token, and paste it here.",
                "reason": f"401 code 1022 ({MSG_1022.rstrip('.')})"})
    tm = TokenManager(store, FakeQuestrade().http)
    assert tm.state == "connected" and tm.unusable() is None and tm.detail is None
    assert store.load()["state"] == "connected"                     # persisted
    store.save({"refresh_token": "r", "state": "needs_attention", "detail": "d",
                "reason": "403 code 1016 (missing market-data permission)"})
    assert TokenManager(store, FakeQuestrade().http).state == "needs_attention"      # 1016 still stops the source
    store.save({"refresh_token": "r", "state": "needs_attention", "detail": "d", "reason": None})
    assert TokenManager(store, FakeQuestrade().http).state == "needs_attention"      # unknown shape: kept


# ----------------------------------------------------------------------------- live
async def test_live_polling_leaves_out_the_uncovered_symbol(qt):
    fake, src = qt
    fake.quotable[1001] = "SPY"
    fake.not_in_package = {1001}
    published = []
    d = qlive.QuestradeLive(src, lambda s, q, o: published.append(dict(q)), mode="poll",
                            sleep=lambda s: asyncio.sleep(0))
    await d.poll_once(Wanted(frozenset({"XYZ", "SPY"})))
    assert set(published[0]) == {"XYZ"} and 1001 in src.uncovered and connected(fake, src)


async def test_a_stream_request_refused_for_one_symbol_reopens_without_it(qt):
    fake, src = qt
    fake.quotable[1001] = "SPY"
    fake.not_in_package = {1001}
    async with FakeStreamServer(fake) as srv:
        d = driver(src)
        d.set_wanted(Wanted(frozenset({"XYZ", "SPY"})))
        task = asyncio.create_task(d.run())
        try:
            await until(lambda: d.diagnostics()["streams"] and d.diagnostics()["streams"][0]["open"])
            assert d.diagnostics()["streams"][0]["ids"] == {"equity": 1} and d.fallback() is None
        finally:
            await stop(task)
    assert 1001 in src.uncovered and srv.tokens and connected(fake, src)
