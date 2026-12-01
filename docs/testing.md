# Testing

```
pip install -e '.[web,dev]'
pytest                      # about a minute; no hardware needed
pytest -m integration       # only the multi-process test
```

| Level | What it proves |
|---|---|
| `test_common`, `test_navdb`, `test_nmea`, `test_timekeeper` | message bus, config, geodesy, database, sentence formats (validated with an independent parser, `pynmea2`), clock policy with a fake clock/RTC |
| `test_vor_demod*` | demodulator accuracy (< 0.15° at high SNR, ~1.5° rms at ~20 dB), Morse decoding, multi-station windows, performance |
| `test_solver`, `test_aggregator` | position recovery, covariance consistency (Monte-Carlo), co-channel ambiguity, fault exclusion, unknown variation |
| `test_tuner_planner`, `test_tuner` | window cover properties (random), station selection, resend/dead-station/ident behaviour on the bus |
| `test_sdr_capture` | capture state machine, RTL-SDR driver call sequence and error recovery (fake driver), spectrum and level |
| `test_aviation` | Garmin Aviation frames: layout, round trip, invalid flagging, service on a virtual serial port |
| `test_end_to_end` | simulated IQ → capture → demod → aggregator → solver → serial output (NMEA, checked with `pynmea2`) on a virtual serial port; compares with the true position |
| `test_tools` (integration) | `vornav-dev` starts every module as a real OS process; the dashboard API shows a fix and `valid` NMEA |

The simulator (`sim/vor_signal.py`) generates conventional-VOR IQ (30 Hz AM, 9960 Hz FM subcarrier,
ident) quantised to 8 bit like the dongle, with several stations at different offsets plus noise.

**Not covered by automated tests** (they need hardware): the real RTL-SDR, the real G3X, the DS3231, the
Pi's CPU load, the overlay/read-only boot and the systemd units' start-up. `docs/setup.md` has a
checklist for each.

## Desktop simulation

```
vornav-dev --config config/sim.toml --demo-db      # fictional stations; open http://127.0.0.1:8080
cat -v /tmp/vornav-sim/nmea.pty                     # the serial stream (Aviation format by default)
```

Edit `config/sim-scenario.toml` to move or fly the simulated aircraft (`gs_kt`, `trk_deg`).
