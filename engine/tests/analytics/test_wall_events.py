"""Wall tests judged on synthetic bars against the walls as logged (analytics/wall_events.py)."""
from datetime import datetime, timedelta, timezone

from optionlens.analytics import walls as wl
from optionlens.analytics.wall_events import CONTROL_STEPS, Bar, Wall, judge

T0 = datetime(2026, 11, 19, 15, 0, tzinfo=timezone.utc)


def bars(*ohlc):
    """5-minute bars from T0 (each (o, h, l, c), or one price for all four)."""
    out = []
    for i, x in enumerate(ohlc):
        o, h, lo, c = x if isinstance(x, tuple) else (x,) * 4
        out.append(Bar(T0 + timedelta(minutes=5 * i), o, h, lo, c))
    return out


def wall(side, k, strength=0.2, at=T0, spot=99.0, step=1.0):
    return Wall(side, k, at, strength, spot, step)


def by_strike(events, control=False):
    return {e.strike: e for e in events if e.control == control}


def test_a_call_wall_tested_then_pushed_back_holds():
    ev = by_strike(judge([wall("call", 100)], bars(99.0, (99.5, 99.95, 99.4, 99.6), 99.5, 99.7), controls=False))
    e = ev[100]
    assert e.outcome == "held" and e.tested_at == T0 + timedelta(minutes=5)     # high within the 0.10% band
    assert e.strength_bucket == "strong" and not e.control


def test_a_close_beyond_by_the_broken_threshold_breaks_it():
    ev = by_strike(judge([wall("put", 100, spot=101)], bars(101, (100.2, 100.3, 99.9, 100.05), 99.85), controls=False))
    assert ev[100].outcome == "broken"                         # 99.85 = 0.15% below the put wall
    ev = by_strike(judge([wall("put", 100, spot=101)], bars(101, (100.2, 100.3, 99.9, 99.95)), controls=False))
    assert ev[100].outcome == "unresolved"                     # 0.05% beyond: not broken, not back away
    assert wl.BROKEN_PCT == 0.001 and wl.HELD_AWAY_PCT == 0.0025


def test_untested_gap_through_and_one_bar_test_and_settle():
    assert by_strike(judge([wall("call", 100)], bars(99.0, 98.5), controls=False))[100].outcome == "untested"
    gap = by_strike(judge([wall("call", 100)], bars(99.0, (100.6, 101, 100.5, 100.8)), controls=False))[100]
    assert gap.outcome == "broken" and gap.tested_at == T0 + timedelta(minutes=5)
    one = by_strike(judge([wall("call", 100)], bars((99.0, 99.95, 99.0, 99.5)), controls=False))[100]
    assert one.outcome == "held"                                # touched and closed 0.5% back in one (daily) bar


def test_judged_against_the_wall_as_logged_not_a_later_choice():
    later = T0 + timedelta(minutes=10)
    logged = [wall("call", 100, 0.06), wall("call", 102, 0.30, at=later)]   # the wall moves up later
    ev = by_strike(judge(logged, bars(99.0, 99.0, 99.0, (99.5, 100.3, 99.5, 100.25)), controls=False))
    assert ev[100].outcome == "broken" and ev[100].strength_bucket == "moderate"
    assert ev[102].outcome == "untested"
    # a bar before the wall was logged does not test it
    ev = by_strike(judge([wall("call", 100, at=later)], bars((99, 100, 99, 99.9), 99.0, 99.0), controls=False))
    assert ev[100].outcome == "untested"


def test_strength_is_the_last_logged_before_the_test():
    logged = [wall("call", 100, 0.03), wall("call", 100, 0.20, at=T0 + timedelta(minutes=5)),
              wall("call", 100, 0.01, at=T0 + timedelta(minutes=20))]
    e = by_strike(judge(logged, bars(99, 99, (99.5, 100, 99.5, 99.6), 99.5, 99.0), controls=False))[100]
    assert e.strength == 0.20 and e.strength_bucket == "strong" and e.outcome == "held"


def test_controls_are_nearby_strikes_on_the_defended_side_with_the_walls_bucket():
    ev = judge([wall("call", 100, spot=98.5), wall("put", 97, spot=98.5)], bars(98.5, 98.4))
    ctl = by_strike(ev, control=True)
    assert len(CONTROL_STEPS) == 4
    # ±1, ±2 steps, leaving out strikes already beyond at the spot then (call 98 < 98.5; put 99 > 98.5)
    assert sorted(k for k, e in ctl.items() if e.side == "call") == [99, 101, 102]
    assert sorted(k for k, e in ctl.items() if e.side == "put") == [95, 96, 98]
    assert all(e.strength_bucket == "strong" for e in ctl.values())
    # a strike that is a logged wall of the side in the session is never its control
    ev = judge([wall("call", 100), wall("call", 101, at=T0 + timedelta(minutes=5))], bars(99, 99, 99))
    assert {e.strike for e in ev if e.control and e.side == "call"} == {99, 102, 103}   # 98 < spot 99: beyond
    assert judge([wall("call", 100, step=0.0)], bars(99)) == judge([wall("call", 100, step=0.0)], bars(99), False)
