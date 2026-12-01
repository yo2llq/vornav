"""`python -m vornav.timekeeper`: clock policy (software clock, G3X time, DS3231 RTC).

Needs CAP_SYS_TIME to step the clock and access to /dev/rtc0 (the systemd unit grants both)."""

from __future__ import annotations

from typing import Any, Optional

from ..common.config import Config
from ..common.messages import T_AUX_TIME, T_TIME_STATUS, AuxTime
from ..common.service import Service, run_module
from .clock import SystemBackend
from .core import Timekeeper


class TimekeeperService(Service):
    poll_ms = 100

    def __init__(self, cfg: Config, ctx=None, backend=None):
        super().__init__("timekeeper", cfg, sources=["aux_in"] if cfg.aux.enabled else [], topics=[T_AUX_TIME], ctx=ctx)
        tc = cfg.timekeeper
        self.core = Timekeeper(tc, backend or SystemBackend(tc.rtc_sysfs, tc.rtc_device))
        self.last = 0.0
        self.st = None

    def on_message(self, topic: str, msg: Any, blob: Optional[bytes]) -> None:
        if isinstance(msg, AuxTime):
            self.core.on_g3x(msg)

    def on_tick(self, now: float) -> None:
        if now - self.last < 1.0:
            return
        self.last = now
        self.st = self.core.tick()
        self.status = "ok" if not self.core.note.startswith("cannot") else "degraded"
        self.publish(T_TIME_STATUS, self.st)

    def info(self) -> dict:
        s = self.st
        return {} if s is None else {"trusted": s.trusted, "source": s.source, "steps": s.steps, "note": s.note}


def main() -> None:
    run_module(lambda cfg, args: TimekeeperService(cfg), "clock policy / RTC calibration")


if __name__ == "__main__":
    main()
