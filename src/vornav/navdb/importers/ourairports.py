"""Station declinations from OurAirports (public domain).

OurAirports' ``navaids.csv`` has a ``slaved_variation_deg`` column: the declination a VOR is aligned
to (east positive), which is what the radials are referenced to.  OpenAIP's ``magneticDeclination``
is mostly today's magnetic-model value instead, and the two often differ by 2-4 degrees in Europe
(stations are aligned once, the magnetic field keeps moving).

The OurAirports values are not maintained against every AIP amendment, so the import reports each
match and the difference to OpenAIP; values from the AIP (``--declination-overrides``) and from
in-flight calibration take precedence.  Data: https://ourairports.com/data/ (public domain).
"""

from __future__ import annotations

import csv
import io
import urllib.request
from dataclasses import dataclass, field
from typing import Iterable, Optional

from ...common.geo import inverse

URL = "https://raw.githubusercontent.com/davidmegginson/ourairports-data/main/navaids.csv"
VOR_TYPES = {"VOR", "VOR-DME", "VORTAC", "DVOR", "DVOR-DME"}
MAX_DIST_M = 5_000.0


@dataclass
class OaReport:
    applied: list[tuple[str, float, Optional[float]]] = field(default_factory=list)  # ident, new, old
    no_value: list[str] = field(default_factory=list)
    no_match: list[str] = field(default_factory=list)

    def summary(self) -> str:
        lines = [f"OurAirports station declinations: {len(self.applied)} applied, "
                 f"{len(self.no_value)} matched without a value, {len(self.no_match)} not found"]
        big = [(i, n, o) for i, n, o in self.applied if o is not None and abs(n - o) >= 1.0]
        if big:
            lines.append("  differences to OpenAIP of 1 deg or more: "
                         + ", ".join(f"{i} {o:+.1f}->{n:+.1f}" for i, n, o in sorted(big)))
        if self.no_value or self.no_match:
            lines.append("  still from OpenAIP (take them from the AIP): " + ", ".join(sorted(self.no_value + self.no_match)))
        return "\n".join(lines)


def read(source: str) -> list[dict]:
    """``source`` is a local navaids.csv or "download"."""
    if source == "download":
        with urllib.request.urlopen(URL, timeout=60) as r:
            text = r.read().decode("utf-8")
    else:
        with open(source, encoding="utf-8") as fh:
            text = fh.read()
    rows = list(csv.DictReader(io.StringIO(text)))
    if rows and "slaved_variation_deg" not in rows[0]:
        raise ValueError(f"{source}: not an OurAirports navaids.csv (no slaved_variation_deg column)")
    return [r for r in rows if r.get("type") in VOR_TYPES]


def _f(v: str) -> Optional[float]:
    try:
        return float(v) if v not in ("", None) else None
    except ValueError:
        return None


def apply(stations: list[dict], navaids: Iterable[dict]) -> OaReport:
    by_ident: dict[str, list[dict]] = {}
    for r in navaids:
        by_ident.setdefault(r["ident"].strip().upper(), []).append(r)
    rep = OaReport()
    for st in stations:
        best = None
        for r in by_ident.get(st["ident"], []):
            fk, la, lo = _f(r["frequency_khz"]), _f(r["latitude_deg"]), _f(r["longitude_deg"])
            if fk is None or la is None or lo is None or int(round(fk)) != st["freq_khz"]:
                continue
            d = inverse(st["lat"], st["lon"], la, lo)[1]
            if d <= MAX_DIST_M and (best is None or d < best[0]):
                best = (d, r)
        label = f"{st['ident']}/{st['freq_khz'] / 1000:.2f}"
        if best is None:
            rep.no_match.append(label)
            continue
        v = _f(best[1].get("slaved_variation_deg", ""))
        if v is None:
            rep.no_value.append(label)
            continue
        v = round(v, 1)  # the file stores whole degrees with a small float residue (e.g. 3.007)
        rep.applied.append((label, v, st.get("var_deg")))
        st["var_deg"] = v
        st["var_source"] = "ourairports"
    return rep
