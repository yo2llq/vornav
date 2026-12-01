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

A VOR's radials are referenced to its **station declination**, fixed when the station was aligned and
published in the AIP (ENR 4.1). OpenAIP's `magneticDeclination` is mostly a magnetic-model value at the
station position with many decimals (e.g. 6.5209…); it can differ from the station declination by a
degree or two, and **every degree moves the fix by about 1 NM per 60 NM of distance**. For the stations you
rely on, take the declination from the AIP and give it to the importer:

```
# dec.csv   (signed numbers are east positive; 5E / 2W also accepted)
ident,freq_mhz,declination
DVA,109.80,5E
```

```
vornav-build-navdb --openaip ro_nav.geojson hu_nav.geojson rs_nav.geojson \
                   --declination-overrides dec.csv --out navdb.sqlite
```

Rows with an empty `declination` are ignored, so a template listing every station (extra columns such as
name and country are allowed) can be filled in gradually.

The report lists every override applied and any that matched no station. The dashboard footer shows how
many station declinations came from the AIP.

## Coverage

Stations across the border are often the best ones: download the exports of all neighbouring countries
and build one database from all files. In the Romanian file alone, western Romania is covered only by
stations to its east (DVA, TGJ, CLJ), which gives poor geometry and short range; Hungarian and Serbian
stations fill the west and south. Check the station list against the AIP ENR 4.1 of each country: OpenAIP
is community-maintained and can be incomplete or out of date.

## Currency

VOR networks change (decommissioning, new DVORs): rebuild the database on every AIRAC cycle you
rely on it, and treat the database date (`built` in the dashboard footer) as part of the preflight check.
