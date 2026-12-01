"""Whole chain in one process: simulated IQ -> capture -> demod -> aggregator -> solver -> NMEA on a pty.

Only the RF front end is simulated; every module is the real one and talks over the real bus."""

import os
import pty
import threading
import time
import tty

import pynmea2
import zmq

from tests.helpers import dist_m, make_db
from vornav.aggregator.__main__ import AggregatorService
from vornav.navdb.__main__ import NavDbService
from vornav.nmea_out.__main__ import NmeaOut
from vornav.sdr_capture.__main__ import SdrCapture
from vornav.solver.__main__ import SolverService
from vornav.tuner.__main__ import Tuner
from vornav.vor_demod.__main__ import VorDemod
from vornav.webui.state import State

TRUTH = (45.6, 21.9)


def run_chain(cfg, scenario_text, seconds, tmp_path_factory=None, n_dongles=1):
    make_db(cfg.nav.db_path)
    sc = f"{cfg.general.run_dir}/scenario.toml"
    with open(sc, "w") as fh:
        fh.write(scenario_text)
    master, slave = pty.openpty()
    tty.setraw(slave)
    os.set_blocking(master, False)
    cfg.nmea.device = os.ttyname(slave)
    cfg.nmea.format = "nmea"
    cfg.timekeeper.enabled = False
    cfg.tuner.dwell_s = 2.0
    cfg.tuner.resend_after_s = 2.0
    cfg.aggregator.publish_hz = 2.0
    for i, d in enumerate(cfg.sdr.dongles):
        d.source, d.scenario, d.sim_speed = "sim", sc, 10.0
    ctx = zmq.Context()
    mods = [NavDbService(cfg, ctx=ctx), SdrCapture(cfg, cfg.sdr.dongles[0].name, ctx=ctx), VorDemod(cfg, 0, ctx=ctx),
            AggregatorService(cfg, ctx=ctx), SolverService(cfg, ctx=ctx), NmeaOut(cfg, ctx=ctx), Tuner(cfg, ctx=ctx)]
    ths = [threading.Thread(target=m.run, daemon=True) for m in mods]
    for t in ths:
        t.start()
    out = b""
    t_end = time.time() + seconds
    rmcs = []
    while time.time() < t_end:
        try:
            out += os.read(master, 8192)
        except BlockingIOError:
            time.sleep(0.05)
        lines = out.split(b"\r\n")
        out = lines[-1]
        for ln in lines[:-1]:
            s = ln.decode(errors="replace")
            if s[3:6] == "RMC":
                rmcs.append(pynmea2.parse(s))
        if len([r for r in rmcs if r.status == "A"]) >= 4:
            break
    for m in mods:
        m.stop()
    for t in ths:
        t.join(10)
    ctx.term()
    os.close(master); os.close(slave)
    return rmcs, mods


SCEN = """
noise_rms = 0.01
amp_at_50nm = 0.06
[aircraft]
lat = 45.6
lon = 21.9
alt_ft = 5000
"""


def test_simulated_flight_position_reaches_the_avionics(cfg):
    rmcs, mods = run_chain(cfg, SCEN, 70)
    valid = [r for r in rmcs if r.status == "A"]
    assert valid, f"no valid RMC; first sentences: {[str(r) for r in rmcs[:3]]}; tuner: {mods[-1].info()}"
    last = valid[-1]
    err = dist_m(*TRUTH, last.latitude, last.longitude)
    assert err < 5000.0, f"{err:.0f} m"
    solver = mods[4]
    assert solver.counts["ok"] + solver.counts["degraded"] > 0
    # the co-channel station FXT (330 NM away) must never have been used
    assert solver.last_good is not None
    assert all(s.ident != "FXT" for s in solver.last_good.stations)
    assert mods[-1].mode == "track"  # the tuner switched from survey to tracking once a fix existed
