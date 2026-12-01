"""Build the SQLite navigation database from OpenAIP export files."""

from __future__ import annotations

import os
import tempfile
import time
from typing import Iterable, Optional

from ..store import NavDb
from collections import Counter

from . import openaip, overrides
from . import ourairports as ourairports_mod


def build_from_openaip(paths: Iterable[str], out_path: str, countries: Optional[set[str]] = None,
                       declination_overrides=None, ourairports: Optional[str] = None):
    """Parse the files and atomically write ``out_path``.

    Station declinations, lowest to highest priority: OpenAIP, OurAirports (``ourairports``: a
    navaids.csv or "download"), then each ``declination_overrides`` CSV in the order given (AIP values,
    in-flight calibration results).  Returns (import report, list of declination reports).

    The database is built in a temporary file next to the target and then
    renamed over it, so a power loss during an update never leaves a half-written
    database in place.
    """
    paths = list(paths)
    report = openaip.ImportReport()
    stations: list[dict] = []
    for p in paths:
        stations += openaip.parse_records(openaip.load_file(p), report, countries)

    # the same navaid can appear in several country files: keep the first
    unique: dict = {}
    for s in stations:
        unique.setdefault((s["ident"], s["freq_khz"], round(s["lat"], 4), round(s["lon"], 4)), s)
    stations = list(unique.values())
    dec_reports: list = []
    if ourairports:
        dec_reports.append(ourairports_mod.apply(stations, ourairports_mod.read(ourairports)))
    if isinstance(declination_overrides, str):
        declination_overrides = [declination_overrides]
    for f in declination_overrides or []:
        rows = overrides.load(f)
        label = os.path.basename(f)
        rep = overrides.apply(stations, rows, "inflight" if "inflight" in label.lower() else "aip")
        rep.label = label
        dec_reports.append(rep)
    sources = Counter(s.get("var_source") or "none" for s in stations)

    out_dir = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(out_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".navdb-", suffix=".tmp", dir=out_dir)
    os.close(fd)
    try:
        db = NavDb.create(tmp)
        db.insert_stations(stations)
        db.set_meta(
            source=openaip.SOURCE,
            license=openaip.LICENSE_NOTE,
            built_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            input_files=", ".join(os.path.basename(p) for p in paths),
            stations=len(stations),
            missing_variation=report.missing_variation,
            declination_sources=", ".join(f"{k}={v}" for k, v in sorted(sources.items())),
        )
        db.commit()
        db.close()
        os.replace(tmp, out_path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return report, dec_reports
