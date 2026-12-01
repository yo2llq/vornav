"""`vornav-doctor`: check that a Raspberry Pi (or a development machine) is ready.

Every check prints PASS / WARN / FAIL with a hint; the exit status is 1 when anything FAILs."""

from __future__ import annotations

import argparse
import glob
import importlib
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Callable, Optional

from ..common.config import Config, load_config

RTL_IDS = {("0bda", "2838"), ("0bda", "2832")}


@dataclass
class Result:
    level: str  # PASS | WARN | FAIL | INFO
    name: str
    text: str


def check_python() -> list[Result]:
    out = []
    for mod, why, required in [("numpy", "", True), ("scipy", "", True), ("zmq", "pyzmq", True), ("msgpack", "", True),
                               ("pyproj", "", True), ("serial", "pyserial", True), ("starlette", "dashboard", True),
                               ("uvicorn", "dashboard", True), ("rtlsdr", "pyrtlsdr + librtlsdr (SDR hardware)", False)]:
        try:
            importlib.import_module(mod)
            out.append(Result("PASS", f"python module {mod}", ""))
        except Exception as exc:  # noqa: BLE001 - ImportError or a missing shared library
            out.append(Result("FAIL" if required else "WARN", f"python module {mod}", f"{type(exc).__name__}: {exc} {why}".strip()))
    return out


def usb_devices(sysfs: str = "/sys/bus/usb/devices") -> list[tuple[str, str]]:
    ids = []
    for d in glob.glob(os.path.join(sysfs, "*")):
        try:
            with open(os.path.join(d, "idVendor")) as a, open(os.path.join(d, "idProduct")) as b:
                ids.append((a.read().strip().lower(), b.read().strip().lower()))
        except OSError:
            continue
    return ids


def check_sdr(cfg: Config, sysfs: str = "/sys/bus/usb/devices", modules: str = "/proc/modules") -> list[Result]:
    want = sum(1 for d in cfg.sdr.dongles if d.source == "rtlsdr")
    if not want:
        return [Result("INFO", "SDR", "no rtlsdr dongle configured (simulation / file input)")]
    have = sum(1 for i in usb_devices(sysfs) if i in RTL_IDS)
    out = [Result("PASS" if have >= want else "FAIL", "RTL-SDR dongles", f"{have} found, {want} configured"
                  + ("" if have >= want else " - check the USB connection and `lsusb`"))]
    try:
        with open(modules) as fh:
            if any(ln.startswith("dvb_usb_rtl28xxu") for ln in fh):
                out.append(Result("FAIL", "DVB-T driver", "dvb_usb_rtl28xxu is loaded and claims the dongle: install deploy/modprobe/blacklist-rtl-dvb.conf and reboot"))
    except OSError:
        pass
    return out


def check_serial(label: str, device: str) -> Result:
    if not device:
        return Result("INFO", label, "not configured")
    real = os.path.realpath(device)
    if not os.path.exists(real):
        return Result("FAIL", label, f"{device} does not exist (adapter unplugged? see /dev/serial/by-id)")
    if not os.access(real, os.R_OK | os.W_OK):
        return Result("FAIL", label, f"{device}: no read/write permission for {os.getenv('USER') or 'this user'} (add the user to 'dialout')")
    return Result("PASS", label, f"{device} -> {real}")


def check_navdb(cfg: Config) -> list[Result]:
    p = cfg.nav.db_path
    if not os.path.exists(p):
        return [Result("FAIL", "navigation database", f"{p} missing: build one with vornav-build-navdb (docs/navdata.md)")]
    try:
        from ..navdb.store import NavDb

        db = NavDb(p)
        n, meta = db.count(), db.meta()
        db.close()
    except Exception as exc:  # noqa: BLE001
        return [Result("FAIL", "navigation database", f"cannot open {p}: {exc}")]
    out = [Result("PASS" if n > 0 else "FAIL", "navigation database", f"{n} stations, source: {meta.get('source', '?')}, built: {meta.get('built_utc', '?')}")]
    if "synthetic" in meta.get("license", ""):
        out.append(Result("WARN", "navigation database", "this is the fictional demo database: not for navigation"))
    return out


def check_time(cfg: Config) -> list[Result]:
    out = []
    yr = time.gmtime().tm_year
    out.append(Result("PASS" if yr >= cfg.timekeeper.min_valid_year else "WARN", "system clock",
                      time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
                      + ("" if yr >= cfg.timekeeper.min_valid_year else " (not set: the G3X or the RTC will set it)")))
    if cfg.timekeeper.use_rtc:
        p = os.path.join(cfg.timekeeper.rtc_sysfs, "since_epoch")
        if not os.path.exists(cfg.timekeeper.rtc_sysfs):
            out.append(Result("WARN", "RTC (DS3231)", "no /sys/class/rtc/rtc0: add dtoverlay=i2c-rtc,ds3231 to config.txt and check the wiring"))
        else:
            try:
                with open(p) as fh:
                    r = float(fh.read())
                out.append(Result("PASS", "RTC (DS3231)", f"reads {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(r))}, {r - time.time():+.0f} s from the system clock"))
            except (OSError, ValueError):
                out.append(Result("WARN", "RTC (DS3231)", "present but invalid (battery empty / never set): it will be written from the G3X time"))
    return out


def check_system() -> list[Result]:
    from ..webui.state import system_vitals

    v = system_vitals()
    out = []
    if "rootfs" in v:
        ok = v.get("rootfs_overlay") or "(ro)" in v["rootfs"]
        out.append(Result("PASS" if ok else "INFO", "root filesystem", f"{v['rootfs']}" + ("" if ok else " - writable (development mode); run deploy/scripts/appliance-mode.sh enable for flight")))
    if "cpu_temp_c" in v:
        out.append(Result("PASS" if v["cpu_temp_c"] < 75 else "WARN", "CPU temperature", f"{v['cpu_temp_c']:.0f} C"))
    if "throttled" in v:
        out.append(Result("PASS" if not v["throttled"] & 0x5 else "FAIL", "power supply", f"get_throttled = 0x{v['throttled']:x}" + ("" if not v["throttled"] & 0x5 else " (under-voltage/throttled: use a better 5 V supply)")))
    if shutil.which("systemctl") is None:
        out.append(Result("INFO", "systemd", "not available (development machine)"))
    return out


def check_bench() -> Result:
    from .bench import main as bench

    t0 = time.perf_counter()
    import io
    import contextlib

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        bench(["--fs", "1200000", "--channels", "4"])
    last = [ln for ln in buf.getvalue().splitlines() if ln.startswith("run")][-1]
    margin = float(last.rsplit("margin", 1)[1].strip().rstrip("x"))
    lvl = "PASS" if margin >= 2.0 else "WARN" if margin >= 1.2 else "FAIL"
    return Result(lvl, "demodulator speed", f"real-time margin {margin:.1f}x for 4 channels @ 1.2 MS/s (need >= 2; raise [demod].workers or lower the load)")


def run(cfg: Config, bench: bool = False) -> list[Result]:
    res = check_python()
    res += check_navdb(cfg)
    res += check_sdr(cfg)
    res.append(check_serial("NMEA output port", cfg.nmea.device if cfg.nmea.enabled else ""))
    if cfg.aux.enabled and cfg.aux.device:
        res.append(check_serial("G3X input port", cfg.aux.device))
    res += check_time(cfg)
    res += check_system()
    if bench:
        res.append(check_bench())
    return res


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default=None)
    ap.add_argument("--bench", action="store_true", help="also measure the demodulator speed (about 30 s on a Pi 3B+)")
    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL  configuration: {exc}")
        return 1
    results = run(cfg, args.bench)
    for r in results:
        print(f"{r.level:<5} {r.name}{': ' + r.text if r.text else ''}")
    bad = sum(r.level == "FAIL" for r in results)
    warn = sum(r.level == "WARN" for r in results)
    print(f"\n{bad} failure(s), {warn} warning(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
