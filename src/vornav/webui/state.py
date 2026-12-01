"""Dashboard state: the latest message of every kind, module health and system vitals."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import threading
import time
from typing import Any, Optional

from ..common.config import Config
from ..common.dcutil import to_dict
from ..common.messages import (T_AUX_STATE, T_CAP_STATUS, T_DECL_CAL, T_FIX, T_HEARTBEAT, T_NMEA_STATUS, T_RADIAL, T_REJECT,
                               T_SPECTRUM, T_TIME_STATUS, T_TUNE_PLAN, T_VOR_SET)

# modules without which no position can be produced
CRITICAL_PREFIXES = ("sdr_capture", "vor_demod", "navdb", "aggregator", "solver", "nmea_out", "tuner")
OPTIONAL = ("aux_in", "timekeeper")
LEVELS = {"ok": 0, "info": 0, "warn": 1, "err": 2}


def system_vitals() -> dict:
    """Raspberry Pi vitals; every item is optional so this also runs on a development PC."""
    v: dict[str, Any] = {"hostname": socket.gethostname()}
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as fh:
            v["cpu_temp_c"] = int(fh.read()) / 1000.0
    except (OSError, ValueError):
        pass
    try:
        v["load"] = list(os.getloadavg())
        v["cpus"] = os.cpu_count()
    except OSError:
        pass
    try:
        mem = {}
        with open("/proc/meminfo") as fh:
            for ln in fh:
                k, _, rest = ln.partition(":")
                mem[k] = int(rest.split()[0])
        v["mem_used_pct"] = 100.0 * (1 - mem["MemAvailable"] / mem["MemTotal"])
    except (OSError, KeyError, ValueError, IndexError):
        pass
    try:
        with open("/proc/uptime") as fh:
            v["uptime_s"] = float(fh.read().split()[0])
    except (OSError, ValueError):
        pass
    try:
        root = ""
        with open("/proc/mounts") as fh:
            for ln in fh:
                p = ln.split()
                if len(p) >= 4 and p[1] == "/":
                    root = f"{p[2]} ({'ro' if 'ro' in p[3].split(',') else 'rw'})"
        v["rootfs"] = root
        v["rootfs_overlay"] = root.startswith("overlay")
    except OSError:
        pass
    try:
        du = shutil.disk_usage("/")
        v["root_used_pct"] = 100.0 * du.used / du.total
    except OSError:
        pass
    if shutil.which("vcgencmd"):
        try:
            out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=2).stdout
            v["throttled"] = int(out.strip().split("=")[1], 16)
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            pass
    return v


class State:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.hb: dict[str, dict] = {}
        self.cap: dict[str, dict] = {}
        self.spec: dict[str, dict] = {}
        self.radials: dict[int, dict] = {}
        self.rejects: dict[int, dict] = {}
        self.latest: dict[str, Optional[dict]] = {"plan": None, "set": None, "fix": None, "nmea": None, "aux": None, "time": None, "decl": None}
        self.vitals: dict = {}
        self.vitals_t = 0.0
        self.t0 = time.time()
        self.fix_history: list = []
        self.decl_msg = None

    # ------------------------------------------------------------ ingest
    def update(self, topic: str, msg: Any, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        d = to_dict(msg)
        d["_rx"] = now
        with self.lock:
            if topic == T_HEARTBEAT:
                self.hb[msg.name] = d
            elif topic == T_CAP_STATUS:
                self.cap[msg.dongle] = d
            elif topic == T_SPECTRUM:
                self.spec[msg.dongle] = d
            elif topic == T_RADIAL:
                self.radials[msg.freq_khz] = d
                self.rejects.pop(msg.freq_khz, None)
            elif topic == T_REJECT:
                self.rejects[msg.freq_khz] = d
            elif topic == T_TUNE_PLAN:
                self.latest["plan"] = d
            elif topic == T_VOR_SET:
                self.latest["set"] = d
            elif topic == T_FIX:
                self.latest["fix"] = d
                if msg.status != "none":
                    self.fix_history.append((now, msg.lat, msg.lon))
                    self.fix_history = self.fix_history[-120:]
            elif topic == T_NMEA_STATUS:
                self.latest["nmea"] = d
            elif topic == T_AUX_STATE:
                self.latest["aux"] = d
            elif topic == T_TIME_STATUS:
                self.latest["time"] = d
            elif topic == T_DECL_CAL:
                self.latest["decl"] = d
                self.decl_msg = msg

    # ------------------------------------------------------------ output
    def modules(self, now: float) -> list[dict]:
        hb_s = max(self.cfg.general.heartbeat_s, 0.2)
        out = []
        for name in self.cfg.publisher_names():
            h = self.hb.get(name)
            critical = name.startswith(CRITICAL_PREFIXES)
            if h is None:
                out.append({"name": name, "state": "missing", "critical": critical, "age_s": None})
                continue
            age = now - h["_rx"]
            state = "down" if age > max(5 * hb_s, 5.0) else h["status"]
            out.append({"name": name, "state": state, "critical": critical, "age_s": age, "uptime_s": h["uptime_s"],
                        "pid": h["pid"], "version": h["version"], "info": h["info"]})
        return out

    def health(self, mods: list[dict], now: float) -> list[dict]:
        items: list[dict] = []

        def add(level: str, what: str, text: str):
            items.append({"level": level, "what": what, "text": text})

        for m in mods:
            opt = m["name"] in OPTIONAL
            if m["state"] in ("missing", "down"):
                if m["state"] == "missing" and opt:
                    continue
                add("warn" if opt else "err", m["name"], "not running" if m["state"] == "down" else "no heartbeat yet")
            elif m["state"] in ("degraded", "error"):
                add("warn" if m["state"] == "degraded" else "err", m["name"], m["state"])
        fx = self.latest["fix"]
        if fx is None or now - fx["_rx"] > 5:
            add("warn", "position", "no position solutions")
        elif fx["status"] == "none":
            add("warn", "position", fx["reason"] or "no fix")
        elif fx["status"] == "degraded":
            add("info", "position", fx["reason"] or "degraded fix")
        nm = self.latest["nmea"]
        if self.cfg.nmea.enabled:
            if nm is None or now - nm["_rx"] > 5:
                add("err", "nmea", "no status from the output module")
            elif nm["state"] == "suspended":
                add("warn", "output", "serial output suspended: the clock is not verified by the G3X or the RTC "
                    "(position and time are shown here only)")
            elif not nm["tx_ok"]:
                add("err", "nmea", f"cannot write to {nm['port']}: {nm['error']}")
            elif nm["state"] == "nofix":
                add("info", "nmea", "sending 'no fix' to the avionics")
        ts = self.latest["time"]
        if self.cfg.timekeeper.enabled:
            if ts is None or now - ts["_rx"] > 5:
                add("warn", "time", "no clock status")
            elif not ts["trusted"]:
                add("warn", "time", "clock not verified by the G3X or the RTC (" + (ts["note"] or "free-running") + ")")
            elif ts["note"]:
                add("info", "time", ts["note"])
        v = self.vitals
        if v.get("cpu_temp_c", 0) > 80:
            add("warn", "system", f"CPU {v['cpu_temp_c']:.0f} °C")
        if v.get("throttled", 0) & 0x5:
            add("warn", "system", "under-voltage or throttling: check the power supply")
        if v.get("rootfs") is not None and not v.get("rootfs_overlay") and "(ro)" not in v.get("rootfs", ""):
            add("info", "system", "root filesystem is writable (not in appliance mode)")
        return items

    def snapshot(self, now: Optional[float] = None) -> dict:
        now = time.time() if now is None else now
        if now - self.vitals_t > 2.0:
            self.vitals_t = now
            self.vitals = system_vitals()
        with self.lock:
            mods = self.modules(now)
            health = self.health(mods, now)
            level = max((LEVELS[h["level"]] for h in health), default=0)
            nav_meta = (self.hb.get("navdb", {}).get("info", {}) or {}).get("meta", {})
            radials = []
            for f, r in sorted(self.radials.items()):
                radials.append({**r, "age_s": now - r["t_utc"]})
            return {
                "t": now,
                "overall": ["ok", "warn", "err"][level],
                "health": health,
                "modules": mods,
                "radials": radials,
                "rejects": [dict(r, age_s=now - r["_rx"]) for r in self.rejects.values()],
                "dongles": list(self.cap.values()),
                "plan": self.latest["plan"],
                "set": self.latest["set"],
                "fix": self.latest["fix"],
                "fix_age_s": (now - self.latest["fix"]["_rx"]) if self.latest["fix"] else None,
                "nmea": self.latest["nmea"],
                "aux": self.latest["aux"],
                "time": self.latest["time"],
                "decl": self.latest["decl"],
                "track": [(t, la, lo) for t, la, lo in self.fix_history[-60:]],
                "system": self.vitals,
                "navdata": nav_meta,
                "uptime_s": now - self.t0,
                "config": {"nmea_device": self.cfg.nmea.device, "baud": self.cfg.nmea.baud,
                           "sample_rate": self.cfg.sdr.sample_rate, "dongles": [d.name for d in self.cfg.sdr.dongles]},
            }

    def spectrum(self) -> dict:
        with self.lock:
            return {k: v for k, v in self.spec.items()}
