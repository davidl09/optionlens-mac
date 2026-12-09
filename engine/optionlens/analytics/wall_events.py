"""Wall tests and their outcomes, judged against the walls as they were logged (not re-chosen later). Pure.

Input: the walls a session's snapshots logged (`Wall`: side, strike, when, strength, the spot then, the strike step) in
time order, and the session's bars after them (`Bar`: OHLC of [start, end)). A wall counts from the first snapshot that
logged it; each wall is judged once per session (its first test), with the thresholds of the live status machine
(analytics/walls.py: the testing band, HELD_AWAY_PCT, BROKEN_PCT):
- tested: a bar reaches the testing band (call wall: high ≥ wall − band; put wall: low ≤ wall + band; a gap through it
  counts) in a bar that starts at or after the wall was logged;
- then, from that bar on, the first bar to close ≥ BROKEN_PCT beyond the wall makes it broken, the first to close ≥
  HELD_AWAY_PCT back on the side it defends makes it held (one bar can test and settle it);
- unresolved: tested, neither by the session's last bar; untested: never reached.
The strength judged is the one logged last at or before the test (else the first).

Controls (the baseline "a random strike at a similar distance"): when a wall is first logged, the strikes CONTROL_STEPS
strike steps either side of it on the same side of the market (not beyond it at that spot, not a logged wall of that
side in the session) are judged the same way from the same time, with the wall's strength bucket.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

from .walls import BROKEN_PCT, HELD_AWAY_PCT, band, beyond, strength_bucket

CONTROL_STEPS = (-2, -1, 1, 2)
OUTCOMES = ("held", "broken", "unresolved", "untested")


@dataclass(frozen=True)
class Bar:
    start: datetime
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class Wall:
    side: str                 # "call" | "put"
    strike: float
    at: datetime              # the snapshot that logged it
    strength: float | None
    spot: float
    step: float


@dataclass(frozen=True)
class Event:
    side: str
    strike: float
    control: bool
    strength: float | None
    strength_bucket: str | None
    registered_at: datetime
    tested_at: datetime | None
    outcome: str


@dataclass
class _Track:
    side: str
    strike: float
    control: bool
    strength: float | None
    registered_at: datetime
    step: float
    tested_at: datetime | None = None
    outcome: str | None = None


def _touch(t: _Track, b: Bar) -> bool:
    w = band(t.strike, t.step)
    return b.high >= t.strike - w if t.side == "call" else b.low <= t.strike + w


def judge(walls: Sequence[Wall], bars: Sequence[Bar], controls: bool = True) -> list[Event]:
    """Every logged wall's (and its controls') first test in the session and its outcome (module docstring).
    ``walls`` and ``bars`` in time order."""
    logged = {(w.side, w.strike) for w in walls}
    tracks: dict[tuple[str, float], _Track] = {}
    i = 0

    def register(w: Wall) -> None:
        key = (w.side, w.strike)
        t = tracks.get(key)
        if t is None or t.control:          # a logged wall takes over a control at its strike
            tracks[key] = _Track(w.side, w.strike, False, w.strength, w.at, w.step)
        elif t.tested_at is None and w.strength is not None:
            t.strength = w.strength
        if not controls or w.step <= 0 or (t is not None and not t.control):
            return
        for j in CONTROL_STEPS:
            k = round(w.strike + j * w.step, 6)
            if (w.side, k) in logged or (w.side, k) in tracks or k <= 0 or beyond(w.side, k, w.spot) > 0:
                continue
            tracks[(w.side, k)] = _Track(w.side, k, True, w.strength, w.at, w.step)

    for b in bars:
        while i < len(walls) and walls[i].at <= b.start:
            register(walls[i])
            i += 1
        for t in tracks.values():
            if t.outcome is not None:
                continue
            if t.tested_at is None:
                if not _touch(t, b):
                    continue
                t.tested_at = b.start
            x = beyond(t.side, t.strike, b.close)
            if x >= BROKEN_PCT:
                t.outcome = "broken"
            elif x <= -HELD_AWAY_PCT:
                t.outcome = "held"
    while i < len(walls):
        register(walls[i])
        i += 1
    out = []
    for t in tracks.values():
        outcome = t.outcome or ("unresolved" if t.tested_at else "untested")
        out.append(Event(t.side, t.strike, t.control, t.strength, strength_bucket(t.strength), t.registered_at,
                         t.tested_at, outcome))
    return sorted(out, key=lambda e: (e.side, e.control, e.strike))

