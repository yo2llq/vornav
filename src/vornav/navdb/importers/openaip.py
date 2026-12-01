"""OpenAIP navaid importer.

OpenAIP (https://www.openaip.net) data is **not** bundled with this project and
is licensed by OpenAIP for non-commercial use with attribution; fetch your own
export under your own account and point the importer at the file(s).

The parser is deliberately tolerant, because OpenAIP has used more than one
layout over time.  It accepts

* the current API / export JSON: a list, ``{"items": [...]}`` or a single record,
  with fields such as ``identifier``, ``type`` (integer code), ``geometry``
  (GeoJSON point, [lon, lat]), ``frequency.value`` (MHz), ``elevation``,
  ``magneticDeclination`` and ``alignedTrueNorth``;
* GeoJSON ``FeatureCollection`` files in the older layout (``properties.id``,
  ``properties.radios[0].frequency``, ``properties.params.declination``).

The importer reports how many records of each raw ``type`` it saw and why
records were skipped, so a wrong assumption about a code shows up immediately
instead of silently dropping stations.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator, Optional

# Integer codes used by the current OpenAIP schema.  Checked against a real export (Romania, 2026):
# 0 DME (an ILS-DME), 2 NDB, 4 VOR-DME, 7 DVOR-DME appeared with the expected frequencies; the
# others follow the same published enumeration.  The report prints every raw code it encountered.
# Units seen in the same export: frequency 1 = kHz / 2 = MHz, elevation 0 = metres, range 2 = NM;
# magneticDeclination is east positive.
TYPE_CODES = {0: "DME", 1: "TACAN", 2: "NDB", 3: "VOR", 4: "VOR-DME", 5: "VORTAC", 6: "DVOR", 7: "DVOR-DME", 8: "DVORTAC"}
VOR_TYPES = {"VOR", "VOR-DME", "VORTAC", "DVOR", "DVOR-DME", "DVORTAC"}
VOR_BAND_KHZ = (108_000, 117_950)
SOURCE = "openaip"
LICENSE_NOTE = "openAIP data (https://www.openaip.net): non-commercial use, attribution required, see openAIP terms"


@dataclass
class ImportReport:
    read: int = 0
    kept: int = 0
    skipped: Counter = field(default_factory=Counter)
    raw_types: Counter = field(default_factory=Counter)  # raw type value -> count (all records)
    kept_types: Counter = field(default_factory=Counter)
    missing_variation: int = 0

    def summary(self) -> str:
        lines = [f"records read: {self.read}, VOR stations kept: {self.kept}"]
        if self.skipped:
            lines.append("skipped: " + ", ".join(f"{k}={v}" for k, v in sorted(self.skipped.items())))
        lines.append("raw type values seen: " + ", ".join(f"{k!r}={v}" for k, v in sorted(self.raw_types.items(), key=lambda kv: str(kv[0]))))
        if self.kept_types:
            lines.append("kept by type: " + ", ".join(f"{k}={v}" for k, v in sorted(self.kept_types.items())))
        if self.kept:
            lines.append(f"stations without a usable magnetic variation: {self.missing_variation} (they cannot be used for a fix)")
        return "\n".join(lines)


# ----------------------------------------------------------------- helpers
def _dig(d: Any, *path: str) -> Any:
    for p in path:
        if not isinstance(d, dict) or p not in d:
            return None
        d = d[p]
    return d


def _first(*vals: Any) -> Any:
    for v in vals:
        if v is not None and v != "":
            return v
    return None


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip().replace(",", "."))
        except ValueError:
            return None
    return None


def _iter_records(doc: Any) -> Iterator[dict]:
    if isinstance(doc, list):
        for r in doc:
            if isinstance(r, dict):
                yield r
    elif isinstance(doc, dict):
        for key in ("items", "features", "navaids", "data", "results"):
            if isinstance(doc.get(key), list):
                yield from _iter_records(doc[key])
                return
        yield doc


def _flatten(rec: dict) -> dict:
    """Merge GeoJSON ``properties`` into the record so one code path handles both layouts."""
    props = rec.get("properties")
    if isinstance(props, dict):
        merged = dict(props)
        if "geometry" in rec and "geometry" not in merged:
            merged["geometry"] = rec["geometry"]
        return merged
    return rec


def normalize_type(raw: Any) -> Optional[str]:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)) and int(raw) == raw:
        return TYPE_CODES.get(int(raw))
    if isinstance(raw, str):
        s = raw.strip().upper().replace("_", "-").replace(" ", "-").replace("/", "-")
        if s.isdigit():
            return TYPE_CODES.get(int(s))
        return {"VORDME": "VOR-DME", "DVORDME": "DVOR-DME", "VOR-DME": "VOR-DME"}.get(s, s)
    return None


def _freq_khz(rec: dict) -> Optional[int]:
    raw = _first(
        _dig(rec, "frequency", "value"),
        rec.get("frequency") if not isinstance(rec.get("frequency"), dict) else None,
        rec.get("freq"),
    )
    if raw is None and isinstance(rec.get("radios"), list) and rec["radios"]:
        first_radio = rec["radios"][0]
        raw = _first(_dig(first_radio, "frequency", "value"), first_radio.get("frequency") if isinstance(first_radio, dict) else None)
    v = _num(raw)
    if v is None:
        return None
    unit = str(_dig(rec, "frequency", "unit") if _dig(rec, "frequency", "unit") is not None else "").lower()
    if unit in ("1", "khz"):  # OpenAIP unit code 1 = kHz (NDBs)
        return int(round(v))
    if unit in ("2", "mhz"):  # OpenAIP unit code 2 = MHz (VOR, DME, ILS)
        return int(round(v * 1000.0))
    if v > 1000.0:  # no unit: already kHz (a VOR is 108-118 when expressed in MHz)
        return int(round(v))
    return int(round(v * 1000.0))


def _coords(rec: dict) -> Optional[tuple[float, float]]:
    geom = rec.get("geometry")
    if isinstance(geom, dict) and isinstance(geom.get("coordinates"), (list, tuple)) and len(geom["coordinates"]) >= 2:
        lon, lat = _num(geom["coordinates"][0]), _num(geom["coordinates"][1])
    else:
        lat = _num(_first(rec.get("lat"), rec.get("latitude")))
        lon = _num(_first(rec.get("lon"), rec.get("lng"), rec.get("longitude")))
    if lat is None or lon is None or not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return lat, lon


def _elev_ft(rec: dict) -> float:
    e = rec.get("elevation")
    unit = None
    if isinstance(e, dict):
        v = _num(e.get("value"))
        unit = e.get("unit")
    else:
        v = _num(_first(e, rec.get("elev")))
    if v is None:
        return 0.0
    if str(unit).lower() in ("1", "ft", "feet", "foot"):
        return v
    return v / 0.3048  # metres (also the assumption when the unit is missing)


def _variation(rec: dict) -> Optional[float]:
    v = _num(_first(rec.get("magneticDeclination"), rec.get("declination"), _dig(rec, "params", "declination")))
    return v


def _aligned(rec: dict) -> bool:
    v = _first(rec.get("alignedTrueNorth"), rec.get("alignedtotruenorth"), _dig(rec, "params", "alignedtotruenorth"))
    return v is True or str(v).lower() == "true"


def _range_nm(rec: dict) -> float:
    r = rec.get("range")
    v = _num(r.get("value")) if isinstance(r, dict) else _num(_first(r, _dig(rec, "params", "range")))
    return float(v) if v is not None else 0.0


def _ident(rec: dict) -> Optional[str]:
    ident = _first(rec.get("identifier"), rec.get("ident"))
    if ident is None:
        legacy = rec.get("id")
        if isinstance(legacy, str) and legacy.isalnum() and len(legacy) <= 5:
            ident = legacy
    return str(ident).strip().upper() if ident is not None else None


# ------------------------------------------------------------------- parser
def parse_records(records: Iterable[dict], report: ImportReport, countries: Optional[set[str]] = None) -> list[dict]:
    out: list[dict] = []
    seen: set = set()
    for raw in records:
        report.read += 1
        rec = _flatten(raw)
        report.raw_types[rec.get("type")] += 1
        vtype = normalize_type(rec.get("type"))
        if vtype not in VOR_TYPES:
            report.skipped["not a VOR type"] += 1
            continue
        country = str(rec.get("country") or "").upper()
        if countries and country and country not in countries:
            report.skipped["country filtered"] += 1
            continue
        ident = _ident(rec)
        if not ident:
            report.skipped["no identifier"] += 1
            continue
        freq = _freq_khz(rec)
        if freq is None:
            report.skipped["no frequency"] += 1
            continue
        if not (VOR_BAND_KHZ[0] <= freq <= VOR_BAND_KHZ[1]):
            report.skipped["frequency outside 108-118 MHz"] += 1
            continue
        pos = _coords(rec)
        if pos is None:
            report.skipped["no valid position"] += 1
            continue
        var = _variation(rec)
        aligned = _aligned(rec)
        key = (ident, freq, round(pos[0], 4), round(pos[1], 4))
        if key in seen:
            report.skipped["duplicate"] += 1
            continue
        seen.add(key)
        if var is None and not aligned:
            report.missing_variation += 1
        out.append(
            {
                "source": SOURCE,
                "ext_id": str(_first(rec.get("_id"), rec.get("guid"), rec.get("id")) or ""),
                "ident": ident,
                "name": str(rec.get("name") or ""),
                "type": vtype,
                "freq_khz": freq,
                "lat": pos[0],
                "lon": pos[1],
                "elev_ft": round(_elev_ft(rec), 1),
                "var_deg": var,
                "var_source": "openaip" if var is not None else "",
                "aligned_true_north": aligned,
                "range_nm": _range_nm(rec),
                "country": country,
            }
        )
        report.kept += 1
        report.kept_types[vtype] += 1
    return out


def load_file(path: str) -> Iterator[dict]:
    with open(path, "r", encoding="utf-8") as fh:
        doc = json.load(fh)
    yield from _iter_records(doc)
