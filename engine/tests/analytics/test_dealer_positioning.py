"""Wall status, OI age and band, cash-out scores, the macro event calendar and event mode, time to the close."""
from datetime import date, datetime, timedelta

import numpy as np
import pytest

from optionlens.analytics import cashout as co, event_vol, macro_events, oi_estimate, walls as wl
from optionlens.analytics.calendar import NY, NYSE
from optionlens.analytics.chain import ChainArrays
from optionlens.services.symbol_gex import at_spot, session_close

from .helpers import contract


# ----------------------------------------------------------------------------- wall status
W = 100.0      # a put wall (support) at 100, strikes $1 apart: testing band max(0.10, 0.25) = 0.25


def st(closes, spot, ago=None, side="put", wall=W):
    return wl.status(side, wall, closes, spot, 1.0, ago)


def test_wall_status_state_machine():
    assert st([], 103.0) == "away"
    assert st([102, 101.5], 101.0) == "away"                              # 1% away
    assert st([101.0, 100.6], 100.4, ago=101.0) == "approaching"          # within 0.5% and closer than 15 min ago
    assert st([100.4], 100.45, ago=100.3) == "away"                       # within 0.5% but moving away
    assert st([100.6, 100.2], 100.15) == "testing"                        # within the band
    # $0.20 strikes: band max(0.10, 0.05) = 0.10; a bounce under 0.25% keeps it testing
    assert wl.status("put", W, [100.6, 100.05, 100.2], 100.2, 0.2, None) == "testing"
    assert wl.status("put", W, [100.6, 100.05, 100.2], 100.3, 0.2, None) == "held"
    assert st([100.6, 100.2, 100.5], 100.6) == "held"                     # touched, then ≥ 0.25% away
    assert st([100.6, 100.1, 99.85], 99.9) == "broken"                    # a 1m close 0.15% beyond (spot near it)
    assert st([100.6, 100.1, 99.92], 100.2) == "testing"                  # 0.08% beyond: not a break
    assert st([100.6, 99.8, 99.5], 99.0) == "broken"
    assert st([100.6, 99.8, 100.2], 100.1) == "testing"                   # back at the wall: tested again
    # the call wall mirrors it (resistance, beyond = above)
    assert wl.status("call", 100.0, [99.5, 99.9, 100.15], 100.2, 1.0, None) == "broken"
    assert wl.status("call", 100.0, [99.5, 99.9], 99.5, 1.0, None) == "held"
    assert wl.status("call", 100.0, [99.0, 99.4], 99.6, 1.0, 99.2) == "approaching"


def test_strength_buckets_step_and_zone_text():
    assert [wl.strength_bucket(x) for x in (0.2, 0.15, 0.06, 0.01, None)] == ["strong", "strong", "moderate", "weak", None]
    assert wl.strike_step([90, 95, 100, 102.5, 105, 107.5, 110, 150], 100) == 2.5
    grid = np.linspace(90, 110, 81)
    prof = grid - 99.0                                    # short gamma below 99, long above
    assert wl.regime_beyond("put", 99.4, grid, prof) == "short_gamma"   # probe 0.5% below: 98.903
    assert wl.regime_beyond("put", 99.6, grid, prof) == "long_gamma"    # probe 99.102
    assert wl.regime_beyond("call", 105, grid, prof) == "long_gamma"
    assert wl.regime_beyond("call", 115, grid, prof) is None             # off the grid
    assert wl.zone_text("put", 715, "short_gamma") == \
        "715: support until broken; below it, dealers are short gamma — moves speed up"
    assert wl.zone_text("call", 120.5, "long_gamma") == \
        "120.5: resistance until broken; above it, dealers are long gamma — moves are damped"


# ----------------------------------------------------------------------------- OI age and band
def at(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=NY)


def test_oi_asof_is_the_previous_close():
    assert oi_estimate.oi_asof(at(2026, 12, 9, 11), NYSE) == at(2026, 12, 8, 16)      # Wed intraday: Tue close
    assert oi_estimate.oi_asof(at(2026, 12, 9, 17), NYSE) == at(2026, 12, 8, 16)      # after the close: still Tue's
    assert oi_estimate.oi_asof(at(2026, 12, 10, 3), NYSE) == at(2026, 12, 8, 16)      # before OCC's morning update
    assert oi_estimate.oi_asof(at(2026, 12, 10, 8), NYSE) == at(2026, 12, 9, 16)
    assert oi_estimate.oi_asof(at(2026, 12, 12, 12), NYSE) == at(2026, 12, 11, 16)    # Saturday: Friday's
    assert oi_estimate.oi_asof(at(2026, 11, 27, 12), NYSE) == at(2026, 11, 25, 16)    # day after Thanksgiving
    assert oi_estimate.oi_asof(at(2026, 11, 30, 12), NYSE) == at(2026, 11, 27, 13)    # early close


def test_oi_warning_says_when_levels_will_move():
    tue, wed = at(2026, 12, 8, 16), at(2026, 12, 9, 16)
    # a chain fetched before OCC's update, read after it: the newer OI is out
    w = oi_estimate.warning(tue, wed, {"flip": [7396, 7396]})
    assert w.startswith("Open interest is from the 2026-12-08 close, but the 2026-12-09 close's is already published")
    # current OI, today's volume moves the flip and one wall
    w = oi_estimate.warning(wed, wed, {"flip": [7396, 7449.5], "call wall": [7500, 7500], "put wall": [7300, 7350]})
    assert "flip 7,396.00–7,449.50, put wall 7,300.00–7,350.00" in w and "call wall" not in w
    assert oi_estimate.warning(wed, wed, {"flip": [7396, 7396], "call wall": None}) is None


def test_volume_counts_only_after_the_oi_date():
    f = at(2026, 12, 9, 11)
    assert oi_estimate.volume_is_new(f, oi_estimate.oi_asof(f, NYSE), NYSE)
    g = at(2026, 12, 10, 8)                       # pre-market: the volume is Wednesday's, already in the OI
    assert not oi_estimate.volume_is_new(g, oi_estimate.oi_asof(g, NYSE), NYSE)
    lo, hi = oi_estimate.band([1000, 50, 0], [300, 80, 20], True)
    assert lo.tolist() == [700, 0, 0] and hi.tolist() == [1300, 130, 20]
    lo, hi = oi_estimate.band([1000, 50], [300, 80], False)
    assert lo.tolist() == hi.tolist() == [1000, 50]


# ----------------------------------------------------------------------------- cash-out
def test_cashout_score_ordering_and_text():
    spot = 720.0
    vo = co.vol_oi([331_000, 1000, 1000, 50], [55_000, 1000, 1000, 0])
    assert vo[0] == pytest.approx(331 / 55) and np.isinf(vo[3])
    profit = co.customer_profit([-1, -1, -1, 1], [12.0, 2.0, 2.0, 3.0], [6.0, 2.0, 4.0, 2.0])
    assert profit.tolist() == pytest.approx([1.0, 0.0, -0.5, -0.5])      # customers long (dealer short) / short
    s = co.score(vo, [715, 715, 715, 790], spot, profit)
    assert s[0] > s[1] == s[2] and 0 <= s.min() and s.max() <= 100      # a loss counts as no profit
    assert co.score([5], [spot], spot, [1.0])[0] == pytest.approx(100)
    # closer to spot ranks higher, all else equal
    a, b = co.score([1, 1], [720, 760], spot, [0.2, 0.2])
    assert a > b
    flow = co.unwind_flow([-1], [331_000], [55_000], [-0.6], spot)[0]
    assert flow > 0                                                       # dealers unwind short puts: buy
    text = co.sentence(715, False, 331_000, 331 / 55, True, 1.0, -1, flow)
    assert text == ("715P: 331k traded, ~6× OI, now in the money, +100% today — customers likely to take profits; "
                    "dealers then buy (they unwind short puts)")
    assert "if customers close, dealers then sell (they unwind short calls)" in \
        co.sentence(730, True, 900, 0.5, False, -0.1, -1, -5.0)


# ----------------------------------------------------------------------------- macro events and event mode
def test_macro_calendar_covers_2026_and_2027():
    fomc = [e for e in macro_events.EVENTS if e.kind == "fomc"]
    assert {e.day.year for e in fomc} == {2026, 2027} and len(fomc) == 16
    assert all(e.at.hour == 14 and e.at.minute == 0 and e.confirmed for e in fomc)
    assert date(2026, 12, 9) in {e.day for e in fomc} and date(2027, 1, 27) in {e.day for e in fomc}
    cpi = [e for e in macro_events.EVENTS if e.kind == "cpi"]
    assert len(cpi) == 24 and all((e.at.hour, e.at.minute) == (8, 30) for e in cpi)
    assert macro_events.coverage() == {"fomc": date(2027, 12, 31), "cpi": date(2027, 12, 31)}
    by_day = {e.day: e for e in cpi}
    assert by_day[date(2027, 1, 13)].confirmed and by_day[date(2027, 12, 10)].confirmed      # the BLS 2027 schedule
    assert not by_day[date(2026, 12, 10)].confirmed
    assert [e.day for e in macro_events.between(date(2027, 2, 1), date(2027, 2, 28)) if e.kind == "cpi"] == [date(2027, 2, 11)]
    nxt = macro_events.next_after(at(2026, 12, 9, 14, 0))                 # strictly after: not the 14:00 one
    assert nxt.kind == "cpi" and nxt.day == date(2026, 12, 10)
    assert macro_events.next_after(at(2026, 12, 9, 13), at(2026, 12, 9, 13, 30)) is None
    assert [e.kind for e in macro_events.between(date(2026, 12, 1), date(2026, 12, 31))] == ["fomc", "cpi"]


def test_event_mode_iv_drop_on_a_synthetic_term_structure():
    """A 14:00 ET event on Wed 2026-12-16: the 12/11 expiry (pre-event, 9+ days) prices 15%, the 12/18 one 20%."""
    now = at(2026, 12, 2, 10)
    ev_at = at(2026, 12, 16, 14)
    t1 = (datetime(2026, 12, 18, 16, tzinfo=NY) - now).total_seconds() / (365 * 86400)
    term = [{"expiry": date(2026, 12, 11), "dte": 9, "t": 9.25 / 365, "atm_iv": 0.15},
            {"expiry": date(2026, 12, 18), "dte": 16, "t": t1, "atm_iv": 0.20}]
    est, why = event_vol.estimate(term, ev_at.date(), ev_at, label="FOMC")
    assert why is None and est.at == ev_at and est.method == "pre_event"
    assert est.variance == pytest.approx((0.20 ** 2 - 0.15 ** 2) * t1)
    assert est.move == pytest.approx(np.sqrt(est.variance))               # implied move ± fraction
    from optionlens.analytics.dealer_flows import iv_after_event
    assert iv_after_event(0.20, t1, est) == pytest.approx(0.15)          # the post-event expiry falls to the base
    flat = [{**term[0], "atm_iv": 0.2}, term[1]]
    assert "no FOMC premium" in event_vol.estimate(flat, ev_at.date(), ev_at, label="FOMC")[1]


# ----------------------------------------------------------------------------- one clock: time to the close
def test_time_to_expiry_is_the_time_left_to_the_close():
    exp0, exp1 = date(2026, 12, 9), date(2026, 12, 11)
    rows = [contract(exp0, 100, "C", 1, 1.1, iv=0.2, oi=10), contract(exp1, 100, "C", 2, 2.1, iv=0.2, oi=10)]
    ca = ChainArrays.from_contracts(rows, 100.0, at(2026, 12, 8, 16), symbol="TEST")
    live = at_spot(ca, 101.0, at(2026, 12, 9, 15, 0))
    assert live.t[0] == pytest.approx(60 / 525600)                           # 0DTE: 60 minutes to 16:00
    assert live.t[1] == pytest.approx((2 * 24 * 60 + 60) / 525600)
    assert live.spot == 101.0 and np.isnan(live.gamma).all()                 # gammas re-read from the IVs
    done = at_spot(ca, 101.0, at(2026, 12, 9, 16, 1))
    assert done.t[0] == 0 and done.t[1] > 0
    assert session_close(at(2026, 12, 9, 15), NYSE) == at(2026, 12, 9, 16)
    assert session_close(at(2026, 12, 9, 17), NYSE) == at(2026, 12, 10, 16)
    assert session_close(at(2026, 12, 12, 10), NYSE) == at(2026, 12, 14, 16)  # Saturday: Monday's
    assert session_close(at(2026, 11, 27, 10), NYSE) == at(2026, 11, 27, 13)  # early close
