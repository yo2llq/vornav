"""NMEA 0183 framing helpers shared by the sender and the receiver."""

from __future__ import annotations

from typing import Optional


def checksum(body: str) -> str:
    """XOR of every character between '$' and '*', as two upper-case hex digits."""
    c = 0
    for ch in body:
        c ^= ord(ch)
    return f"{c:02X}"


def frame(body: str) -> bytes:
    """'GPRMC,...' -> b'$GPRMC,...*hh\\r\\n'."""
    return f"${body}*{checksum(body)}\r\n".encode("ascii")


def split(line: str) -> Optional[list[str]]:
    """Validate and split one sentence.  Returns the comma-separated fields (first one is the
    address, e.g. 'GPRMC') or None when the framing or the checksum is wrong."""
    line = line.strip()
    if not line.startswith("$") or "*" not in line:
        return None
    body, _, cs = line[1:].rpartition("*")
    if len(cs) != 2 or checksum(body) != cs.upper():
        return None
    return body.split(",")


def fmt_lat(lat: float) -> tuple[str, str]:
    h = "N" if lat >= 0 else "S"
    a = abs(lat)
    d = int(a)
    m = (a - d) * 60.0
    if round(m, 4) >= 60.0:
        d, m = d + 1, 0.0
    return f"{d:02d}{m:07.4f}", h


def fmt_lon(lon: float) -> tuple[str, str]:
    h = "E" if lon >= 0 else "W"
    a = abs(lon)
    d = int(a)
    m = (a - d) * 60.0
    if round(m, 4) >= 60.0:
        d, m = d + 1, 0.0
    return f"{d:03d}{m:07.4f}", h


def parse_coord(value: str, hemi: str) -> Optional[float]:
    """ddmm.mmmm / dddmm.mmmm + hemisphere -> signed degrees."""
    if not value or hemi not in ("N", "S", "E", "W"):
        return None
    try:
        dot = value.index(".")
        deg = int(value[: dot - 2])
        minutes = float(value[dot - 2:])
    except (ValueError, IndexError):
        return None
    if minutes >= 60.0:
        return None
    out = deg + minutes / 60.0
    return -out if hemi in ("S", "W") else out
