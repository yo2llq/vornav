"""Radials -> aggregator (+navdb) -> solver, as real services on the bus."""

from __future__ import annotations

import threading
import time

import zmq

from tests.helpers import TEST_STATIONS, dist_m, make_db, mag_radial_to
from vornav.aggregator.__main__ import AggregatorService
from vornav.common.bus import Publisher, Subscriber
from vornav.common.messages import T_FIX, T_RADIAL, RadialMeasurement
from vornav.navdb.__main__ import NavDbService
from vornav.solver.__main__ import SolverService

TRUTH = (45.6, 21.9)


def test_radials_to_fix(cfg):
    cfg.aggregator.publish_hz = 5.0
    make_db(cfg.nav.db_path)
    ctx = zmq.Context()
    demod = Publisher(ctx, cfg.general.run_dir, "vor_demod")
    svcs = [NavDbService(cfg, ctx=ctx), AggregatorService(cfg, ctx=ctx), SolverService(cfg, ctx=ctx)]
    threads = [threading.Thread(target=s.run, daemon=True) for s in svcs]
    for t in threads:
        t.start()
    out = Subscriber(ctx, cfg.general.run_dir, ["solver"], [T_FIX])
    time.sleep(0.6)

    fix = None
    deadline = time.time() + 15
    while time.time() < deadline and fix is None:
        for st in TEST_STATIONS[:4]:
            demod.send(T_RADIAL, RadialMeasurement(
                dongle="d", plan_seq=1, t_utc=time.time(), freq_khz=st["freq_khz"],
                bearing_mag_deg=mag_radial_to(st, *TRUTH), sigma_deg=0.2, snr_db=25, mod30=0.3, dev_hz=480))
        got = out.recv(300)
        if got and got[1].status != "none":
            fix = got[1]
    for s in svcs:
        s.stop()
    for t in threads:
        t.join(5)
    assert fix is not None, "no fix produced"
    assert dist_m(*TRUTH, fix.lat, fix.lon) < 50.0
    assert fix.n_used >= 3 and fix.hdop >= 0.5
    demod.close(); out.close(); ctx.term()
