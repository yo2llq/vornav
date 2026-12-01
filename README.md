# VOR-Fix

A standalone, supplemental airborne navigation source. It receives two or more VOR
transmitters with inexpensive RTL-SDR dongles, computes the aircraft position from the
radials, and emits it as NMEA 0183 over RS-232 so it can be fed to a Garmin G3X.

> **Experimental.** This is not certified equipment and must not be the only means of
> navigation. A VOR fix is typically good to 1-3 nm.

Work in progress: see `docs/` (added as the project is built up) for architecture,
hardware and the read-only appliance image.
