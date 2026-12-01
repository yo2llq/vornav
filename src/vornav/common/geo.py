"""Geodesy helpers on the WGS-84 ellipsoid (pyproj) plus VOR-specific maths."""

from __future__ import annotations

import math
from typing import Optional

import numpy as np
from pyproj import Geod

GEOD = Geod(ellps="WGS84")
NM = 1852.0  # metres per nautical mile
FT = 0.3048  # metres per foot


def wrap180(a):
    """Wrap an angle (degrees) into [-180, 180)."""
    return (np.asarray(a) + 180.0) % 360.0 - 180.0 if isinstance(a, np.ndarray) else (a + 180.0) % 360.0 - 180.0


def wrap360(a):
    return a % 360.0


def inverse(lat1: float, lon1: float, lat2: float, lon2: float) -> tuple[float, float]:
    """Return (azimuth from point 1 to point 2 in degrees [0,360), distance in metres)."""
    az, _, dist = GEOD.inv(lon1, lat1, lon2, lat2)
    return az % 360.0, dist


def forward(lat: float, lon: float, az_deg: float, dist_m: float) -> tuple[float, float]:
    lon2, lat2, _ = GEOD.fwd(lon, lat, az_deg, dist_m)
    return lat2, lon2


def distance_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    return inverse(lat1, lon1, lat2, lon2)[1] / NM


def radio_horizon_nm(h_aircraft_ft: float, h_station_ft: float) -> float:
    """Line-of-sight range: 1.23 * (sqrt(h1) + sqrt(h2)) nautical miles, heights in feet."""
    return 1.23 * (math.sqrt(max(h_aircraft_ft, 0.0)) + math.sqrt(max(h_station_ft, 0.0)))


def true_radial(mag_radial_deg: float, var_deg: Optional[float], aligned_true_north: bool = False) -> Optional[float]:
    """Convert a magnetic radial to a true bearing from the station.

    VOR radials are referenced to the station's own calibrated magnetic
    variation (east positive), not to today's World Magnetic Model value.
    Returns None when the variation is unknown and the station is not
    aligned to true north.
    """
    if aligned_true_north:
        return mag_radial_deg % 360.0
    if var_deg is None:
        return None
    return (mag_radial_deg + var_deg) % 360.0


def mag_radial_from_true(true_deg: float, var_deg: float, aligned_true_north: bool = False) -> float:
    return true_deg % 360.0 if aligned_true_north else (true_deg - var_deg) % 360.0


_R_EARTH = 6_371_000.0


def intersect_radials(
    lat1: float, lon1: float, brg1_deg: float, lat2: float, lon2: float, brg2_deg: float
) -> Optional[tuple[float, float]]:
    """Intersection of two *outbound* radials (flat-earth approximation).

    Good enough as a starting guess for the Gauss-Newton solver.  Returns None
    when the radials are nearly parallel or the crossing lies behind either
    station (the reciprocal side).
    """
    lat0 = math.radians((lat1 + lat2) / 2.0)
    lon0 = (lon1 + lon2) / 2.0
    clat = math.cos(lat0)

    def xy(lat, lon):
        return (
            math.radians(lon - lon0) * clat * _R_EARTH,
            math.radians(lat - (lat1 + lat2) / 2.0) * _R_EARTH,
        )

    p1 = xy(lat1, lon1)
    p2 = xy(lat2, lon2)
    a1, a2 = math.radians(brg1_deg), math.radians(brg2_deg)
    d1 = (math.sin(a1), math.cos(a1))
    d2 = (math.sin(a2), math.cos(a2))
    det = -d1[0] * d2[1] + d2[0] * d1[1]
    if abs(det) < math.sin(math.radians(5.0)):
        return None
    rx, ry = p2[0] - p1[0], p2[1] - p1[1]
    t1 = (-rx * d2[1] + d2[0] * ry) / det
    t2 = (d1[0] * ry - d1[1] * rx) / det
    if t1 <= 0.0 or t2 <= 0.0:
        return None
    x = p1[0] + t1 * d1[0]
    y = p1[1] + t1 * d1[1]
    lat = (lat1 + lat2) / 2.0 + math.degrees(y / _R_EARTH)
    lon = lon0 + math.degrees(x / (_R_EARTH * clat))
    return lat, lon
