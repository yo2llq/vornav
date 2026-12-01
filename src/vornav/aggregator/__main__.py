"""`python -m vornav.aggregator`: merge radials from every demodulator into one set."""

from __future__ import annotations

import time
from typing import Any, Optional

from ..common.config import Config
from ..common.messages import T_AUX_STATE, T_FIX, T_RADIAL, T_VOR_SET, AuxState, Fix, RadialMeasurement
from ..common.service import Service, run_module
from ..navdb.client import NavDbClient
from .tracker import Tracker


class AggregatorService(Service):
    def __init__(self, cfg: Config, ctx=None):
        super().__init__("aggregator", cfg, sources=cfg.demod_names() + ["solver"] + (["aux_in"] if cfg.aux.enabled else []),
                         topics=[T_RADIAL, T_FIX, T_AUX_STATE], ctx=ctx)
        self.db = NavDbClient(self.ctx, cfg.general.run_dir)
        self.tracker = Tracker(self.db.by_freq, cfg.aggregator.max_age_s, cfg.nav.max_range_nm)
        self.fix_pos: Optional[tuple[float, float]] = None
        self.fix_t = 0.0
        self.aux_pos: Optional[tuple[float, float]] = None
        self.aux_t = 0.0
        self.next_pub = 0.0
        self.n_sets = 0

    def prior(self, now: float):
        if self.aux_pos and now - self.aux_t < 10.0:
            return self.aux_pos
        if self.fix_pos and now - self.fix_t < self.cfg.solver.prior_max_age_s:
            return self.fix_pos
        if self.cfg.nav.initial_lat is not None and self.cfg.nav.initial_lon is not None:
            return self.cfg.nav.initial_lat, self.cfg.nav.initial_lon
        return None

    def on_message(self, topic: str, msg: Any, blob: Optional[bytes]) -> None:
        if isinstance(msg, RadialMeasurement):
            self.tracker.add(msg)
        elif isinstance(msg, AuxState):
            if msg.gps_valid and msg.lat is not None:
                self.aux_pos, self.aux_t = (msg.lat, msg.lon), time.time()
            else:
                self.aux_pos = None
        elif isinstance(msg, Fix) and msg.status != "none" and msg.lat is not None:
            self.fix_pos, self.fix_t = (msg.lat, msg.lon), time.time()

    def on_tick(self, now: float) -> None:
        if now < self.next_pub:
            return
        self.next_pub = now + 1.0 / max(self.cfg.aggregator.publish_hz, 0.1)
        vs = self.tracker.build(now, self.prior(now))
        if vs.items:
            self.n_sets += 1
            self.publish(T_VOR_SET, vs)

    def on_stop(self) -> None:
        self.db.close()

    def info(self) -> dict:
        return {"tracks": len(self.tracker.tracks), "sets": self.n_sets,
                "dropped": {str(k): v for k, v in self.tracker.dropped.items()}}


def main() -> None:
    run_module(lambda cfg, args: AggregatorService(cfg), "VOR radial aggregator")


if __name__ == "__main__":
    main()
