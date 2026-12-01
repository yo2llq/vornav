"""`python -m vornav.nmea_out`: send the position to the avionics on a serial port.

Format: Garmin "Aviation" (default, for a G3X RS-232 channel set to "Aviation In") or NMEA 0183.
While the clock is not verified by the G3X or the RTC (and ``require_trusted_time`` is set) nothing is
transmitted at all: the position and time are only shown on the dashboard."""

from __future__ import annotations

import math
import time
from collections import deque
from typing import Any, Optional

from ..common.config import Config
from ..common.messages import T_FIX, T_NMEA_STATUS, T_TIME_STATUS, Fix, NmeaStatus, TimeStatus
from ..common.serialio import Port
from ..common.service import Service, run_module
from . import aviation
from .sentences import Snapshot, Style, epoch


class NmeaOut(Service):
    poll_ms = 10

    def __init__(self, cfg: Config, ctx=None, port: Optional[Port] = None):
        super().__init__("nmea_out", cfg, sources=["solver"] + (["timekeeper"] if cfg.timekeeper.enabled else []),
                         topics=[T_FIX, T_TIME_STATUS], ctx=ctx)
        n = cfg.nmea
        self.n = n
        self.port = port or Port(n.device, n.baud)
        self.style = Style(n.talker, n.fix_quality, n.mode_indicator, n.unknown_motion)
        self.fix: Optional[Fix] = None
        self.fix_rx = 0.0  # local arrival time of the latest fix
        self.time_trusted = not cfg.timekeeper.enabled
        self.next_emit = 0.0
        self.sent = 0
        self.state = "nofix"
        self.reason = "waiting for the first fix"
        self.last: deque = deque(maxlen=6)
        self.tx_ok = False
        self.last_status = 0.0

    def on_message(self, topic: str, msg: Any, blob: Optional[bytes]) -> None:
        if isinstance(msg, Fix):
            self.fix = msg
            self.fix_rx = time.time()
        elif isinstance(msg, TimeStatus):
            self.time_trusted = msg.trusted

    def snapshot(self, utc: float, now: float) -> tuple[Optional[Snapshot], str, str]:
        """Decide what to send; returns (snapshot or None for "transmit nothing", state, reason)."""
        n = self.n
        if n.require_trusted_time and not self.time_trusted:
            return None, "suspended", "clock not verified by the G3X or the RTC: output suspended"
        f = self.fix
        if f is None:
            return Snapshot(utc, False), "nofix", "no fix received yet"
        if f.status == "none":
            return Snapshot(utc, False), "nofix", f.reason or "no fix"
        if now - self.fix_rx > n.stale_s:
            return Snapshot(utc, False), "nofix", f"fix is {now - self.fix_rx:.0f} s old"
        snap = Snapshot(utc, True, f.lat, f.lon, f.alt_m, f.hdop, f.n_used, f.gs_kt, f.trk_deg, f.sigma_major_m,
                        f.mag_var_deg)
        return snap, ("valid" if f.status == "ok" else "degraded"), f.reason

    def encode(self, snap: Snapshot) -> bytes:
        if self.n.format == "aviation":
            return aviation.frame(snap, snap.mag_var_deg)
        return b"".join(epoch(snap, self.style, self.n.sentences))

    def on_tick(self, now: float) -> None:
        if not self.n.enabled:
            return
        step = 1.0 / max(self.n.rate_hz, 0.1)
        if now < self.next_emit:
            return
        boundary = math.floor(now / step) * step  # epochs are aligned to the UTC second grid
        self.next_emit = boundary + step
        snap, self.state, self.reason = self.snapshot(round(boundary, 3), now)
        if snap is None:
            self.tx_ok = False
            self.port.ensure_open()  # keep reporting whether the link exists
            self.last.clear()
        else:
            data = self.encode(snap)
            self.tx_ok = self.port.write(data)
            if self.tx_ok:
                self.sent += 1
                self.last.clear()
                self.last.extend(ln.decode("ascii", "replace").replace("\x02", "<STX>").replace("\x03", "<ETX>")
                                 for ln in data.split(b"\r\n") if ln)
        self.publish_status(now)

    def publish_status(self, now: float) -> None:
        if now - self.last_status < 0.9:
            return
        self.last_status = now
        st = self.state if (self.tx_ok or self.state == "suspended") else "stopped"
        self.publish(T_NMEA_STATUS, NmeaStatus(
            t_utc=now, state=st, port=self.port.device, baud=self.port.baud, rate_hz=self.n.rate_hz,
            tx_ok=self.tx_ok, time_trusted=self.time_trusted, last_sentences=list(self.last),
            error=self.port.error or ("" if self.state in ("valid",) else self.reason), format=self.n.format))
        self.status = "ok" if (self.tx_ok or self.state == "suspended") else "degraded"

    def on_stop(self) -> None:
        self.port.close()

    def info(self) -> dict:
        return {"state": self.state, "format": self.n.format, "reason": self.reason, "sent": self.sent,
                "port_open": self.port.is_open}


def main() -> None:
    run_module(lambda cfg, args: NmeaOut(cfg), "NMEA GPS emulation output")


if __name__ == "__main__":
    main()
