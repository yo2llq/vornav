"""`vornav-declination-template`: a CSV listing every station of a database, ready to be filled in
with station declinations from the AIP (and used with ``vornav-build-navdb --declination-overrides``).

    vornav-declination-template --navdb navdb.sqlite --ourairports download --out station-declinations.csv

Columns ``declination`` (empty: to fill in) and, for reference, the database value with its source and
the OurAirports ``slaved_variation_deg`` (a dated public-domain value) when available.
"""

from __future__ import annotations

import argparse
import csv
import sys

from ..store import NavDb
from . import ourairports


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--navdb", required=True)
    ap.add_argument("--ourairports", metavar="CSV|download", help="add OurAirports values as a reference column")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    db = NavDb(args.navdb)
    stations = [dict(ident=s.ident, freq_khz=s.freq_khz, lat=s.lat, lon=s.lon, var_deg=s.var_deg, name=s.name,
                     country=s.country, type=s.type, db_source=s.var_source)
                for s in db.all_stations()]
    db.close()
    oa = {}
    if args.ourairports:
        probe = [dict(s) for s in stations]
        ourairports.apply(probe, ourairports.read(args.ourairports))
        oa = {(p["ident"], p["freq_khz"]): p["var_deg"] for p in probe if p.get("var_source") == "ourairports"}
    stations.sort(key=lambda s: (s["country"], s["ident"]))
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        fh.write("# Fill 'declination' with the station declination from the AIP ENR 4.1 (5E, 2.5W or signed, east positive).\n")
        fh.write("# Empty rows are ignored. Then: vornav-build-navdb ... --declination-overrides THIS_FILE\n")
        w = csv.writer(fh)
        w.writerow(["ident", "freq_mhz", "declination", "name", "country", "type", "database_declination",
                    "database_source", "ourairports_declination"])
        for s in stations:
            o = oa.get((s["ident"], s["freq_khz"]))
            w.writerow([s["ident"], f"{s['freq_khz'] / 1000:.2f}", "", s["name"], s["country"], s["type"],
                        "" if s["var_deg"] is None else round(s["var_deg"], 2), s["db_source"],
                        "" if o is None else o])
    print(f"wrote {args.out}: {len(stations)} stations" + (f", {len(oa)} with an OurAirports value" if args.ourairports else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
