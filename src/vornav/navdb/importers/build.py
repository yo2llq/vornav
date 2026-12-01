"""Build the SQLite navigation database from OpenAIP export files."""

from __future__ import annotations

import os
import tempfile
import time
from typing import Iterable, Optional

from ..store import NavDb
from . import openaip, overrides


def build_from_openaip(paths: Iterable[str], out_path: str, countries: Optional[set[str]] = None,
                       declination_overrides: Optional[str] = None):
    """Parse the files and atomically write ``out_path``.  Returns (import report, override report or None).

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
    orep = None
    if declination_overrides:
        orep = overrides.apply(stations, overrides.load(declination_overrides))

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
            overrides=len(orep.applied) if orep else 0,
        )
        db.commit()
        db.close()
        os.replace(tmp, out_path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return report, orep
