"""Garmin "Aviation" RS-232 output format (what a G3X GDU reads on a channel set to "Aviation In").

Layout per Garmin's published description of the format (e.g. GNS 430W installation manual
190-00356-02, Appendix D) and a byte capture of a working stream:

    STX
    z aaaaa          GPS altitude, feet                       (we send dashes: no altitude source)
    A s dd mmhh      latitude: N/S, degrees, minutes and hundredths
    B s ddd mmhh     longitude: E/W, degrees, minutes and hundredths
    C ddd            track, whole degrees (magnetic)
    D sss            ground speed, knots
    E ddddd          distance to waypoint, 0.1 NM             (no route: dashes)
    G snnnn          cross-track error                        (no route: dashes)
    I dddd           desired track, 0.1 deg                   (no route: dashes)
    K ccccc          destination identifier                   (no route: dashes)
    L dddd           bearing to destination, 0.1 deg          (no route: dashes)
    Q sddd           magnetic variation E/W, 0.1 deg
    S ----f          NAV flag: f = '-' valid, 'N' flagged
    T ---------      warnings (always dashes)
    l dddddd         distance to destination, 0.1 NM          (no route: dashes)
    w01 <seq>        "no active route" type-2 sentence
    ETX

Every record ends with CR LF.  Unavailable data is sent as dashes.  The format carries no time.
"""

from __future__ import annotations

import math
from typing import Optional

from .sentences import Snapshot

STX, ETX, CRLF = b"\x02", b"\x03", b"\r\n"
NO_ROUTE_SEQ = 0x40  # as observed in a working stream: last-waypoint flag, no waypoint data


def _dm(value: float, deg_digits: int, pos: str, neg: str) -> str:
    h = pos if value >= 0 else neg
    a = abs(value)
    d = int(a)
    mh = int(round((a - d) * 6000.0))  # minutes * 100
    if mh >= 6000:
        d, mh = d + 1, 0
    return f"{h} {d:0{deg_digits}d} {mh:04d}"


def _rec(tag: str, body: str) -> bytes:
    return (tag + body).encode("ascii") + CRLF


def frame(s: Snapshot, mag_var_deg: Optional[float] = None) -> bytes:
    valid = s.valid and s.lat is not None and s.lon is not None
    out = [STX, _rec("z", "-----")]
    if valid:
        out += [_rec("A", _dm(s.lat, 2, "N", "S")), _rec("B", _dm(s.lon, 3, "E", "W"))]
    else:
        out += [_rec("A", "- -- ----"), _rec("B", "- --- ----")]
    if valid and s.trk_deg is not None and s.gs_kt is not None:
        trk_mag = (s.trk_deg - (mag_var_deg or 0.0)) % 360.0
        out += [_rec("C", f"{int(round(trk_mag)) % 360:03d}"), _rec("D", f"{min(int(round(s.gs_kt)), 999):03d}")]
    else:
        out += [_rec("C", "---"), _rec("D", "---")]
    out += [_rec("E", "-----"), _rec("G", "-----"), _rec("I", "----"), _rec("K", "-----"), _rec("L", "----")]
    if mag_var_deg is not None and math.isfinite(mag_var_deg):
        v = int(round(abs(mag_var_deg) * 10))
        out.append(_rec("Q", f"{'E' if mag_var_deg >= 0 else 'W'}{min(v, 999):03d}"))
    else:
        out.append(_rec("Q", "----"))
    out += [_rec("S", "----" + ("-" if valid else "N")), _rec("T", "---------"), _rec("l", "------")]
    out += [b"w01" + bytes([NO_ROUTE_SEQ]) + CRLF, ETX]
    return b"".join(out)


def parse(data: bytes) -> dict:
    """Decode one frame (used by the tests and the dashboard preview)."""
    if not (data.startswith(STX) and data.endswith(ETX)):
        raise ValueError("missing STX/ETX")
    recs: dict[str, str] = {}
    for line in data[1:-1].split(CRLF):
        if not line:
            continue
        if line.startswith(b"w"):
            recs["w"] = line[1:3].decode() + f"/{line[3]:#04x}"
            continue
        recs[chr(line[0])] = line[1:].decode("ascii")
    out: dict = {"valid": recs.get("S", "")[-1:] == "-"}

    def dm(txt: str, neg: str) -> Optional[float]:
        if "-" in txt[1:]:
            return None
        h, d, mh = txt.split(" ")
        v = int(d) + int(mh) / 6000.0
        return -v if h == neg else v

    out["lat"] = dm(recs["A"], "S")
    out["lon"] = dm(recs["B"], "W")
    out["track_mag"] = None if "-" in recs["C"] else int(recs["C"])
    out["gs_kt"] = None if "-" in recs["D"] else int(recs["D"])
    q = recs["Q"]
    out["mag_var"] = None if "-" in q else (1 if q[0] == "E" else -1) * int(q[1:]) / 10.0
    out["records"] = recs
    return out
