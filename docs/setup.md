# Initial setup procedure

From an empty SD card to a flight-ready appliance. Do the steps in order; each has a check that
tells you whether to continue. Parts you only do once are marked **(once)**.

> VOR-Fix is a **supplemental, experimental** source. It is not certified and must never be the only
> means of navigation. A VOR fix is typically good to 1–3 NM, worse far from the stations. Test on the
> ground and in the air against the G3X's own GPS (the dashboard shows the difference) before relying on it.

## 0. Prerequisites

### Hardware (details and wiring: `docs/hardware.md`)

* Raspberry Pi 3B+, 16–32 GB high-endurance microSD, ≥ 2.5 A 5 V supply
* RTL-SDR Blog V3 with a VHF antenna (dipole for the ground test)
* USB ⇄ RS-232 adapter with real RS-232 levels (FTDI based) and the cable to the G3X serial port
* DS3231 RTC module on the I²C pins (3.3 V), with a suitable battery
* A PC (Windows/macOS/Linux) with Python ≥ 3.11 and git, a microSD card reader, and network access to the Pi (Ethernet cable, or Wi-Fi)
* An OpenAIP account (free) to download the navaid data

### Software

* Raspberry Pi OS **Lite, 64-bit** (Trixie or Bookworm), written with Raspberry Pi Imager
* Everything else is installed by `deploy/scripts/provision.sh`: Python 3 + venv, `librtlsdr`/`rtl-sdr`, `i2c-tools`, `util-linux` (hwclock), and the Python packages (`numpy`, `scipy`, `pyzmq`, `msgpack`, `pyproj`, `pyserial`, `pyrtlsdr`, `starlette`, `uvicorn`).
* Internet access on the Pi during steps 2–3 only.

### Documents to have at hand

* The **G3X/G3X Touch installation manual** (Garmin 190-01115-01), §31.4.21 *RS-232 Configuration Page* (GDU 4XX) or Appendix H (GDU 37X).
* The **AIP ENR 4.1** of the countries you fly in, for the station declinations (`docs/navdata.md`).

## 1. Navigation data (on the PC) **(once, then every AIRAC cycle)**

```
git clone https://github.com/yo2llq/vornav && cd vornav
python -m venv .venv && . .venv/bin/activate && pip install .
vornav-build-navdb --openaip <your OpenAIP navaid exports> --declination-overrides dec.csv --out navdb.sqlite
```

Read the report (`docs/navdata.md`): station counts, the raw type codes, stations without magnetic
variation, the declination overrides applied. ✔ *Check:* the number of VOR stations is plausible for your
countries and matches the AIP; include the neighbouring countries.

## 2. Flash and first boot **(once)**

1. Raspberry Pi Imager → *Raspberry Pi OS Lite (64-bit)*. In the settings: hostname `vornav`, a user and password, **enable SSH**, set the locale/time zone, and your Wi-Fi if you will install over Wi-Fi.
2. Boot the Pi with the dongle, USB-RS232 adapter and DS3231 **disconnected** for now (they can be added after the first boot; the DS3231 needs a reboot anyway).
3. `ssh <user>@vornav.local`, then `sudo apt update && sudo apt full-upgrade -y && sudo reboot`.

## 3. Install VOR-Fix **(once)**

```
sudo apt install -y git
git clone https://github.com/yo2llq/vornav && cd vornav
sudo deploy/scripts/provision.sh
sudo reboot
```

`provision.sh` installs the packages, creates the `vornav` service user, builds the Python
environment in `/opt/vornav`, installs the configuration (`/etc/vornav/vornav.toml`), the systemd
units, the udev rules (RTL-SDR and RTC access), blacklists the kernel's DVB-T driver, makes the
journal volatile, enables the hardware watchdog, removes `fake-hwclock`/NTP, and adds the DS3231
overlay to `config.txt`.

## 4. Connect the hardware

1. Power off. Wire the DS3231 (`docs/hardware.md`), plug in the RTL-SDR (on a short extension, away from the Pi) and the USB-RS232 adapter.
2. Power on and run the self-check:

```
vornav-doctor --bench
```

✔ *Check:* no `FAIL`. `WARN` for the RTC is fine until step 7. The `--bench` line must show a
real-time margin of at least **2×**. If it is lower, set `[demod] workers = 2` and/or reduce the
sample rate (`docs/architecture.md`); re-run. (The margin was measured on a PC, not on the Pi 3B+:
this is the first real measurement.)

3. **Serial loopback test.** Put a jumper between pins 2 and 3 of the DB9 on the adapter, then

```
python3 -c "import serial; s=serial.Serial('/dev/ttyUSB0',9600,timeout=1); s.write(b'hello'); print(s.read(5))"
```

   It must print `b'hello'`. Remove the jumper. Note the stable device name: `ls /dev/serial/by-id/`.

## 5. Configure **(once)**

```
sudo nano /etc/vornav/vornav.toml
vornav-check-config /etc/vornav/vornav.toml
```

Set at least:

| Key | Value |
|---|---|
| `[nmea] device` | `/dev/serial/by-id/usb-FTDI_…` from step 4 |
| `[nmea] format` | `aviation` (default) for the G3X |
| `[aux] enabled` | `true` if the G3X's RS-232 **OUT** is wired to the adapter's RXD (time, start-up position, altitude) |
| `[nav] initial_lat/lon` | optional: where you usually start (otherwise the first fix takes a full frequency scan) |
| `[sdr] gain_db` | leave at 28 until the ground test |

Install the navigation database from the PC:

```
scp navdb.sqlite <user>@vornav.local:/tmp/
ssh <user>@vornav.local sudo install-navdb.sh /tmp/navdb.sqlite
```

## 6. Network for the dashboard **(once)**

The dashboard listens on port 8080. Default: the Pi is a Wi-Fi access point, so a phone or tablet in the cockpit can open it.

```
sudo setup-wifi-ap.sh "VOR-Fix" "<password of at least 8 characters>"
```

Join that network and open **http://192.168.4.1:8080**. (Alternatives: Ethernet, or the Pi joining
your Wi-Fi — a change in network choice only touches this step.) The dashboard is read-only and has no
login: the Wi-Fi password is its protection.

## 7. Start the services and check them

```
sudo vornav-units enable --now
systemctl status 'vornav-*' --no-pager
```

Open the dashboard. ✔ *Check:*

| Where | Expect |
|---|---|
| Modules table | every module `ok` with a heartbeat of ~1 s |
| SDR card | state `idle`/`reading`, clipping 0 %, level about −30…−20 dBFS with the antenna connected |
| System card | no under-voltage, temperature < 75 °C |
| Time card | with the G3X connected: *G3X time valid*, then *RTC last written*; without it: the RTC valid, or *unverified* |

## 8. Ground test and calibration **(once)**

Go outside, at a spot with line of sight to at least two VOR stations, ideally ≥ 20 NM from each, and
with a known position (use the G3X or a phone GPS).

1. **Reception:** `sudo vornav-measure --freq 113.50` (the frequency of a station in range) prints the raw radial, the scatter, C/N and the decoded Morse ident. Check that the ident is the expected station. Stop the services first (`sudo systemctl stop 'vornav-*'`), because the dongle can only be used by one program.
2. **Bearing calibration** — two measurements at *different* radials (≥ 60° apart, e.g. two stations or two spots):

   ```
   sudo vornav-measure --freq 113.50 --ident ALF --at 45.6000,21.9000
   ```

   It prints the expected radial from the database for your position and the difference.
   Both differences ≈ 0 (< 3°): nothing to do. Both equal (say +4°): set `[demod] cal_offset_deg = -4`.
   Differences with opposite signs that follow the mirrored radial: `bearing_sign = -1`. A **VOT** (VOR test facility) transmits a fixed
   radial (usually 0° or 180°): `sudo vornav-measure --freq 108.20 --expect-radial 0`.
   A difference of roughly twice the station's magnetic variation suggests a sign error in the navigation data — see `docs/navdata.md`.
3. Restart the services and watch the dashboard fix: it should land within 1–3 NM of the G3X position (the card *G3X input* shows the difference).
4. **Gain:** raise `gain_db` until the weakest wanted carrier is clearly above the noise, lower it if the clipping indicator is not zero.

## 9. Connect to the G3X and test on the ground

1. Wire the adapter to a free GDU RS-232 channel (`docs/hardware.md`). In G3X configuration mode, RS-232 Configuration Page, set that channel to **"Aviation In"** — or **"Aviation In/NMEA & VHF Out"** if you also wired the G3X's TX back to VOR-Fix for time and position (`[aux] enabled = true`). The page shows a green check next to a channel that receives valid data.
   On the Main Configuration page, highlight the *GPS1/GPS2* fields: they show which RS-232 input the G3X uses as external navigator.
2. The G3X uses an external navigator's position only as a **backup**, when its own GPS has no position (manual §2.5.1). To see the VOR-Fix position in use, disconnect the G3X's GPS antenna on the ground (or follow the manual's procedure for selecting the external GPS source) and check the map position. Then unplug the VOR-Fix antenna: the G3X must drop the position (NAV flag) within a few seconds — the fail-safe path matters as much as the working one.
   **Not yet verified:** whether the G3X accepts "Aviation In" position *without* the ARINC 429 "Garmin GPS" labels that a real navigator also sends. If it does not, this step shows it; tell me what the G3X displays.
3. Watch the dashboard *Serial output* card: `valid` with the last frame; unplug the antenna and see it go to *no fix* after `stale_s` (5 s).

Do not rely on the output until step 9.2 passed.

## 10. Flight test

With a safety pilot and the G3X's own GPS as the reference. Fly legs towards and away from stations,
at several altitudes; record (screenshots, notes) the *VOR − GPS* difference, fix availability, the
number of stations, and any clipping. Typical: 1–3 NM, worse near the edge of reception, over
mountains, and within ~10 NM of a station (cone of confusion).

Also download the *in-flight declination* file from the dashboard after the flight and rebuild the
database with it (`docs/navdata.md`, *Workflow*).

## 11. Appliance mode **(once, after everything works)**

```
sudo appliance-mode.sh enable
sudo reboot
sudo appliance-mode.sh status          # must say APPLIANCE
```

✔ *Check:* after the reboot the dashboard works within about a minute; `touch /testfile` fails ("Read-only file system" or
the change is gone after another reboot); the dashboard's *System* card says the root filesystem is `overlay`.
**Power-cycle test:** cut the power five times at random moments, including during start-up; the system must come
back every time. To change anything later: `sudo appliance-mode.sh disable`, reboot, edit, test, enable again.

## 12. Preflight checklist (every flight)

* Dashboard shows *All systems OK* (or only the info items you understand).
* SDR clipping 0 %, ≥ 3 stations tracked, solver status *ok*.
* Serial output `valid` (not *suspended*); time card shows the source (G3X/RTC) and *trusted*.
* Navigation data date (dashboard footer) is current.
* Remember the failure mode: no fix → the G3X must show its GPS-lost indication, never a frozen position.

## Troubleshooting

| Symptom | Likely cause / action |
|---|---|
| `vornav-doctor`: *RTL-SDR dongles 0 found* | cable/power; `lsusb` must list `0bda:2838`; `dvb_usb_rtl28xxu` loaded → reboot after `provision.sh`, or `sudo modprobe -r dvb_usb_rtl28xxu` |
| SDR card: `error: usb_claim_interface` | another program holds the dongle (`vornav-measure`, `rtl_test`): stop it |
| No radials, SNR low | antenna, cable, gain too low; the station is beyond the horizon; check `vornav-measure` |
| Clipping > 1 % | lower `gain_db`; strong FM broadcast → FM band-stop filter (hardware decision) |
| Dashboard: *position: need 2 usable stations* | one station only, or a station without magnetic variation (database report), or stations in the cone of confusion |
| *ambiguous: several station assignments fit equally well* | co-channel stations: wait for the Morse ident (takes a few cycles) or give `initial_lat/lon` / connect the G3X position |
| Fix jumps by several NM | a radial is wrong: check bearing calibration, the database variation sign |
| Margin < 2× in `vornav-doctor --bench` | `[demod] workers = 2`, or `sample_rate = 960000` |
| Serial output *suspended* | the clock is not verified: connect the G3X NMEA (RX line) or fix the DS3231; nothing is sent meanwhile, by design |
| Serial output `no link` / transmitting NO | wrong device; adapter unplugged (it reconnects by itself); permissions (user `vornav` must be in `dialout`) |
| Time card: *free-running* | no G3X time and no valid RTC: connect the G3X RX line, check the DS3231 wiring (`i2cdetect -y 1` shows `68` or `UU`) and battery |
| G3X does not use the position | its own GPS still has a position (backup only); channel not set to "Aviation In"; see *Open items*, item 1 |
| Everything fine but lost after reboot | you are in appliance mode: make changes in development mode |

## Open items (checks that need your aircraft)

1. **G3X acceptance of "Aviation In" without ARINC 429.** The manual's examples for external navigators pair the "Aviation In" RS-232 stream with ARINC 429 GPS labels. Whether the G3X takes the position from "Aviation In" alone is verified in step 9.2.
2. **Port sharing.** With the G3X's NMEA wired back, the channel must be "Aviation In/NMEA & VHF Out" (one channel, both directions). The VHF tuning data on the same line is ignored by VOR-Fix.
3. **Station declinations** from the AIP for the stations you use (`docs/navdata.md`).
4. **Pi 3B+ speed.** Measured only on a PC; `vornav-doctor --bench` on the Pi gives the first real number.
5. **Ground speed/track** from successive fixes is implemented but off (`solver.publish_motion`); it is indicative only.
6. **Appliance commands** (`raspi-config nonint …`) and the systemd units were written from documentation and could not be run in the development environment; step 11 verifies them.
