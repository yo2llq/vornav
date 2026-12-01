"""Parse the NMEA sentences the G3X (or any GPS) sends us."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from typing import Optional

from ..common.nmea import parse_coord, split


@dataclass
class Gps:
    kind: str  # RMC | GGA | ZDA
    valid: bool
    utc: Optional[float] = None  # epoch seconds (RMC/ZDA)
    lat: Optional[float] = None
    lon: Optional[float] = None
    alt_m: Optional[float] = None
    gs_kt: Optional[float] = None
    trk_deg: Optional[float] = None
    mode: str = ""
    quality: int = 0


def _f(x: str) -> Optional[float]:
    try:
        return float(x) if x != "" else None
    except ValueError:
        return None


def _utc(hms: str, day: int, month: int, year: int) -> Optional[float]:
    try:
        h, m, s = int(hms[0:2]), int(hms[2:4]), float(hms[4:])
        if not (0 <= h < 24 and 0 <= m < 60 and 0 <= s < 61):
            return None
        return calendar.timegm((year, month, day, h, m, 0)) + s
    except (ValueError, IndexError):
        return None


def parse(line: str, own_quality: int = 6, own_mode: str = "E") -> Optional[Gps]:
    """Return a parsed sentence, or None if it is damaged or of no interest.

    Our own signature (GGA quality ``own_quality`` / RMC mode ``own_mode``) is rejected so a
    loop-back cable can never feed our own output back to us as "G3X data".
    """
    f = split(line)
    if not f or len(f[0]) < 5:
        return None
    kind = f[0][-3:]
    try:
        if kind == "RMC" and len(f) >= 10:
            mode = f[12] if len(f) > 12 else ""
            if mode == own_mode:
                return None
            valid = f[2] == "A" and mode not in ("N", "V")
            utc = None
            d = f[9]
            if len(d) == 6 and f[1]:
                yy = int(d[4:6])
                utc = _utc(f[1], int(d[0:2]), int(d[2:4]), 2000 + yy)
            return Gps("RMC", valid and utc is not None, utc, parse_coord(f[3], f[4]) if valid else None,
                       parse_coord(f[5], f[6]) if valid else None, None, _f(f[7]), _f(f[8]), mode)
        if kind == "GGA" and len(f) >= 10:
            q = int(f[6] or 0)
            if q == own_quality:
                return None
            ok = q >= 1
            return Gps("GGA", ok, None, parse_coord(f[2], f[3]) if ok else None, parse_coord(f[4], f[5]) if ok else None,
                       _f(f[9]) if ok else None, quality=q)
        if kind == "ZDA" and len(f) >= 5 and f[1] and f[2] and f[3] and f[4]:
            utc = _utc(f[1], int(f[2]), int(f[3]), int(f[4]))
            return Gps("ZDA", utc is not None, utc)
    except (ValueError, IndexError):
        return None
    return None
