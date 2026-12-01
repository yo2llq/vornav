"""Weighted least-squares position from VOR radials on the WGS-84 ellipsoid.

Model: the aircraft lies on the outbound radial of each station.  For station
i the measured true radial is rho_i and the azimuth from the station to the
current estimate is az_i; the cross-track residual in metres is

    y_i = wrap180(rho_i - az_i) * d_i

and moving the aircraft east/north by (dx, dy) changes it by
[cos az_i, -sin az_i] . (dx, dy).  Each radial's standard deviation is the
measurement scatter, the VOR system error, and a term for how far the
aircraft may have moved since the radial was taken, all converted to metres
at the distance of that station (so far-away stations count for less).
"""

from __future__ import annotations

import functools
import math
from dataclasses import dataclass, field
from typing import Optional, Sequence

import numpy as np
from scipy import stats

from ..common.geo import GEOD, forward

MIN_DIST_M = 5_000.0  # cone-of-confusion guard: never trust a radial from right on top of a station
MAX_DIST_M = 1_500_000.0


@dataclass
class Obs:
    sid: int
    ident: str
    freq_khz: int
    lat: float
    lon: float
    elev_ft: float
    radial_true_deg: float
    sigma_deg: float  # scatter + system error (without the motion term)
    sigma_rand_deg: float = 0.1  # measurement scatter only (random part)
    age_s: float = 0.0
    var_deg: Optional[float] = None  # station declination (east positive)


@dataclass
class Solution:
    lat: float
    lon: float
    sigma_major_m: float
    sigma_minor_m: float
    ellipse_az_deg: float
    sigma_rand_m: float  # random-only horizontal 1-sigma (used for velocity estimation)
    chi2: float
    dof: int
    resid_deg: list[float] = field(default_factory=list)
    dist_m: list[float] = field(default_factory=list)
    sigma_used_deg: list[float] = field(default_factory=list)
    iterations: int = 0


def wrap180(a):
    return (a + 180.0) % 360.0 - 180.0


@functools.lru_cache(maxsize=64)
def chi2_threshold(alpha: float, dof: int) -> float:
    return float(stats.chi2.isf(alpha, dof)) if dof > 0 else float("inf")


def _azdist(st_lat: np.ndarray, st_lon: np.ndarray, lat: float, lon: float):
    n = st_lat.size
    az, _, d = GEOD.inv(st_lon, st_lat, np.full(n, lon), np.full(n, lat))
    return np.asarray(az) % 360.0, np.asarray(d)


def solve(
    obs: Sequence[Obs],
    guess: tuple[float, float],
    motion_sigma_mps: float = 0.0,
    iters: int = 25,
) -> Optional[Solution]:
    """Gauss-Newton fix.  Returns None when the geometry is unusable or the
    iteration does not converge (two nearly parallel radials, a diverging guess, ...)."""
    n = len(obs)
    if n < 2:
        return None
    st_lat = np.array([o.lat for o in obs])
    st_lon = np.array([o.lon for o in obs])
    rho = np.array([o.radial_true_deg for o in obs])
    sig = np.array([o.sigma_deg for o in obs])
    sig_rand = np.array([o.sigma_rand_deg for o in obs])
    age = np.array([o.age_s for o in obs])
    lat, lon = guess

    def system(lat, lon):
        az, d = _azdist(st_lat, st_lon, lat, lon)
        d = np.maximum(d, MIN_DIST_M)
        s_rad = np.sqrt(np.radians(sig) ** 2 + (motion_sigma_mps * age / d) ** 2)
        w = 1.0 / (s_rad * d) ** 2
        a = np.radians(az)
        h = np.column_stack([np.cos(a), -np.sin(a)])
        y = np.radians(wrap180(rho - az)) * d
        return az, d, s_rad, w, h, y

    converged = False
    it = 0
    for it in range(1, iters + 1):
        az, d, s_rad, w, h, y = system(lat, lon)
        normal = h.T @ (w[:, None] * h)
        if not np.all(np.isfinite(normal)) or np.linalg.cond(normal) > 1e7:
            return None  # poor geometry (radials nearly parallel / collinear stations)
        dx = np.linalg.solve(normal, h.T @ (w * y))
        step = float(np.hypot(dx[0], dx[1]))
        if step > 300_000.0:  # runaway: the starting guess was nonsense
            return None
        if step > 0.0:
            lat, lon = forward(lat, lon, math.degrees(math.atan2(dx[0], dx[1])), step)
        if step < 1.0:
            converged = True
            break
    if not converged:
        return None

    az, d, s_rad, w, h, y = system(lat, lon)
    if np.any(d > MAX_DIST_M):
        return None
    normal = h.T @ (w[:, None] * h)
    cov = np.linalg.inv(normal)
    chi2 = float(np.sum(w * y**2))
    dof = n - 2
    if dof > 0:
        cov = cov * max(1.0, chi2 / dof)  # never claim better than the residuals support
    vals, vecs = np.linalg.eigh(cov)
    major = float(math.sqrt(max(vals[1], 0.0)))
    minor = float(math.sqrt(max(vals[0], 0.0)))
    az_major = math.degrees(math.atan2(vecs[0, 1], vecs[1, 1])) % 180.0

    # random-only covariance: same geometry, no system / motion terms
    w_rand = 1.0 / (np.radians(sig_rand) * d) ** 2
    cov_rand = np.linalg.inv(h.T @ (w_rand[:, None] * h))
    sigma_rand = float(math.sqrt(max(np.linalg.eigvalsh(cov_rand)[1], 0.0)))

    return Solution(
        lat=lat,
        lon=lon,
        sigma_major_m=major,
        sigma_minor_m=minor,
        ellipse_az_deg=az_major,
        sigma_rand_m=sigma_rand,
        chi2=chi2,
        dof=dof,
        resid_deg=[float(v) for v in wrap180(rho - az)],
        dist_m=[float(v) for v in d],
        sigma_used_deg=[float(math.degrees(v)) for v in s_rad],
        iterations=it,
    )
