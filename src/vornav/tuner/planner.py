"""Pure planning logic for the tuner: which stations to listen to, and in which tuning windows.

* ``select_stations``: greedy D-optimal choice (maximises the determinant of the information
  matrix of the position fix) among the stations in radio range.
* ``cover_windows``: the fewest tuning windows that put every wanted channel inside the usable
  band of the SDR, away from the DC spur at the centre.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from ..common import geo
from ..common.messages import StationRef

SIGMA_RAD = math.radians(1.5)  # nominal VOR system error: only the *shape* of the weights matters
EDGE_MARGIN_HZ = 3_000.0


@dataclass
class Window:
    center_hz: float
    freqs_khz: list[int] = field(default_factory=list)


def cover_windows(freqs_khz: list[int], fs: float, usable_fraction: float, dc_guard_hz: float) -> list[Window]:
    """Greedy left-to-right interval cover.  Every frequency ends up at least ``dc_guard_hz`` away
    from its window centre and inside ``fs * usable_fraction / 2`` (minus a small margin)."""
    half = fs * usable_fraction / 2.0 - EDGE_MARGIN_HZ
    guard = dc_guard_hz
    f = sorted({int(x) * 1000.0 for x in freqs_khz})
    out: list[Window] = []
    i = 0
    while i < len(f):
        f0 = f[i]
        best = None
        # candidate centres: f0 + half (covers furthest to the right) and shifts that dodge the DC spur
        cands = [f0 + half - 1e3]
        for g in f[i:]:
            if g - f0 > 2 * half:
                break
            cands += [g - guard - 1e3, g + guard + 1e3]
        for c in cands:
            if abs(f0 - c) > half or abs(f0 - c) < guard:
                continue
            members = [g for g in f[i:] if abs(g - c) <= half]
            if any(abs(g - c) < guard for g in members):
                members = [g for g in members if abs(g - c) >= guard]
            if f0 not in members:
                continue
            # prefer more members, then a centred window (more tolerant of clock/ppm error)
            span_mid = (members[0] + members[-1]) / 2.0
            key = (len(members), -abs(c - span_mid))
            if best is None or key > best[0]:
                best = (key, c, members)
        if best is None:  # cannot happen for guard < half, but never loop forever
            best = (None, f0 + guard + 1e3, [f0])
        _, c, members = best
        out.append(Window(round(c / 1e3) * 1e3, [int(round(g / 1e3)) for g in members]))
        taken = set(members)
        i = next((k for k in range(i, len(f)) if f[k] not in taken), len(f))
        # members could be non-contiguous when some were skipped by the guard: handled by the scan above
        rest = [g for g in f[i:] if g not in taken]
        f = f[:i] + rest
    return out


@dataclass
class Cand:
    freq_khz: int
    station: StationRef
    az: float
    dist_nm: float


def candidates(stations: list[StationRef], pos: tuple[float, float], alt_ft: float, max_range_nm: float,
               min_dist_nm: float, margin_nm: float = 10.0, exclude: Optional[set[int]] = None) -> list[Cand]:
    """One candidate per frequency: the nearest usable station in radio range."""
    exclude = exclude or set()
    best: dict[int, Cand] = {}
    for st in stations:
        if st.freq_khz in exclude:
            continue
        az, d = geo.inverse(pos[0], pos[1], st.lat, st.lon)
        dnm = d / geo.NM
        reach = min(max_range_nm, geo.radio_horizon_nm(alt_ft, st.elev_ft) * 1.1 + margin_nm)
        if dnm < min_dist_nm or dnm > reach:
            continue
        c = best.get(st.freq_khz)
        if c is None or dnm < c.dist_nm:
            best[st.freq_khz] = Cand(st.freq_khz, st, az, dnm)
    return list(best.values())


def select_stations(cands: list[Cand], k: int) -> list[Cand]:
    """Greedy D-optimal order (most valuable first), at most ``k`` stations."""
    chosen: list[Cand] = []
    m = np.eye(2) * 1e-12
    rest = list(cands)
    while rest and len(chosen) < k:
        best, best_gain = None, -1.0
        for c in rest:
            a = math.radians(c.az)
            h = np.array([math.cos(a), -math.sin(a)])
            w = 1.0 / (SIGMA_RAD * max(c.dist_nm * geo.NM, 1000.0)) ** 2
            mm = m + w * np.outer(h, h)
            gain = float(np.linalg.det(mm))
            # a nearer station is also preferred for signal strength: tie-break by distance
            gain *= 1.0 / (1.0 + 0.002 * c.dist_nm)
            if gain > best_gain:
                best, best_gain = c, gain
        a = math.radians(best.az)
        h = np.array([math.cos(a), -math.sin(a)])
        m = m + (1.0 / (SIGMA_RAD * max(best.dist_nm * geo.NM, 1000.0)) ** 2) * np.outer(h, h)
        chosen.append(best)
        rest.remove(best)
    return chosen


def plan_track(cands: list[Cand], fs: float, usable_fraction: float, dc_guard_hz: float, max_stations: int,
               max_windows: int) -> tuple[list[Window], list[Cand]]:
    """Choose stations and windows; drop the least valuable stations until the windows fit the budget."""
    order = select_stations(cands, max_stations)
    while True:
        wins = cover_windows([c.freq_khz for c in order], fs, usable_fraction, dc_guard_hz)
        if len(wins) <= max_windows or len(order) <= 2:
            return wins, order
        order = order[:-1]
