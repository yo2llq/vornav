"""`python -m vornav.aux_in`: read the G3X's own NMEA output (time, position, altitude).

The G3X is an optional source: used for the clock, for the first position estimate
(candidate stations and ambiguity resolution), and for the dashboard's comparison with VOR."""

from __future__ import annotations

import time
from typing import Any, Optional

from ..common.config import Config
from ..common.messages import T_AUX_STATE, T_AUX_TIME, AuxState, AuxTime
from ..common.serialio import Port
from ..common.service import Service, run_module
from .parse import Gps, parse


class AuxIn(Service):
    poll_ms = 20

    def __init__(self, cfg: Config, ctx=None, port: Optional[Port] = None):
        super().__init__("aux_in", cfg, ctx=ctx)
        a = cfg.aux
        dev = a.device or cfg.nmea.device
        baud = a.baud or cfg.nmea.baud
        self.port = port or Port(dev, baud)
        self.buf = bytearray()
        self.ok = 0
        self.bad = 0
        self.state = AuxState(t_utc=0.0)
        self.pos_t = 0.0
        self.min_year = cfg.timekeeper.min_valid_year
        self.last_pub = 0.0

    def on_tick(self, now: float) -> None:
        data = self.port.read()
        t_rx = time.time()
        if data:
            self.buf += data
            if len(self.buf) > 8192:
                del self.buf[:-512]  # garbage with no line ends: keep only the tail
        while True:
            i = self.buf.find(b"\n")
            if i < 0:
                break
            raw = bytes(self.buf[: i + 1])
            del self.buf[: i + 1]
            self.handle(raw.decode("ascii", "replace"), t_rx, len(raw))
        if self.state.gps_valid and now - self.pos_t > self.cfg.aux.stale_s:
            self.state.gps_valid = False
        if now - self.last_pub >= 1.0:
            self.last_pub = now
            self.state.t_utc = now
            self.state.sentences_ok, self.state.sentences_bad = self.ok, self.bad
            self.publish(T_AUX_STATE, self.state)

    def handle(self, line: str, t_rx: float, nbytes: int) -> None:
        if not line.strip().startswith("$"):
            return
        g = parse(line, self.cfg.nmea.fix_quality, self.cfg.nmea.mode_indicator)
        if g is None:
            if "*" in line and not line.startswith("$P"):
                self.bad += 1
            return
        self.ok += 1
        now = time.time()
        if g.kind == "RMC":
            if g.valid and g.utc is not None and time.gmtime(g.utc).tm_year >= self.min_year:
                # arrival of the last byte minus transmission time ~ start of the sentence
                t_start = t_rx - nbytes * 10.0 / max(self.port.baud, 1)
                self.publish(T_AUX_TIME, AuxTime(t_utc=t_start, gps_utc=g.utc, valid=True))
                self.state.gps_utc = g.utc
                self.state.lat, self.state.lon = g.lat, g.lon
                self.state.gs_kt, self.state.trk_deg = g.gs_kt, g.trk_deg
                self.state.gps_valid = True
                self.pos_t = now
            else:
                self.state.gps_valid = False
        elif g.kind == "GGA":
            if g.valid:
                self.state.alt_m = g.alt_m
        # ZDA alone carries no validity flag, so it is not used as a time source

    def on_stop(self) -> None:
        self.port.close()

    def info(self) -> dict:
        return {"ok": self.ok, "bad": self.bad, "gps_valid": self.state.gps_valid,
                "port": self.port.device, "port_open": self.port.is_open, "error": self.port.error}


def main() -> None:
    run_module(lambda cfg, args: AuxIn(cfg), "G3X NMEA input")


if __name__ == "__main__":
    main()
