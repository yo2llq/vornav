# Architecture

VOR-Fix is a set of small programs, each a separate operating-system process (and a separate systemd
service on the appliance). They talk over a brokerless ZeroMQ bus; none of them imports another.

```
 RTL-SDR ──USB──> sdr_capture ──iq.block──> vor_demod ──vor.radial──> aggregator ──vor.set──> solver ──pos.fix──> nmea_out ──RS-232──> G3X
                      ^                                                  |   ^                  |                    |
                      |tune.cmd                                          |   |                  |                    |
                    tuner <───────── pos.fix / vor.set / vor.reject ─────┘   |   RPC            |                    |
                      |                                                   navdb <──────────────┘ (tuner, aggregator)  |
                      └─ RPC ──> navdb (SQLite, OpenAIP data)                                                          |
 G3X ──RS-232──> aux_in ──aux.time──> timekeeper ──time.status──> nmea_out, dashboard                                  |
                    └──aux.state (G3X GPS position, altitude)──> solver, aggregator, tuner                             |
 DS3231 ──I2C──> timekeeper                                                                                            |
 every module ──hb (heartbeat)──> webui (read-only dashboard on port 8080) <───────────── all topics ──────────────────┘
```

| Module | Job |
|---|---|
| `sdr_capture` | Owns one dongle. Tunes it on command, discards the retune transient, publishes raw IQ blocks (+ a 512-bin spectrum, clipping and level). Hardware calls run in a worker thread so the heartbeat never stalls. |
| `tuner` | Decides what to listen to. Picks stations by D-optimal geometry among those in radio range, packs them into the fewest tuning windows (never putting a channel on the dongle's DC spur), schedules Morse-ident dwells, sets aside stations that give no signal, scans the whole database until a position estimate exists. |
| `vor_demod` | Turns an IQ block into radials: channelises each expected VOR, recovers the 30 Hz variable (AM) and reference (FM on a 9960 Hz subcarrier) phases, measures the bearing and its scatter, decodes the Morse ident. `workers = N` splits channels across N processes. |
| `navdb` | Read-only SQLite navigation database (built from OpenAIP exports) behind a request/reply socket. |
| `aggregator` | Keeps the newest radial per frequency, ages them out, looks up candidate stations (several stations can share a frequency), uses the Morse ident to confirm or exclude candidates. |
| `solver` | Weighted least-squares position on the WGS-84 ellipsoid, with a chi-square consistency test, resolution of co-channel ambiguities, radio-horizon and prior-position plausibility checks, and isolation of one faulty radial when four or more are available. When it cannot decide it says "no fix". |
| `nmea_out` | Serial output to the avionics: Garmin "Aviation" format (default; read by a G3X GDU channel set to "Aviation In") or NMEA 0183. Once per second, aligned to the second. A stale fix is flagged invalid; with an unverified clock nothing is sent. |
| `aux_in` | Reads the G3X's own NMEA output: time, start-up position, altitude. Optional. |
| `timekeeper` | Clock policy (below). |
| `webui` | Read-only status dashboard. It only listens: it cannot change what the other modules do. |

## Bus

Each module owns exactly one PUB socket at `<run_dir>/<name>.pub` (ZeroMQ `ipc://`) and subscribes
to the publishers it needs. Messages are msgpack-encoded dataclasses (`common/messages.py`); IQ
samples travel as a second binary frame. The navigation database is a REQ/REP service with a
"lazy pirate" client (timeout and retry), so a stuck database service never blocks another module.
A slow consumer can lose old IQ blocks (small high-water marks) but can never block the capture.

Every module publishes a `hb` heartbeat once a second (status, uptime, module-specific counters),
and pings the systemd watchdog from the same place: a module that stops looping is restarted.

## Position solution

For each station the measured magnetic radial is converted to a true bearing with the *station's*
published magnetic variation (VOR radials are referenced to the station's calibrated north, not to
the local variation). The fix minimises the cross-track residuals in metres:

```
y_i = wrap180(radial_i − azimuth_i) · d_i            H_i = [cos az_i, −sin az_i]
σ_i² = (σ_meas² + σ_sys² + (v_max · age / d_i)²)       (in radians, ×d_i for metres)
```

`σ_sys` (default 1.5°) is the VOR system error and dominates; far stations therefore count for less.
The reported covariance is never smaller than the residuals support. The NMEA-format HDOP is
`σ_horizontal / hdop_scale_m` so the avionics can judge quality.

Frequencies are reused across Europe. When a frequency maps to several stations every combination is
solved; one is accepted only if the fit is consistent, every station is within radio-horizon range,
and the position is plausible against the previous fix (or the G3X GPS). If two assignments remain
equally plausible the solver refuses to guess.

## Time (clock policy)

The Raspberry Pi **software clock is the primary clock**.

1. **G3X time** — when the G3X sends valid NMEA (`RMC` status `A`), its time disciplines the software
   clock (stepped if it is more than 0.5 s off; the median of the last five sentences is used so one
   bad sentence does nothing) and, once an hour, is written to the **DS3231** (`hwclock --systohc`).
   Software-clock drift is measured against it and shown on the dashboard.
2. **DS3231** — with no G3X time, the RTC is compared with the software clock every 10 minutes and
   corrects it if they differ by more than ~1.5 s (the RTC counts whole seconds).
3. **Neither** — the software clock free-runs and is reported as *unverified*.

The clock counts as *trusted* for two hours after the last verification. While it is not trusted the
serial output transmits **nothing**; the dashboard still shows the computed position and time
(`nmea.require_trusted_time = false` would transmit anyway). The G3X position (when valid) is also the starting position for the tuner
and the solver; the dashboard shows the difference between the VOR fix and the G3X GPS.

## Station declination calibration

With the G3X GPS available, the solver also compares every radial with the bearing from the station to
the GPS position and accumulates, per station, the declination that fits (median and robust scatter).
The dashboard shows it next to the database value and offers it as a `--declination-overrides` file,
so the database can be corrected after a flight. The calibration never changes the running solution.

## Output to the G3X

The G3X has no NMEA *input* (installation manual 190-01115-01 Rev. BA, §31.4.21 RS-232 Configuration
Page). The RS-232 input that carries position from an external navigator is **"Aviation In"** — the
format the older Garmin panel navigators (GPS 155XL, GNC 300XL, non-WAAS GNS) send. VOR-Fix sends that
format: latitude/longitude, NAV-valid flag, magnetic variation (mean of the stations used), and track /
ground speed only when `solver.publish_motion` is on. Route fields are sent as "no data"; the format
carries no time. Per the manual (§2.5.1, §31.4.24) the G3X uses an external navigator's position as a
**backup**, when no GDU/GPS 20A position is available, which is exactly the role of this device.

## Failure behaviour

* A module that crashes or hangs is restarted by systemd (`Restart=always`, watchdog); the others carry on.
* No fix for `stale_s` seconds → the output flags the position invalid (Aviation: NAV flag `N` and dashes; NMEA: void sentences). It never repeats an old position as valid.
* USB adapter unplugged → `nmea_out` reconnects by itself; the dashboard shows the fault.
* RTL-SDR error → `sdr_capture` reports `error`, reopens the dongle on the next request.
* Everything that can go wrong in the radio chain (no carrier, clipping, bad modulation depth) is reported with a reason; nothing is silently dropped.
