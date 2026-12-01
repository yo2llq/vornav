# Navigation data (OpenAIP)

Station positions, frequencies, elevations and magnetic variations come from **OpenAIP**
(https://www.openaip.net). The data is **not** in this repository.

> **Licence.** OpenAIP data is licensed for **non-commercial use with attribution** (CC BY-NC).
> That is *not* an open-source licence in the strict sense; this was discussed and accepted for this
> project. The dashboard footer shows the attribution. Do not redistribute the database inside a
> commercial product.

## Build the database (on a PC, not on the Pi)

1. Create an OpenAIP account and download the **navaid** export for the countries you fly in
   (JSON). Keep every file; the importer accepts several.
2. Build:

   ```
   pip install .                      # in this repository, in any virtualenv
   vornav-build-navdb --openaip ro_nav.json hu_nav.json rs_nav.json --out navdb.sqlite
   ```

   Use `--country RO --country HU` to keep only some countries from a larger file.
3. **Read the report.** It prints how many records were read and kept, the *raw type codes* it
   saw, why records were skipped, and how many stations have no usable magnetic variation
   (those cannot be used for a fix).
4. Copy to the Pi: `install-navdb.sh navdb.sqlite` (see `docs/appliance.md`).

The build is atomic: a failed build never replaces a good file.

## Please verify against a real export (open item)

The importer is written against the documented OpenAIP layouts, tolerant of the old GeoJSON and the
current JSON, but **three assumptions could not be checked in the development sandbox** (OpenAIP's
schema documentation was not reachable):

1. the integer `type` codes (assumed 0 DME, 1 TACAN, 2 NDB, 3 VOR, 4 VOR-DME, 5 VORTAC, 6 DVOR, 7 DVOR-DME, 8 DVORTAC);
2. the sign of `magneticDeclination` (assumed **east positive**, which is what the solver needs);
3. the unit of `frequency.value` (assumed MHz).

If the report's "raw type values seen" list does not match what you expect, or the VOR count looks
wrong, send me a small export (a few stations) and I will correct the mapping. A wrong declination sign
shows up as a *systematic* bearing error that is twice the declination — the first ground test
(below) catches it: compare the dashboard's radial with the one the tool predicts.

## Currency

VOR networks change (decommissioning, new DVORs): rebuild the database on every AIRAC cycle you
rely on it, and treat the database date (`built` in the dashboard footer) as part of the preflight check.
