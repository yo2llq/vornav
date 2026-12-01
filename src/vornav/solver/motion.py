"""Ground speed / track from the recent history of fixes.

A single VOR fix is good to a mile or two, but most of that is a slowly varying
systematic error; the *random* part is much smaller.  Regressing position over
a couple of minutes using only the random part gives a usable velocity, and the
result is reported only when it is statistically distinguishable from zero.
"""

from __future__ import annotations

import math
from collections import deque
from typing import Optional

from ..common.geo import NM, inverse

KT_PER_MPS = 3600.0 / NM


class MotionEstimator:
    def __init__(self, window_s: float = 120.0, min_span_s: float = 60.0, min_points: int = 4, jump_m: float = 20_000.0):
        self.window_s = window_s
        self.min_span_s = min_span_s
        self.min_points = min_points
        self.jump_m = jump_m
        self.pts: deque = deque()  # (t, lat, lon, sigma_m)
        self.origin: Optional[tuple[float, float]] = None

    def reset(self) -> None:
        self.pts.clear()
        self.origin = None

    def add(self, t: float, lat: float, lon: float, sigma_m: float) -> None:
        if self.pts:
            last = self.pts[-1]
            if t - last[0] > self.window_s or inverse(last[1], last[2], lat, lon)[1] > self.jump_m:
                self.reset()  # re-acquisition or a jump to another solution: start over
            elif t - last[0] < 0.5:
                return  # same measurements re-solved; not an independent point
        if self.origin is None:
            self.origin = (lat, lon)
        self.pts.append((t, lat, lon, max(sigma_m, 50.0)))
        while self.pts and t - self.pts[0][0] > self.window_s:
            self.pts.popleft()

    def _enu(self, lat, lon):
        az, d = inverse(self.origin[0], self.origin[1], lat, lon)
        return d * math.sin(math.radians(az)), d * math.cos(math.radians(az))

    def estimate(self) -> tuple[Optional[float], Optional[float]]:
        """Return (ground speed kt, track deg true) or (None, None)."""
        if len(self.pts) < self.min_points or self.origin is None:
            return None, None
        t0 = self.pts[0][0]
        if self.pts[-1][0] - t0 < self.min_span_s:
            return None, None
        ts = [p[0] - t0 for p in self.pts]
        ws = [1.0 / p[3] ** 2 for p in self.pts]
        sw = sum(ws)
        tbar = sum(w * t for w, t in zip(ws, ts)) / sw
        stt = sum(w * (t - tbar) ** 2 for w, t in zip(ws, ts))
        if stt <= 0:
            return None, None
        ve = vn = 0.0
        for k in (0, 1):
            vals = [self._enu(p[1], p[2])[k] for p in self.pts]
            vbar = sum(w * v for w, v in zip(ws, vals)) / sw
            slope = sum(w * (t - tbar) * (v - vbar) for w, t, v in zip(ws, ts, vals)) / stt
            if k == 0:
                ve = slope
            else:
                vn = slope
        sigma_v = 1.0 / math.sqrt(stt)  # m/s per unit weight; weights are 1/sigma^2 so this is the slope sigma
        speed = math.hypot(ve, vn)
        if speed < 4.0 * sigma_v or speed * KT_PER_MPS < 5.0:
            return None, None  # not distinguishable from standing still
        return speed * KT_PER_MPS, math.degrees(math.atan2(ve, vn)) % 360.0
