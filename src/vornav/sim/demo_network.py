"""A small *fictional* VOR network for demos and tests.  Idents and positions are invented."""

from __future__ import annotations

from ..navdb.store import NavDb

DEMO_STATIONS = [
    dict(ident="ALF", name="Alfa", freq_khz=112600, lat=45.80, lon=21.30, var_deg=5.2, type="DVOR-DME", elev_ft=300.0),
    dict(ident="BRV", name="Bravo", freq_khz=114300, lat=46.60, lon=22.50, var_deg=5.5, type="DVOR", elev_ft=900.0),
    dict(ident="CHR", name="Charlie", freq_khz=116100, lat=44.90, lon=22.80, var_deg=4.9, type="VOR-DME", elev_ft=200.0),
    dict(ident="DLT", name="Delta", freq_khz=113500, lat=47.20, lon=21.00, var_deg=5.8, type="VOR", elev_ft=400.0),
    dict(ident="ECH", name="Echo", freq_khz=115400, lat=45.40, lon=20.00, var_deg=4.6, type="VORTAC", elev_ft=250.0),
    # co-channel with ALF but far away (frequency reuse)
    dict(ident="FXT", name="Foxtrot", freq_khz=112600, lat=50.50, lon=19.50, var_deg=5.0, type="VOR", elev_ft=700.0),
]


def make_demo_db(path: str) -> str:
    db = NavDb.create(path)
    db.insert_stations([{"source": "demo", **s} for s in DEMO_STATIONS])
    db.set_meta(source="demo (fictional)", license="synthetic data, not for navigation")
    db.commit()
    db.close()
    return path
