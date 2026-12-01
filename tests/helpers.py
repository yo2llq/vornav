"""Shared helpers for the tests: a small *fictional* VOR network.

The idents and positions are invented for testing; they are not real navaids.
"""

from __future__ import annotations

import math
import random

from vornav.common import geo
from vornav.navdb.store import NavDb

# fictional network around (45.5 N, 21.5 E)
TEST_STATIONS = [
    dict(ident="ALF", name="Alfa", freq_khz=112600, lat=45.80, lon=21.30, var_deg=5.2, type="DVOR-DME", elev_ft=300.0),
    dict(ident="BRV", name="Bravo", freq_khz=114300, lat=46.60, lon=22.50, var_deg=5.5, type="DVOR", elev_ft=900.0),
    dict(ident="CHR", name="Charlie", freq_khz=116100, lat=44.90, lon=22.80, var_deg=4.9, type="VOR-DME", elev_ft=200.0),
    dict(ident="DLT", name="Delta", freq_khz=113500, lat=47.20, lon=21.00, var_deg=5.8, type="VOR", elev_ft=400.0),
    dict(ident="ECH", name="Echo", freq_khz=115400, lat=45.40, lon=20.00, var_deg=4.6, type="VORTAC", elev_ft=250.0),
    # co-channel with ALF but hundreds of km away (frequency reuse)
    dict(ident="FXT", name="Foxtrot", freq_khz=112600, lat=50.50, lon=19.50, var_deg=5.0, type="VOR", elev_ft=700.0),
]


def make_db(path: str, stations=None) -> str:
    db = NavDb.create(path)
    db.insert_stations([{"source": "test", **s} for s in (stations or TEST_STATIONS)])
    db.set_meta(source="test", license="synthetic")
    db.commit()
    db.close()
    return path


def true_radial_to(st: dict, lat: float, lon: float) -> float:
    az, _ = geo.inverse(st["lat"], st["lon"], lat, lon)
    return az


def mag_radial_to(st: dict, lat: float, lon: float, noise_deg: float = 0.0, rng=None) -> float:
    """The radial a perfect receiver at (lat, lon) would measure from ``st``."""
    r = geo.mag_radial_from_true(true_radial_to(st, lat, lon), st["var_deg"], st.get("aligned_true_north", False))
    if noise_deg and rng is not None:
        r += rng.gauss(0.0, noise_deg)
    return r % 360.0


def angdiff(a: float, b: float) -> float:
    return (a - b + 180.0) % 360.0 - 180.0


def dist_m(lat1, lon1, lat2, lon2) -> float:
    return geo.inverse(lat1, lon1, lat2, lon2)[1]


def seeded(seed: int = 1) -> random.Random:
    return random.Random(seed)
