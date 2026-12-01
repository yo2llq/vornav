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

## Format: checked against a real export

A Romanian export (`ro_nav.geojson`, GeoJSON FeatureCollection, current OpenAIP field names) was
checked: type codes 0 DME (an ILS-DME), 2 NDB, 4 VOR-DME, 7 DVOR-DME; frequency unit 1 = kHz, 2 = MHz;
elevation unit 0 = metres; range unit 2 = NM; `magneticDeclination` east positive (≈ +6° in Romania).
The importer handles all of these; it reads 30 records and keeps the 11 VOR-type stations.

## Station declination (important for accuracy)

A VOR's radials are referenced to its **station declination**, fixed when the station was last aligned
and published in the AIP (ENR 4.1). **Every degree of error moves the fix by about 1 NM per 60 NM of
distance.** There is no single free, current, Europe-wide dataset of station declinations, so VOR-Fix
combines three sources, lowest to highest priority:

| Source | What it is | Quality |
|---|---|---|
| OpenAIP `magneticDeclination` | mostly a magnetic-model value for recent years (many decimals); some stations hand-edited to whole degrees | right for recently realigned stations; off by the drift since alignment for the others |
| AIP ENR 4.1 | the official value ("MAG: 5°E (2022)") | authoritative; must be read per country and AIRAC cycle |
| **In-flight calibration** | VOR-Fix compares each radial with the G3X GPS position and measures the declination the station is really aligned to | automatic, current, and includes this receiver's own bias |

Checked: the Czech eAIP (AIRAC 2026-08-06) gives BNO 5°E, NER 4°E, OTA 6°E, OKL 5°E, VOZ 5°E,
all realigned 2021–2024 and within 0.7° of OpenAIP. OurAirports' `slaved_variation_deg` (public
domain) is available as an option (`--ourairports download`), but its values are years old: for many
stations it says 2–4° less than OpenAIP, and where the AIP was checked, OpenAIP was the closer one. Use
it only as a hint for stations you cannot check in the AIP.

### Workflow

1. Build the database and a template listing every station:

   ```
   vornav-build-navdb --openaip *_nav.geojson --out navdb.sqlite
   vornav-declination-template --navdb navdb.sqlite --ourairports download --out station-declinations.csv
   ```

2. Fill the `declination` column from the AIPs (5E, 2.5W or signed numbers, east positive; empty rows are
   ignored). The template shows the database value and the OurAirports value for reference.
3. **Fly with the G3X NMEA connected** (`[aux] enabled = true`). The dashboard card *Station declination,
   measured in flight* fills up; after the flight download the file (*Download as override file*).
   Only stations with at least 30 samples and less than 1° scatter carry a value. A difference that is the
   same on every station is a receiver bias: correct it with `[demod] cal_offset_deg` instead.
4. Rebuild with both files; later files win:

   ```
   vornav-build-navdb --openaip *_nav.geojson \
       --declination-overrides station-declinations.csv \
       --declination-overrides inflight-declinations-20261215-1030.csv --out navdb.sqlite
   ```

The report lists every value applied; the database records where each declination came from
(`openaip`, `ourairports`, `aip`, `inflight`), and the dashboard shows it per station.

## Coverage

Stations across the border are often the best ones: download the exports of all neighbouring countries
and build one database from all files. In the Romanian file alone, western Romania is covered only by
stations to its east (DVA, TGJ, CLJ), which gives poor geometry and short range; Hungarian and Serbian
stations fill the west and south. Check the station list against the AIP ENR 4.1 of each country: OpenAIP
is community-maintained and can be incomplete or out of date.

## Currency

VOR networks change (decommissioning, new DVORs): rebuild the database on every AIRAC cycle you
rely on it, and treat the database date (`built` in the dashboard footer) as part of the preflight check.
