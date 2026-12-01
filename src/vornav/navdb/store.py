"""SQLite station store with an R-tree spatial index."""

from __future__ import annotations

import math
import os
import sqlite3
from importlib import resources
from typing import Iterable, Optional

from ..common.geo import NM, inverse
from ..common.messages import StationRef

SCHEMA_VERSION = 2
_COLUMNS = "id, ident, name, type, freq_khz, lat, lon, elev_ft, var_deg, aligned_true_north, range_nm, country, var_source"


def _row_to_station(row) -> StationRef:
    return StationRef(
        id=row[0], ident=row[1], name=row[2], type=row[3], freq_khz=row[4], lat=row[5], lon=row[6],
        elev_ft=row[7], var_deg=row[8], aligned_true_north=bool(row[9]), range_nm=row[10], country=row[11],
        var_source=row[12] or "",
    )


def _bbox(lat: float, lon: float, radius_nm: float):
    dlat = radius_nm / 60.0
    coslat = max(math.cos(math.radians(lat)), 0.05)
    dlon = min(180.0, radius_nm / (60.0 * coslat))
    return lat - dlat, lat + dlat, lon - dlon, lon + dlon


class NavDb:
    """Read-only view (``NavDb(path)``) or builder (``NavDb.create(path)``)."""

    def __init__(self, path: str, readonly: bool = True):
        self.path = path
        if readonly:
            if not os.path.exists(path):
                raise FileNotFoundError(f"navigation database not found: {path}")
            self.con = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True, check_same_thread=False)
        else:
            self.con = sqlite3.connect(path)
        self.readonly = readonly
        if readonly:
            ver = self.con.execute("PRAGMA user_version").fetchone()[0]
            if ver != SCHEMA_VERSION:
                raise ValueError(f"navigation database schema {ver}, expected {SCHEMA_VERSION}")

    # ---- building ---------------------------------------------------------
    @classmethod
    def create(cls, path: str) -> "NavDb":
        if os.path.exists(path):
            os.unlink(path)
        db = cls(path, readonly=False)
        schema = resources.files("vornav.navdb").joinpath("schema.sql").read_text()
        db.con.executescript(schema)
        return db

    def insert_stations(self, stations: Iterable[dict]) -> int:
        n = 0
        for s in stations:
            cur = self.con.execute(
                "INSERT INTO stations (source, ext_id, ident, name, type, freq_khz, lat, lon, elev_ft, var_deg,"
                " aligned_true_north, range_nm, country, var_source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    s["source"], s.get("ext_id"), s["ident"], s.get("name", ""), s["type"], int(s["freq_khz"]),
                    float(s["lat"]), float(s["lon"]), float(s.get("elev_ft", 0.0)), s.get("var_deg"),
                    1 if s.get("aligned_true_north") else 0, float(s.get("range_nm", 0.0)), s.get("country", ""),
                    s.get("var_source") or (s.get("source", "") if s.get("var_deg") is not None else ""),
                ),
            )
            sid = cur.lastrowid
            self.con.execute(
                "INSERT INTO stations_rt (id, min_lat, max_lat, min_lon, max_lon) VALUES (?,?,?,?,?)",
                (sid, s["lat"], s["lat"], s["lon"], s["lon"]),
            )
            n += 1
        return n

    def set_meta(self, **items: str) -> None:
        for k, v in items.items():
            self.con.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (k, str(v)))

    def commit(self) -> None:
        self.con.commit()

    def close(self) -> None:
        self.con.close()

    # ---- queries ----------------------------------------------------------
    def count(self) -> int:
        return self.con.execute("SELECT COUNT(*) FROM stations").fetchone()[0]

    def meta(self) -> dict[str, str]:
        return dict(self.con.execute("SELECT key, value FROM meta"))

    def get(self, ids: Iterable[int]) -> list[StationRef]:
        ids = list(ids)
        if not ids:
            return []
        q = f"SELECT {_COLUMNS} FROM stations WHERE id IN ({','.join('?' * len(ids))})"
        return [_row_to_station(r) for r in self.con.execute(q, ids)]

    def by_freq(
        self,
        freq_khz: int,
        lat: Optional[float] = None,
        lon: Optional[float] = None,
        radius_nm: Optional[float] = None,
    ) -> list[StationRef]:
        """Stations on a frequency, optionally only those within ``radius_nm`` of a point
        (nearest first)."""
        rows = [_row_to_station(r) for r in self.con.execute(
            f"SELECT {_COLUMNS} FROM stations WHERE freq_khz = ?", (int(freq_khz),))]
        if lat is None or lon is None or radius_nm is None:
            return rows
        out = []
        for st in rows:
            _, d = inverse(lat, lon, st.lat, st.lon)
            if d <= radius_nm * NM:
                out.append((d, st))
        out.sort(key=lambda t: t[0])
        return [st for _, st in out]

    def near(self, lat: float, lon: float, radius_nm: float, limit: int = 500) -> list[StationRef]:
        """Stations within ``radius_nm`` of a point, nearest first."""
        a, b, c, d = _bbox(lat, lon, radius_nm)
        q = (
            f"SELECT {_COLUMNS} FROM stations WHERE id IN "
            "(SELECT id FROM stations_rt WHERE max_lat >= ? AND min_lat <= ? AND max_lon >= ? AND min_lon <= ?)"
        )
        found = []
        for r in self.con.execute(q, (a, b, c, d)):
            st = _row_to_station(r)
            _, dist = inverse(lat, lon, st.lat, st.lon)
            if dist <= radius_nm * NM:
                found.append((dist, st))
        found.sort(key=lambda t: t[0])
        return [st for _, st in found[:limit]]

    def all_stations(self) -> list[StationRef]:
        return [_row_to_station(r) for r in self.con.execute(f"SELECT {_COLUMNS} FROM stations ORDER BY id")]

    def all_frequencies(self) -> list[int]:
        return [r[0] for r in self.con.execute("SELECT DISTINCT freq_khz FROM stations ORDER BY freq_khz")]
