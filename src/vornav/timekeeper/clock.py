"""Hardware access for the timekeeper: the system clock and the DS3231 RTC.

The kernel driver (rtc-ds1307, via ``dtoverlay=i2c-rtc,ds3231``) exposes the RTC under
/sys/class/rtc/rtc0.  When the DS3231's oscillator-stop flag is set (dead battery, first
use) the driver refuses to return a time, which this module reports as "not valid"."""

from __future__ import annotations

import logging
import os
import subprocess
import time
from typing import Optional

log = logging.getLogger("clock")


class SystemBackend:
    def __init__(self, sysfs: str = "/sys/class/rtc/rtc0", device: str = "/dev/rtc0"):
        self.sysfs = sysfs
        self.device = device

    def now(self) -> float:
        return time.time()

    def mono(self) -> float:
        return time.monotonic()

    def set_time(self, t: float) -> None:
        time.clock_settime(time.CLOCK_REALTIME, t)

    def rtc_present(self) -> bool:
        return os.path.exists(os.path.join(self.sysfs, "since_epoch"))

    def rtc_read(self) -> Optional[float]:
        """RTC time as epoch seconds (whole seconds), or None when absent or invalid."""
        try:
            with open(os.path.join(self.sysfs, "since_epoch")) as fh:
                return float(fh.read().strip())
        except (OSError, ValueError):
            return None

    def rtc_write(self) -> bool:
        """Copy the system clock to the RTC (hwclock sets it on the second edge)."""
        try:
            r = subprocess.run(["hwclock", "-f", self.device, "--systohc", "--utc", "--noadjfile"],
                               capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("hwclock failed: %s", exc)
            return False
        if r.returncode != 0:
            log.warning("hwclock --systohc: %s", r.stderr.strip())
        return r.returncode == 0


class FakeBackend:
    """In-memory clock and RTC for the tests (time only moves when told to)."""

    def __init__(self, sys_t: float = 1_800_000_000.0, rtc_t: Optional[float] = None, rtc_present: bool = True):
        self.t = sys_t
        self.m = 1000.0
        self.rtc_t = rtc_t  # None = present but invalid
        self.present = rtc_present
        self.sets: list[float] = []
        self.rtc_writes = 0
        self.can_set = True

    def advance(self, dt: float) -> None:
        self.t += dt
        self.m += dt
        if self.rtc_t is not None:
            self.rtc_t += dt

    def now(self) -> float:
        return self.t

    def mono(self) -> float:
        return self.m

    def set_time(self, t: float) -> None:
        if not self.can_set:
            raise PermissionError("no CAP_SYS_TIME")
        self.t = t
        self.sets.append(t)

    def rtc_present(self) -> bool:
        return self.present

    def rtc_read(self) -> Optional[float]:
        return float(int(self.rtc_t)) if (self.present and self.rtc_t is not None) else None

    def rtc_write(self) -> bool:
        if not self.present:
            return False
        self.rtc_t = float(int(self.t))
        self.rtc_writes += 1
        return True
