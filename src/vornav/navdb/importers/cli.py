"""`vornav-build-navdb`: build the navigation database from OpenAIP export files."""

from __future__ import annotations

import argparse
import sys

from .build import build_from_openaip


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build the VOR-Fix navigation database from OpenAIP navaid exports.")
    ap.add_argument("--openaip", nargs="+", required=True, metavar="FILE", help="OpenAIP navaid export file(s) (JSON/GeoJSON)")
    ap.add_argument("--out", required=True, help="output SQLite file, e.g. /var/lib/vornav/navdb.sqlite")
    ap.add_argument("--country", action="append", default=[], help="keep only this ISO country code (repeatable)")
    ap.add_argument("--ourairports", metavar="CSV|download",
                    help="station declinations from OurAirports navaids.csv (public domain); 'download' fetches it")
    ap.add_argument("--declination-overrides", metavar="CSV", action="append", default=[],
                    help="station declinations (ident,freq_mhz,declination), e.g. from the AIP or from in-flight "
                         "calibration; repeatable, later files win; see docs/navdata.md")
    args = ap.parse_args(argv)
    try:
        report, dec_reports = build_from_openaip(args.openaip, args.out, {c.upper() for c in args.country} or None,
                                                 args.declination_overrides, args.ourairports)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(report.summary())
    for rep in dec_reports:
        print(rep.summary())
    if report.kept == 0:
        print("WARNING: no VOR stations were imported; check the file format and the type codes above", file=sys.stderr)
        return 2
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
