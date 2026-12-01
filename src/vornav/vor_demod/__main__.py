"""`python -m vornav.vor_demod [--worker K]`: demodulate IQ blocks into VOR radials."""

from __future__ import annotations

from typing import Any, Optional

from ..common.config import Config
from ..common.messages import T_IQ_BLOCK, T_RADIAL, T_REJECT, IqBlock
from ..common.service import Service, run_module
from .engine import DemodEngine


class VorDemod(Service):
    def __init__(self, cfg: Config, worker: int = 0, ctx=None):
        self.worker = worker
        self.workers = max(1, cfg.demod.workers)
        super().__init__(
            cfg.demod_names()[worker],
            cfg,
            sources=cfg.capture_names(),
            topics=[T_IQ_BLOCK],
            ctx=ctx,
            rcvhwm=3,  # IQ blocks are large: never queue more than a few
        )
        self.engine = DemodEngine(cfg.demod, cfg.sdr.usable_fraction)
        self.blocks = 0
        self.radials = 0
        self.rejects = 0
        self.last_proc_s = 0.0
        self.last_dwell_s = 0.0

    def on_message(self, topic: str, msg: Any, blob: Optional[bytes]) -> None:
        if not isinstance(msg, IqBlock) or blob is None:
            return
        result = self.engine.process(msg, blob, self.worker, self.workers)
        self.blocks += 1
        self.last_proc_s = result.proc_s
        self.last_dwell_s = msg.dwell_s
        for r in result.radials:
            self.publish(T_RADIAL, r)
        for r in result.rejects:
            self.publish(T_REJECT, r)
        self.radials += len(result.radials)
        self.rejects += len(result.rejects)
        self.log.info(
            "block %d@%.3f MHz: %d radials, %d rejected, %.2f s CPU for %.1f s of data",
            msg.seq, msg.center_hz / 1e6, len(result.radials), len(result.rejects), result.proc_s, msg.dwell_s,
        )

    def info(self) -> dict:
        margin = (self.last_dwell_s / self.last_proc_s) if self.last_proc_s > 0 else None
        return {
            "worker": self.worker,
            "blocks": self.blocks,
            "radials": self.radials,
            "rejects": self.rejects,
            "last_proc_s": round(self.last_proc_s, 3),
            "realtime_margin": round(margin, 2) if margin else None,
        }


def main() -> None:
    def extra(p):
        p.add_argument("--worker", type=int, default=0, help="worker index when [demod].workers > 1")

    def factory(cfg, args):
        if not 0 <= args.worker < max(1, cfg.demod.workers):
            raise SystemExit(f"--worker must be in 0..{cfg.demod.workers - 1}")
        return VorDemod(cfg, args.worker)

    run_module(factory, "VOR demodulator", extra)


if __name__ == "__main__":
    main()
