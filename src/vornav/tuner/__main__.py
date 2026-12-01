"""`python -m vornav.tuner`: decide what the SDR dongles listen to, and when."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Optional

from ..common import geo
from ..common.config import Config
from ..common.messages import (T_AUX_STATE, T_CAP_STATUS, T_FIX, T_RADIAL, T_REJECT, T_TUNE_CMD, T_TUNE_PLAN, T_VOR_SET,
                               AuxState, CaptureStatus, ChannelExpect, Fix, PlanWindow, RadialMeasurement, RadialReject,
                               TuneCmd, TunePlan, VorSet)
from ..common.service import Service, run_module
from ..navdb.client import NavDbClient
from .planner import Window, candidates, cover_windows, plan_track

FT_PER_M = 1.0 / 0.3048
REPLAN_MOVE_NM = 15.0
OVERHEAD_S = 0.5  # message and processing latency per dwell


@dataclass
class DongleState:
    name: str
    cap: Optional[CaptureStatus] = None
    cap_rx: float = 0.0
    seq: int = 0
    cmd: Optional[TuneCmd] = None
    sent_t: float = 0.0
    resent: int = 0
    blocks_at_send: int = 0
    queue_idx: int = 0
    windows: list[int] = field(default_factory=list)  # indices into Tuner.windows
    last_probe: float = 0.0

    @property
    def failed(self) -> bool:
        return self.cap is not None and self.cap.state == "error"


class Tuner(Service):
    def __init__(self, cfg: Config, ctx=None):
        srcs = cfg.capture_names() + cfg.demod_names() + ["solver", "aggregator"] + (["aux_in"] if cfg.aux.enabled else [])
        super().__init__("tuner", cfg, sources=srcs,
                         topics=[T_CAP_STATUS, T_FIX, T_VOR_SET, T_REJECT, T_RADIAL, T_AUX_STATE], ctx=ctx)
        self.db = NavDbClient(self.ctx, cfg.general.run_dir, timeout_ms=600)
        self.d = {x.name: DongleState(x.name) for x in cfg.sdr.dongles}
        self.windows: list[Window] = []
        self.wscore: list[float] = []
        self.mode = "survey"
        self.note = "starting"
        self.plan_pos: Optional[tuple[float, float]] = None
        self.plan_t = -1e9
        self.plan_sig: tuple = ()
        self.fix_pos: Optional[tuple[float, float]] = None
        self.fix_t = 0.0
        self.aux_pos: Optional[tuple[float, float]] = None
        self.aux_t = 0.0
        self.alt_ft: Optional[float] = None
        self.fails: dict[int, int] = {}
        self.dead: dict[int, float] = {}
        self.unconfirmed: set[int] = set()
        self.ambiguous: set[int] = set()
        self.last_ident = time.time()
        self.ident_rr = 0
        self.seq = int(time.time())
        self.replan_now = True
        self.sent = 0

    # ------------------------------------------------------------ inputs
    def on_message(self, topic: str, msg: Any, blob: Optional[bytes]) -> None:
        now = time.time()
        if isinstance(msg, CaptureStatus):
            ds = self.d.get(msg.dongle)
            if ds is not None:
                was_failed = ds.failed
                ds.cap, ds.cap_rx = msg, now
                if was_failed != ds.failed:
                    self.replan_now = True
        elif isinstance(msg, Fix):
            if msg.status != "none" and msg.lat is not None:
                self.fix_pos, self.fix_t = (msg.lat, msg.lon), now
        elif isinstance(msg, AuxState):
            if msg.gps_valid and msg.lat is not None:
                self.aux_pos, self.aux_t = (msg.lat, msg.lon), now
                if msg.alt_m is not None:
                    self.alt_ft = msg.alt_m * FT_PER_M
            else:
                self.aux_pos = None
        elif isinstance(msg, VorSet):
            self.unconfirmed = {i.freq_khz for i in msg.items if i.ident_ok is not True}
            self.ambiguous = {i.freq_khz for i in msg.items if len({c.id for c in i.candidates}) > 1 and i.ident_ok is not True}
        elif isinstance(msg, RadialMeasurement):
            self.fails.pop(msg.freq_khz, None)
        elif isinstance(msg, RadialReject):
            if self.mode == "track" and msg.reason in ("no carrier", "outside usable window"):
                n = self.fails.get(msg.freq_khz, 0) + 1
                self.fails[msg.freq_khz] = n
                if n >= self.cfg.tuner.dead_after and msg.freq_khz not in self.dead:
                    self.dead[msg.freq_khz] = now + self.cfg.tuner.dead_cooldown_s
                    self.fails.pop(msg.freq_khz, None)
                    self.log.info("%.2f MHz: no signal, set aside for %.0f s", msg.freq_khz / 1000, self.cfg.tuner.dead_cooldown_s)
                    self.replan_now = True

    def prior(self, now: float) -> Optional[tuple[float, float]]:
        if self.aux_pos and now - self.aux_t < 10.0:
            return self.aux_pos
        if self.fix_pos and now - self.fix_t < self.cfg.solver.prior_max_age_s:
            return self.fix_pos
        n = self.cfg.nav
        if n.initial_lat is not None and n.initial_lon is not None:
            return n.initial_lat, n.initial_lon
        return None

    # ---------------------------------------------------------- planning
    def active_dongles(self) -> list[DongleState]:
        act = [x for x in self.d.values() if not x.failed]
        return act or list(self.d.values())

    def budget_windows(self, n_dongles: int) -> int:
        t = self.cfg.tuner
        cycle = t.dwell_s + self.cfg.sdr.settle_s + OVERHEAD_S
        per = max(1, int(t.window_budget * self.cfg.aggregator.max_age_s / cycle))
        return per * max(1, n_dongles)

    def replan(self, now: float) -> None:
        self.plan_t = now
        self.replan_now = False
        for f in [f for f, t in self.dead.items() if t <= now]:
            del self.dead[f]  # try the station again
        pos = self.prior(now)
        act = self.active_dongles()
        fs, use = self.cfg.sdr.sample_rate, self.cfg.sdr.usable_fraction
        guard = self.cfg.sdr.dc_guard_khz * 1e3
        wins: list[Window] = []
        scores: list[float] = []
        note = ""
        mode = "survey"
        if pos is not None:
            alt = max(self.alt_ft or 0.0, self.cfg.nav.default_altitude_ft)
            stations = self.db.near(pos[0], pos[1], self.cfg.nav.max_range_nm)
            if stations is None:
                note = "navigation database not answering"
            else:
                cands = candidates(stations, pos, alt, self.cfg.nav.max_range_nm, self.cfg.tuner.min_dist_nm,
                                   exclude=set(self.dead))
                if len(cands) >= 2:
                    wins, order = plan_track(cands, fs, use, guard, self.cfg.tuner.max_stations,
                                             self.budget_windows(len(act)))
                    mode = "track"
                    scores = [float(len([c for c in order if c.freq_khz in w.freqs_khz])) for w in wins]
                    note = f"{len(order)} stations: " + ", ".join(c.station.ident for c in order)
                else:
                    note = f"only {len(cands)} station(s) in range of the estimated position: scanning everything"
        else:
            note = "no position estimate: scanning every frequency in the database"
        if not wins:
            freqs = self.db.frequencies()
            if freqs is None:
                note = "navigation database not answering"
                freqs = []
            freqs = [f for f in freqs if f not in self.dead] if mode == "survey" else freqs
            wins = cover_windows(freqs, fs, use, guard)
            scores = [float(len(w.freqs_khz)) for w in wins]
        sig = (tuple((w.center_hz, tuple(w.freqs_khz)) for w in wins), tuple(x.name for x in act))
        unchanged = sig == self.plan_sig
        self.plan_sig = sig
        self.windows, self.wscore, self.mode, self.note = wins, scores, mode, note
        self.plan_pos = pos
        if not unchanged:
            # distribute the windows over the usable dongles (round robin keeps neighbours apart);
            # an unchanged plan keeps its place in the cycle so long survey sweeps are never starved
            for ds in self.d.values():
                ds.windows = []
                ds.queue_idx = 0
            for i in range(len(wins)):
                if act:
                    act[i % len(act)].windows.append(i)
        self.publish(T_TUNE_PLAN, TunePlan(
            t_utc=now, mode=mode, note=note,
            windows=[PlanWindow(w.center_hz, w.freqs_khz, self.cfg.tuner.dwell_s,
                                next((ds.name for ds in self.d.values() if i in ds.windows), ""), "scan", scores[i])
                     for i, w in enumerate(wins)]))
        self.log.info("plan (%s): %d window(s) — %s", mode, len(wins), note)

    def need_replan(self, now: float) -> bool:
        if self.replan_now or not self.windows and now - self.plan_t > 2.0:
            return True
        pos = self.prior(now)
        mode_would_change = (pos is None) != (self.plan_pos is None)
        if mode_would_change:
            return True
        if now - self.plan_t >= self.cfg.tuner.replan_s:
            return True
        if pos and self.plan_pos and geo.distance_nm(pos[0], pos[1], self.plan_pos[0], self.plan_pos[1]) > REPLAN_MOVE_NM:
            return True
        return False

    # -------------------------------------------------------- scheduling
    def cmd_for(self, ds: DongleState, win_idx: int, ident: bool) -> TuneCmd:
        w = self.windows[win_idx]
        self.seq += 1
        return TuneCmd(seq=self.seq, dongle=ds.name, center_hz=w.center_hz,
                       dwell_s=self.cfg.tuner.ident_dwell_s if ident else self.cfg.tuner.dwell_s,
                       purpose="ident" if ident else "scan",
                       expect=[ChannelExpect(freq_khz=f) for f in w.freqs_khz], t_utc=time.time())

    def finished(self, ds: DongleState) -> bool:
        c, cap = ds.cmd, ds.cap
        return bool(c and cap and cap.plan_seq == c.seq and cap.state == "idle" and cap.blocks > ds.blocks_at_send)

    def ident_candidate(self) -> Optional[int]:
        """A window holding a station whose Morse ident has not been confirmed yet (ambiguous ones first)."""
        if self.mode != "track":
            return None
        for group in (self.ambiguous, self.unconfirmed):
            idx = [i for i, w in enumerate(self.windows) if any(f in group for f in w.freqs_khz)]
            if idx:
                self.ident_rr += 1
                return idx[self.ident_rr % len(idx)]
        return None

    def send(self, ds: DongleState, cmd: TuneCmd, now: float, resend: bool = False) -> None:
        ds.cmd, ds.sent_t = cmd, now
        if not resend:
            ds.resent = 0
            ds.blocks_at_send = ds.cap.blocks if ds.cap else 0
        self.publish(T_TUNE_CMD, cmd)
        self.sent += 1

    def drive(self, ds: DongleState, now: float) -> None:
        t = self.cfg.tuner
        c = ds.cmd
        if c is not None:
            if self.finished(ds):
                ds.cmd = None
            else:
                expect = c.dwell_s + self.cfg.sdr.settle_s + t.resend_after_s
                if now - ds.sent_t > expect:
                    if ds.resent < 3:
                        ds.resent += 1
                        self.send(ds, c, now, resend=True)  # same seq: the capture ignores duplicates
                    else:
                        ds.cmd = None  # give up on this one and move on with a fresh sequence number
                return
        if not ds.windows:
            if ds.failed and now - ds.last_probe > 10.0 and self.windows:
                ds.last_probe = now  # keep poking a failed dongle so it can recover
                self.send(ds, self.cmd_for(ds, 0, False), now)
            return
        ident_idx = None
        if self.cfg.demod.ident_enabled and now - self.last_ident >= t.ident_interval_s:
            ident_idx = self.ident_candidate()
            if ident_idx is not None and ident_idx in ds.windows:
                self.last_ident = now
                self.send(ds, self.cmd_for(ds, ident_idx, True), now)
                return
            if ident_idx is not None:
                ident_idx = None  # belongs to another dongle: let that one do it
        idx = ds.windows[ds.queue_idx % len(ds.windows)]
        ds.queue_idx += 1
        self.send(ds, self.cmd_for(ds, idx, False), now)

    def on_tick(self, now: float) -> None:
        if self.need_replan(now):
            self.replan(now)
        for ds in self.d.values():
            self.drive(ds, now)

    def on_stop(self) -> None:
        self.db.close()

    def info(self) -> dict:
        return {"mode": self.mode, "windows": len(self.windows), "sent": self.sent, "note": self.note,
                "dead": sorted(self.dead), "ident_pending": len(self.unconfirmed)}


def main() -> None:
    run_module(lambda cfg, args: Tuner(cfg), "SDR tuning scheduler")


if __name__ == "__main__":
    main()
