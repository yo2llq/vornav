"""NMEA 0183 sentence builders (GPS emulation for the avionics)."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Optional

from ..common.nmea import fmt_lat, fmt_lon, frame


@dataclass
class Snapshot:
    """What is sent in one epoch."""

    utc: Optional[float]  # epoch seconds of this epoch; None when the clock must not be sent
    valid: bool
    lat: Optional[float] = None
    lon: Optional[float] = None
    alt_m: Optional[float] = None
    hdop: Optional[float] = None
    n_sats: int = 0  # number of VOR stations used (shown as "satellites in use")
    gs_kt: Optional[float] = None
    trk_deg: Optional[float] = None
    sigma_major_m: Optional[float] = None
    mag_var_deg: Optional[float] = None


@dataclass
class Style:
    talker: str = "GP"
    fix_quality: int = 6
    mode: str = "E"
    unknown_motion: str = "empty"  # empty | zero
    decimals: int = 2  # decimals of the time-of-day field


def _hms(utc: Optional[float], decimals: int) -> str:
    if utc is None:
        return ""
    t = time.gmtime(utc)
    frac = utc - math.floor(utc)
    sec = t.tm_sec + frac
    sec_s = f"{sec:0{3 + decimals}.{decimals}f}"
    if sec_s.startswith("60"):  # rounding up across the minute: recompute from the rounded instant
        return _hms(round(utc), decimals)
    return f"{t.tm_hour:02d}{t.tm_min:02d}{sec_s}"


def _dmy(utc: Optional[float]) -> str:
    if utc is None:
        return ""
    t = time.gmtime(utc)
    return f"{t.tm_mday:02d}{t.tm_mon:02d}{t.tm_year % 100:02d}"


def _pos(s: Snapshot) -> tuple[str, str, str, str]:
    if not s.valid or s.lat is None or s.lon is None:
        return "", "", "", ""
    la, lh = fmt_lat(s.lat)
    lo, oh = fmt_lon(s.lon)
    return la, lh, lo, oh


def _motion(s: Snapshot, st: Style) -> tuple[str, str]:
    """(speed kt, course deg) fields."""
    if s.valid and s.gs_kt is not None and s.trk_deg is not None:
        return f"{s.gs_kt:.1f}", f"{s.trk_deg % 360.0:.1f}"
    if st.unknown_motion == "zero":
        return "0.0", "0.0"
    return "", ""


def rmc(s: Snapshot, st: Style) -> bytes:
    la, lh, lo, oh = _pos(s)
    sog, cog = _motion(s, st)
    status = "A" if s.valid else "V"
    mode = st.mode if s.valid else "N"
    return frame(f"{st.talker}RMC,{_hms(s.utc, st.decimals)},{status},{la},{lh},{lo},{oh},{sog},{cog},{_dmy(s.utc)},,,{mode}")


def gga(s: Snapshot, st: Style) -> bytes:
    la, lh, lo, oh = _pos(s)
    if s.valid:
        q = str(st.fix_quality)
        n = f"{min(s.n_sats, 99):02d}"
        hd = f"{(s.hdop if s.hdop is not None else 99.9):.1f}"
        alt = f"{s.alt_m:.1f}" if s.alt_m is not None else ""
        alt_u = "M" if alt else ""
    else:
        q, n, hd, alt, alt_u = "0", "00", "", "", ""
    geoid_u = ""
    return frame(f"{st.talker}GGA,{_hms(s.utc, st.decimals)},{la},{lh},{lo},{oh},{q},{n},{hd},{alt},{alt_u},,{geoid_u},,")


def gsa(s: Snapshot, st: Style) -> bytes:
    if s.valid:
        h = f"{(s.hdop if s.hdop is not None else 99.9):.1f}"
        return frame(f"{st.talker}GSA,A,2,,,,,,,,,,,,,{h},{h},")
    return frame(f"{st.talker}GSA,A,1,,,,,,,,,,,,,,,")


def vtg(s: Snapshot, st: Style) -> bytes:
    sog, cog = _motion(s, st)
    kph = f"{float(sog) * 1.852:.1f}" if sog else ""
    mode = st.mode if s.valid else "N"
    return frame(f"{st.talker}VTG,{cog},T,,M,{sog},N,{kph},K,{mode}")


def gll(s: Snapshot, st: Style) -> bytes:
    la, lh, lo, oh = _pos(s)
    status = "A" if s.valid else "V"
    mode = st.mode if s.valid else "N"
    return frame(f"{st.talker}GLL,{la},{lh},{lo},{oh},{_hms(s.utc, st.decimals)},{status},{mode}")


def zda(s: Snapshot, st: Style) -> bytes:
    if s.utc is None:
        return frame(f"{st.talker}ZDA,,,,,00,00")
    t = time.gmtime(s.utc)
    return frame(f"{st.talker}ZDA,{_hms(s.utc, st.decimals)},{t.tm_mday:02d},{t.tm_mon:02d},{t.tm_year:04d},00,00")


def pgrme(s: Snapshot, st: Style) -> bytes:
    """Garmin estimated position error: horizontal ~95 % from the fix ellipse; vertical unknown."""
    if not s.valid or s.sigma_major_m is None:
        return frame("PGRME,,M,,M,,M")
    hpe = 2.0 * s.sigma_major_m
    return frame(f"PGRME,{hpe:.1f},M,{3 * hpe:.1f},M,{hpe * 1.2:.1f},M")


BUILDERS = {"RMC": rmc, "GGA": gga, "GSA": gsa, "VTG": vtg, "GLL": gll, "ZDA": zda, "PGRME": pgrme}


def epoch(s: Snapshot, st: Style, names: list[str]) -> list[bytes]:
    return [BUILDERS[n](s, st) for n in names]
