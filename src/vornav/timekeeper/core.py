"""Clock policy (pure logic, driven by a backend and timestamps so it is testable).

The Raspberry Pi software clock is the primary clock.

1. G3X time (RMC "A") is the best reference.  The median offset of the last few sentences
   steps the software clock when it is further off than ``step_threshold_s`` and the verified
   clock is written to the DS3231 periodically.
2. Without a G3X the DS3231 is compared with the software clock periodically and corrects it.
3. With neither, the software clock free-runs and is reported as *untrusted*.

"Trusted" means verified by the G3X or the RTC within ``trust_hold_s``.
"""

from __future__ import annotations

import logging
import statistics
import time
from collections import deque
from typing import Optional

from ..common.config import TimeCfg
from ..common.messages import AuxTime, TimeStatus

log = logging.getLogger("timekeeper")
MIN_SAMPLES = 3
RTC_QUANT_S = 1.5  # the RTC counts whole seconds: do not "correct" below this


class Timekeeper:
    def __init__(self, cfg: TimeCfg, backend):
        self.cfg = cfg
        self.b = backend
        self.offsets: deque = deque(maxlen=5)  # recent G3X - system offsets
        self.drift_pts: deque = deque(maxlen=400)  # (mono, offset) for drift estimation
        self.last_g3x_mono: Optional[float] = None
        self.verified_mono: Optional[float] = None
        self.verified_by = "system"
        self.last_sync_utc: Optional[float] = None
        self.last_rtc_write_mono: Optional[float] = None
        self.last_rtc_write_utc: Optional[float] = None
        self.last_rtc_check = -1e9
        self.rtc_offset: Optional[float] = None
        self.rtc_ok = False
        self.steps = 0
        self.note = ""
        self.g3x_offset: Optional[float] = None

    # ------------------------------------------------------------- inputs
    def on_g3x(self, m: AuxTime) -> None:
        if not (self.cfg.use_g3x_time and m.valid):
            return
        if time.gmtime(m.gps_utc).tm_year < self.cfg.min_valid_year:
            return
        age = self.b.now() - m.t_utc
        if age > self.cfg.g3x_max_age_s or age < -1.0:
            return  # sentence is old (queued) or from before a clock step
        off = m.gps_utc - m.t_utc
        self.offsets.append(off)
        self.last_g3x_mono = self.b.mono()
        self.drift_pts.append((self.b.mono(), off))
        if len(self.offsets) < MIN_SAMPLES:
            return
        med = statistics.median(self.offsets)
        self.g3x_offset = med
        spread = max(self.offsets) - min(self.offsets)
        if abs(med) > self.cfg.step_threshold_s and spread < 0.5 * max(abs(med), 1.0):
            self._step(med, "g3x")
        elif abs(med) <= self.cfg.step_threshold_s:
            self._verified("g3x")

    # ------------------------------------------------------------ helpers
    def _verified(self, who: str) -> None:
        self.verified_mono = self.b.mono()
        self.verified_by = who
        self.last_sync_utc = self.b.now()
        self.note = ""

    def _step(self, delta: float, who: str) -> None:
        try:
            self.b.set_time(self.b.now() + delta)
        except (PermissionError, OSError) as exc:
            self.note = f"cannot set the system clock: {exc}"
            log.error(self.note)
            return
        log.warning("system clock stepped by %+.3f s (%s)", delta, who)
        self.steps += 1
        self.offsets.clear()
        self.drift_pts.clear()
        self.g3x_offset = None
        self._verified(who)
        if who == "g3x":
            self.last_rtc_write_mono = None  # write the RTC right away

    def g3x_ok(self) -> bool:
        return self.last_g3x_mono is not None and self.b.mono() - self.last_g3x_mono < self.cfg.g3x_max_age_s

    def drift_ppm(self) -> Optional[float]:
        pts = list(self.drift_pts)
        if len(pts) < 20 or pts[-1][0] - pts[0][0] < 120.0:
            return None
        t = [p[0] for p in pts]
        o = [p[1] for p in pts]
        tb, ob = sum(t) / len(t), sum(o) / len(o)
        den = sum((x - tb) ** 2 for x in t)
        if den <= 0:
            return None
        # G3X - system grows when the system clock runs slow
        return 1e6 * sum((x - tb) * (y - ob) for x, y in zip(t, o)) / den

    # ---------------------------------------------------------------- tick
    def tick(self) -> TimeStatus:
        now_m = self.b.mono()
        present = self.cfg.use_rtc and self.b.rtc_present()
        g3x_ok = self.g3x_ok()
        verified_by_g3x_recently = (self.verified_by == "g3x" and self.verified_mono is not None
                                    and now_m - self.verified_mono < self.cfg.trust_hold_s)

        if present and now_m - self.last_rtc_check >= self.cfg.rtc_check_interval_s:
            self.last_rtc_check = now_m
            r = self.b.rtc_read()
            valid = r is not None and time.gmtime(r).tm_year >= self.cfg.min_valid_year
            self.rtc_ok = valid
            self.rtc_offset = (r - self.b.now()) if valid else None
            if valid and not g3x_ok and not verified_by_g3x_recently and abs(self.rtc_offset) > max(self.cfg.step_threshold_s, RTC_QUANT_S):
                self._step(self.rtc_offset, "rtc")
            elif valid and not g3x_ok and not verified_by_g3x_recently:
                self._verified("rtc")
            elif not valid:
                self.note = "RTC not set or battery empty: it will be written from a verified clock"

        # calibrate the RTC from a G3X-verified clock
        if present and g3x_ok and self.verified_by == "g3x" and abs(self.g3x_offset or 0.0) <= self.cfg.step_threshold_s:
            due = (self.last_rtc_write_mono is None or now_m - self.last_rtc_write_mono >= self.cfg.rtc_write_interval_s
                   or not self.rtc_ok)
            if due and self.b.rtc_write():
                self.last_rtc_write_mono = now_m
                self.last_rtc_write_utc = self.b.now()
                self.rtc_ok = True
                self.last_rtc_check = now_m
                self.rtc_offset = 0.0
                self.note = ""

        age = (now_m - self.verified_mono) if self.verified_mono is not None else None
        trusted = age is not None and age < self.cfg.trust_hold_s
        if age is not None and not trusted:
            self.note = self.note or "clock not verified recently"
        if age is None and not self.note:
            self.note = "free-running software clock (no G3X time, no valid RTC)"
        return TimeStatus(
            t_utc=self.b.now(), trusted=trusted, source=self.verified_by if trusted else "system",
            rtc_ok=self.rtc_ok, rtc_present=present, rtc_offset_s=self.rtc_offset, g3x_ok=g3x_ok,
            g3x_offset_s=self.g3x_offset, verified_age_s=age, last_sync_utc=self.last_sync_utc,
            last_rtc_write_utc=self.last_rtc_write_utc, drift_ppm=self.drift_ppm(), steps=self.steps, note=self.note)
