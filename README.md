# VOR-Fix

A standalone, **supplemental** airborne navigation source. It receives several VOR transmitters at
once with an inexpensive RTL-SDR dongle on a Raspberry Pi, looks the stations up in a database,
computes the aircraft position from the radials, and sends it over **RS-232 in Garmin's "Aviation"
format** (what a G3X accepts from an external navigator; NMEA 0183 is available for other equipment). A web dashboard shows the status.

> **Experimental.** Not certified equipment. It must not be the only means of navigation. A VOR fix is
> typically good to 1–3 NM.

## What it does

* Scans or simultaneously receives VOR channels (a 1.2 MS/s window covers several channels), demodulates the 30 Hz bearing signals and decodes the Morse ident.
* Picks the stations with the best geometry that are within radio range, resolves co-channel (frequency reuse) ambiguities, rejects inconsistent radials.
* Flags the output invalid when it cannot give a trustworthy position — it never repeats an old position as valid — and transmits nothing at all while the clock is unverified (the dashboard still shows the position and time).
* Optionally reads the G3X's own NMEA for time, a start-up position and altitude; keeps a DS3231 real-time clock calibrated from it.
* Runs as an **appliance**: read-only root filesystem, hardware watchdog, all modules supervised by systemd.

## Architecture in one paragraph

Independent processes — `sdr_capture`, `vor_demod`, `navdb`, `tuner`, `aggregator`, `solver`,
`nmea_out`, `aux_in`, `timekeeper`, `webui` — communicate over a brokerless ZeroMQ bus; each owns
one publisher socket and can crash or restart without taking the others down. See
[docs/architecture.md](docs/architecture.md).

## Documents

| | |
|---|---|
| [docs/setup.md](docs/setup.md) | **Initial setup procedure**: prerequisites, step-by-step, calibration, tests, checklists, open items |
| [docs/hardware.md](docs/hardware.md) | parts, wiring (DS3231, RS-232), antenna, power |
| [docs/appliance.md](docs/appliance.md) | read-only operation, updating data, recovery |
| [docs/navdata.md](docs/navdata.md) | building the navigation database from OpenAIP |
| [docs/architecture.md](docs/architecture.md) | modules, bus, solver, clock policy |
| [docs/testing.md](docs/testing.md) | test levels, desktop simulation |

## Try it without hardware

```
python -m venv .venv && . .venv/bin/activate
pip install -e '.[web,dev]'
pytest
vornav-dev --config config/sim.toml --demo-db        # then open http://127.0.0.1:8080
```

## Licence and data

Code: BSD-3-Clause (see `LICENSE`). Navigation data (OpenAIP) is **not** included and is licensed
by OpenAIP for non-commercial use with attribution; see [docs/navdata.md](docs/navdata.md).
