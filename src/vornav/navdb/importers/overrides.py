"""Station declination overrides.

A VOR's radials are referenced to the *station declination* set when the station was last aligned
and published in the AIP (ENR 4.1, "VAR/STN DEC" or similar). OpenAIP's ``magneticDeclination`` is
usually a magnetic-model value for today at the station's position (many decimals), which can differ
by a degree or two. Every degree of error moves a fix by about 1 NM per 60 NM of distance, so for
the stations you rely on, put the AIP values in a CSV file:

    ident,freq_mhz,declination
    DVA,109.80,5E
    TGJ,115.30,5.5E
    CLJ,111.20,-1.0        # signed numbers are east positive

``freq_mhz`` may be empty (then the ident alone selects the station; ambiguous idents are rejected).
Rows with an empty ``declination`` are skipped, so a template listing every station can be filled in
gradually. Extra columns (name, country, notes, ...) are ignored.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class OverrideReport:
    applied: list[str] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    ambiguous: list[str] = field(default_factory=list)

    label: str = ""

    def summary(self) -> str:
        s = f"station declination overrides applied{' from ' + self.label if self.label else ''}: {len(self.applied)}"
        if self.applied:
            s += " (" + ", ".join(self.applied) + ")"
        if self.unmatched:
            s += "\nWARNING: overrides with no matching station: " + ", ".join(self.unmatched)
        if self.ambiguous:
            s += "\nWARNING: overrides matching several stations (add freq_mhz): " + ", ".join(self.ambiguous)
        return s


def parse_declination(text: str) -> float:
    t = text.strip().upper().replace("°", "").replace(" ", "")
    if not t:
        raise ValueError("empty declination")
    if t[-1] in "EW":
        v = float(t[:-1])
        return v if t[-1] == "E" else -v
    if t[0] in "EW":
        v = float(t[1:])
        return v if t[0] == "E" else -v
    return float(t)


def load(path: str) -> list[tuple[str, Optional[int], float]]:
    rows = []
    with open(path, newline="", encoding="utf-8") as fh:
        lines = [ln.split("#", 1)[0] for ln in fh if ln.split("#", 1)[0].strip()]
    for i, r in enumerate(csv.DictReader(lines)):
        try:
            if not (r.get("declination") or "").strip():
                continue  # not filled in yet
            ident = r["ident"].strip().upper()
            f = (r.get("freq_mhz") or "").strip()
            freq = int(round(float(f) * 1000)) if f else None
            rows.append((ident, freq, parse_declination(r["declination"])))
        except (KeyError, ValueError, AttributeError) as exc:
            raise ValueError(f"{path}: row {i + 2}: {exc}") from None
    return rows


def apply(stations: list[dict], rows: list[tuple[str, Optional[int], float]], source: str = "aip") -> OverrideReport:
    rep = OverrideReport()
    for ident, freq, dec in rows:
        hits = [s for s in stations if s["ident"] == ident and (freq is None or s["freq_khz"] == freq)]
        label = ident + (f"/{freq / 1000:.2f}" if freq else "")
        if not hits:
            rep.unmatched.append(label)
        elif len(hits) > 1:
            rep.ambiguous.append(label)
        else:
            old = hits[0]["var_deg"]
            hits[0]["var_deg"] = dec
            hits[0]["var_source"] = source
            rep.applied.append(f"{label} {old if old is None else round(old, 2)} -> {dec:g}")
    return rep
