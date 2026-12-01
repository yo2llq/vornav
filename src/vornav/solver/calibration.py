"""In-flight station declination calibration against the G3X GPS.

While the G3X has a valid GPS position, every measured radial can be compared with the bearing from
the station to the GPS position.  For station *i*

    measured magnetic radial  m = az(station -> aircraft) - D_i + b

where ``D_i`` is the station declination the VOR is aligned to and ``b`` a receiver bias common to all
stations.  Hence ``D_i + (-b) = az - m``: the estimate below is the declination that makes the radials fit
the GPS position (including any receiver bias, which shows up as the same offset on every station).

Estimates are only collected where they are well conditioned: the station is 15 NM or more away
(a GPS error of 50 m is then < 0.1 deg), the radial is fresh and steady, the GPS position is valid and
interpolated to the radial's time.
"""

from __future__ import annotations

import statistics
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

from ..common.geo import NM, inverse, wrap180
from ..common.messages import DeclCal, DeclEstimate, SetItem, StationRef

MIN_DIST_NM = 15.0
MAX_AGE_S = 6.0
MAX_SIGMA_DEG = 1.5
KEEP = 600


@dataclass
class _Acc:
    st: StationRef
    values: deque = field(default_factory=lambda: deque(maxlen=KEEP))
    dists: deque = field(default_factory=lambda: deque(maxlen=KEEP))
    last_t: float = 0.0


class DeclinationCalibrator:
    def __init__(self, max_range_nm: float = 200.0):
        self.max_range_nm = max_range_nm
        self.track: deque = deque(maxlen=120)  # (local time, lat, lon) of valid G3X GPS positions
        self.acc: dict[int, _Acc] = {}
        self.samples = 0

    def add_gps(self, t: float, lat: float, lon: float) -> None:
        if self.track and t - self.track[-1][0] > 10.0:
            self.track.clear()  # gap: never interpolate across it
        self.track.append((t, lat, lon))

    def gps_at(self, t: float) -> Optional[tuple[float, float]]:
        tr = self.track
        if len(tr) < 2 or not (tr[0][0] <= t <= tr[-1][0] + 1.5):
            return None
        if t >= tr[-1][0]:
            return tr[-1][1], tr[-1][2]
        for (t0, la0, lo0), (t1, la1, lo1) in zip(tr, list(tr)[1:]):
            if t0 <= t <= t1:
                if t1 - t0 > 3.0:
                    return None
                k = (t - t0) / (t1 - t0) if t1 > t0 else 0.0
                return la0 + k * (la1 - la0), lo0 + k * (lo1 - lo0)
        return None

    def _station(self, it: SetItem, pos: tuple[float, float]) -> Optional[StationRef]:
        """The one candidate within range of the GPS position, or None when it is ambiguous."""
        inr = [c for c in it.candidates if inverse(pos[0], pos[1], c.lat, c.lon)[1] / NM <= self.max_range_nm]
        if it.ident_ok is True and len(inr) > 1:
            inr = [c for c in inr if it.ident and c.ident.upper() == it.ident.upper()] or inr
        return inr[0] if len(inr) == 1 else None

    def add_set(self, items: list[SetItem]) -> int:
        used = 0
        for it in items:
            if it.age_s > MAX_AGE_S or it.sigma_deg > MAX_SIGMA_DEG or it.ident_ok is False:
                continue
            pos = self.gps_at(it.t_utc)
            if pos is None:
                continue
            st = self._station(it, pos)
            if st is None or st.aligned_true_north:
                continue
            az, d = inverse(st.lat, st.lon, pos[0], pos[1])
            if d / NM < MIN_DIST_NM:
                continue
            a = self.acc.setdefault(st.id, _Acc(st))
            if it.t_utc <= a.last_t:
                continue  # the same radial re-published in a later set
            a.last_t = it.t_utc
            est = wrap180(az - it.bearing_mag_deg)
            a.values.append(est)
            a.dists.append(d / NM)
            self.samples += 1
            used += 1
        return used

    def result(self, now: float, min_n: int = 1) -> DeclCal:
        items = []
        for a in self.acc.values():
            if len(a.values) < min_n:
                continue
            vals = list(a.values)
            med = statistics.median(vals)
            mad = statistics.median(abs(v - med) for v in vals) * 1.4826 if len(vals) > 2 else float("nan")
            items.append(DeclEstimate(a.st.id, a.st.ident, a.st.freq_khz, a.st.var_deg, a.st.var_source, round(med, 2),
                                      round(mad, 2), len(vals), round(statistics.fmean(a.dists), 1)))
        items.sort(key=lambda e: (-e.n, e.ident))
        return DeclCal(t_utc=now, items=items, samples=self.samples,
                       note="" if self.track else "waiting for a valid G3X GPS position")


def overrides_csv(cal: DeclCal, min_n: int = 30, max_spread: float = 1.0) -> str:
    """The calibration as a ``--declination-overrides`` file.  Only well-determined stations get a value."""
    lines = ["# In-flight station declination calibration against the G3X GPS (VOR-Fix).",
             f"# Rows need >= {min_n} samples and a scatter <= {max_spread} deg to carry a value; others are left empty.",
             "# A receiver bias appears as the same offset on every station: compare with the AIP before using.",
             "ident,freq_mhz,declination,n,spread_deg,mean_dist_nm,database_declination,database_source"]
    for e in cal.items:
        good = e.n >= min_n and e.spread_deg == e.spread_deg and e.spread_deg <= max_spread
        db = "" if e.db_var_deg is None else f"{e.db_var_deg:.2f}"
        lines.append(f"{e.ident},{e.freq_khz / 1000:.2f},{f'{e.est_var_deg:.1f}' if good else ''},{e.n},"
                     f"{e.spread_deg},{e.mean_dist_nm},{db},{e.db_var_source}")
    return "\n".join(lines) + "\n"
