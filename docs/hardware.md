# Hardware

## Bill of materials

| Item | Status | Notes |
|---|---|---|
| Raspberry Pi 3B+ | chosen | 1 GB RAM is enough. Four cores: the demodulator can use two (`[demod].workers`). |
| microSD card, 16–32 GB, high-endurance / industrial grade | required | The root filesystem is read-only in flight, but the card is still written during setup and updates. |
| 5 V power supply, ≥ 2.5 A, low-noise | required | See *Power* below. A weak supply shows up as "under-voltage" on the dashboard. |
| RTL-SDR Blog V3 (R820T2, 1 ppm TCXO) | chosen | A second dongle doubles the update rate (not needed to start). |
| VHF antenna, 108–118 MHz, horizontally polarised | **to decide** | See *Antenna*. |
| USB ⇄ RS-232 adapter with real RS-232 levels (FTDI FT232R based, DB9) | chosen (to buy) | Not a TTL "USB serial" board: the G3X port is RS-232. |
| DS3231 RTC module, 3.3 V, I²C | approved | Optional but recommended. Battery: see below. |
| Metal enclosure, short USB cables with ferrites | recommended | Keeps the Pi's digital noise away from the VHF receiver. |
| FM broadcast band-stop filter (≈ 88–108 MHz) | **not included** | Add only if a flight/ground test shows FM broadcast breakthrough (rising noise floor, ghost carriers). |
| 12/28 V → 5 V converter | **not included, to decide** | Required for installation in an aircraft; must be fused, filtered, and rated for the aircraft bus. |
| RS-232 level shifter (e.g. MAX3232) | only for the GPIO UART option | The Pi's UART is 3.3 V logic. Never connect it directly to RS-232. |

## DS3231 wiring (Raspberry Pi 40-pin header)

| DS3231 | Pi pin |
|---|---|
| VCC | 1 (3.3 V) |
| GND | 6 |
| SDA | 3 (GPIO 2) |
| SCL | 5 (GPIO 3) |
| 32K, SQW | not connected |

Battery: a CR2032 is **not rechargeable**. Many cheap "ZS-042" boards have a charging circuit
that tries to charge it; use a rechargeable LIR2032 or disable the charging circuit (remove the
diode/resistor in the charge path) before fitting a CR2032.
A dead battery is harmless: the clock reports "invalid" and is rewritten from the G3X time.

## RS-232 to the G3X

Three wires, crossed:

| USB-RS232 adapter (DB9, DTE) | G3X |
|---|---|
| pin 3 TXD  → | RS-232 IN of a GDU channel set to **"Aviation In"** |
| pin 2 RXD  ← | RS-232 OUT of the same channel, set to **"Aviation In/NMEA & VHF Out"** (optional: time, start-up position, altitude) |
| pin 5 GND | signal ground |

The pin numbers on the G3X side depend on the unit and the installation; take them from the
installation manual and the aircraft wiring. Default 9600 baud, 8N1. Use `/dev/serial/by-id/…` in
the configuration so the name survives unplugging.

The G3X has no NMEA input option; "Aviation In" (9600 baud) is the RS-232 input for an external
navigator's position (installation manual 190-01115-01, §31.4.21).

**GPIO UART alternative** (`nmea.device = "/dev/serial0"`): needs a MAX3232-type level
shifter; enable it in `config.txt` (see `deploy/boot/config.txt.vornav`) and remove the serial console
from `cmdline.txt`. The USB adapter is the default because the UART may be wanted for other purposes.

## Antenna

VOR is 108–117.95 MHz, horizontally polarised, amplitude-modulated.

* **Bench / ground test:** a dipole (two 66 cm elements, horizontal) or the telescopic dipole from the dongle kit works within line of sight of a VOR.
* **In the aircraft:** a dedicated VOR antenna, or a splitter on the existing nav antenna. A splitter must keep the isolation the avionics need and must not load the installed receiver — this is an installation decision for you and your maintenance organisation, not something this project can specify.

## Power

Pi 3B+ + RTL-SDR + serial adapter + DS3231: roughly 0.5–0.9 A at 5 V. Use a supply rated for at least
2.5 A, short thick cables (voltage drop causes under-voltage warnings) and a filter/regulator suited
to the aircraft bus. The dashboard shows `get_throttled` (under-voltage and throttling flags) so a
marginal supply is visible during the ground test.

## RF notes

* The RTL-SDR has 8-bit ADC: set the gain so the dashboard's *clipping* stays at 0 % and the level is around −30…−20 dBFS with the antenna connected. Strong local FM or VHF-comm transmitters cause clipping and intermodulation: lower the gain first, add a filter second.
* The dongle drifts with temperature: the V3's TCXO (1 ppm) makes this negligible for VOR (the carrier is tracked in software, ±3 kHz search).
* Keep the dongle on a USB extension away from the Pi; the Pi's switching noise is audible as spurs.
