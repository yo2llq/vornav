"""`python -m vornav.solver`: turn the aggregated VOR radials into a position fix."""

from __future__ import annotations

import math
import time
from typing import Any, Optional

from ..common.config import Config
from ..common.geo import inverse
from ..common.messages import T_AUX_STATE, T_DECL_CAL, T_FIX, T_VOR_SET, AuxState, Fix, FixStation, VorSet
from ..common.service import Service, run_module
from .ambiguity import Resolution, resolve
from .calibration import DeclinationCalibrator
from .motion import MotionEstimator

FT_PER_M = 1.0 / 0.3048


def make_fix(res: Resolution, now: float, hdop_scale_m: float, alt_m: Optional[float] = None) -> Fix:
    """Convert a resolution into the Fix message (pure function, easy to test)."""
    if res.solution is None:
        return Fix(t_utc=now, status="none", reason=res.reason)
    s = res.solution
    status = "ok" if s.dof >= 1 else "degraded"
    reason = ""
    if status == "degraded":
        reason = "2 stations: no redundancy to check the fix"
    if res.excluded:
        reason = f"excluded inconsistent radial from {res.excluded[0].ident}"
    hdop = min(99.9, max(0.5, math.hypot(s.sigma_major_m, s.sigma_minor_m) / hdop_scale_m))
    stations = [
        FixStation(id=o.sid, ident=o.ident, freq_khz=o.freq_khz, radial_true_deg=o.radial_true_deg,
                   resid_deg=r, dist_nm=d / 1852.0, sigma_deg=sg, lat=o.lat, lon=o.lon, var_deg=o.var_deg)
        for o, r, d, sg in zip(res.used, s.resid_deg, s.dist_m, s.sigma_used_deg)
    ]
    vars_ = [o.var_deg for o in res.used if o.var_deg is not None]
    mag_var = sum(vars_) / len(vars_) if vars_ else None
    return Fix(
        t_utc=now, status=status, reason=reason, lat=s.lat, lon=s.lon, alt_m=alt_m,
        sigma_major_m=s.sigma_major_m, sigma_minor_m=s.sigma_minor_m, ellipse_az_deg=s.ellipse_az_deg,
        hdop=hdop, n_used=len(res.used), chi2=s.chi2, dof=s.dof,
        meas_age_s=max((o.age_s for o in res.used), default=0.0), stations=stations, mag_var_deg=mag_var,
    )


class SolverService(Service):
    def __init__(self, cfg: Config, ctx=None):
        sources = ["aggregator"] + (["aux_in"] if cfg.aux.enabled else [])
        super().__init__("solver", cfg, sources=sources, topics=[T_VOR_SET, T_AUX_STATE], ctx=ctx)
        sc = cfg.solver
        self.motion = MotionEstimator(sc.speed_window_s, sc.speed_min_span_s)
        self.last_good: Optional[Fix] = None
        self.last_pub = 0.0
        self.alt_m: Optional[float] = None
        self.alt_t = 0.0
        self.aux_pos: Optional[tuple[float, float]] = None  # G3X GPS position, when it has one
        self.aux_t = 0.0
        self.gps_delta_m: Optional[float] = None  # VOR fix minus G3X GPS (validation aid)
        self.counts = {"ok": 0, "degraded": 0, "none": 0}
        self.last_reason = ""
        self.calib = DeclinationCalibrator(cfg.nav.max_range_nm + 50.0)
        self.last_cal_pub = 0.0

    def prior(self, now: float) -> Optional[tuple[float, float]]:
        if self.aux_pos is not None and now - self.aux_t < 10.0:
            return self.aux_pos  # the G3X's own GPS is the best starting position
        lg = self.last_good
        if lg is not None and now - lg.t_utc < self.cfg.solver.prior_max_age_s:
            return lg.lat, lg.lon
        if self.cfg.nav.initial_lat is not None and self.cfg.nav.initial_lon is not None:
            return self.cfg.nav.initial_lat, self.cfg.nav.initial_lon
        return None

    def altitude_ft(self, now: float) -> float:
        """Altitude used for radio-horizon checks: never below the configured default."""
        default = self.cfg.nav.default_altitude_ft
        if self.alt_m is not None and now - self.alt_t < 10.0:
            return max(default, self.alt_m * FT_PER_M)
        return default

    def on_message(self, topic: str, msg: Any, blob: Optional[bytes]) -> None:
        now = time.time()
        if isinstance(msg, AuxState):
            if msg.gps_valid and msg.lat is not None and msg.lon is not None:
                self.aux_pos, self.aux_t = (msg.lat, msg.lon), now
                if self.cfg.solver.declination_calibration:
                    self.calib.add_gps(now, msg.lat, msg.lon)
                if msg.alt_m is not None:
                    self.alt_m, self.alt_t = msg.alt_m, now
            else:
                self.aux_pos = None
            return
        if isinstance(msg, VorSet):
            self.process(msg, now)

    def process(self, vs: VorSet, now: float) -> Fix:
        if self.cfg.solver.declination_calibration:
            self.calib.add_set(vs.items)
        res = resolve(vs.items, self.prior(now), self.altitude_ft(now), self.cfg.solver, self.cfg.nav)
        fix = make_fix(res, now, self.cfg.solver.hdop_scale_m,
                       self.alt_m if self.alt_m is not None and now - self.alt_t < 10.0 else None)
        if fix.status != "none":
            self.last_good = fix
            if self.cfg.solver.publish_motion and res.solution is not None:
                self.motion.add(now - fix.meas_age_s / 2.0, fix.lat, fix.lon, res.solution.sigma_rand_m)
                fix.gs_kt, fix.trk_deg = self.motion.estimate()
        if fix.status != "none" and self.aux_pos is not None and now - self.aux_t < 10.0:
            self.gps_delta_m = inverse(fix.lat, fix.lon, *self.aux_pos)[1]
        else:
            self.gps_delta_m = None
        self.counts[fix.status] += 1
        self.last_reason = fix.reason
        self.last_pub = now
        self.publish(T_FIX, fix)
        return fix

    def on_tick(self, now: float) -> None:
        if self.cfg.solver.declination_calibration and self.calib.samples and now - self.last_cal_pub >= 5.0:
            self.last_cal_pub = now
            self.publish(T_DECL_CAL, self.calib.result(now))
        if now - self.last_pub > self.cfg.solver.stale_publish_s:
            self.last_pub = now
            self.counts["none"] += 1
            self.last_reason = "no radials received"
            self.publish(T_FIX, Fix(t_utc=now, status="none", reason="no radials received"))

    def info(self) -> dict:
        return {"fixes": dict(self.counts), "reason": self.last_reason, "gps_delta_m": self.gps_delta_m, "decl_samples": self.calib.samples,
                "have_prior": self.prior(time.time()) is not None}


def main() -> None:
    run_module(lambda cfg, args: SolverService(cfg), "VOR position solver")


if __name__ == "__main__":
    main()
