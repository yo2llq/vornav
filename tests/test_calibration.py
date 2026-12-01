import threading
import time

import zmq

from tests.helpers import TEST_STATIONS, make_db, true_radial_to
from vornav.common.messages import SetItem, StationRef
from vornav.solver.calibration import DeclinationCalibrator, overrides_csv

S = {s["ident"]: s for s in TEST_STATIONS}


def ref(st, i):
    return StationRef(id=i, ident=st["ident"], name="", type="VOR", freq_khz=st["freq_khz"], lat=st["lat"], lon=st["lon"],
                      var_deg=st["var_deg"], var_source="openaip")


def test_estimates_true_declination_and_rejects_bad_samples():
    cal = DeclinationCalibrator()
    true_dec = {"BRV": 2.5, "CHR": S["CHR"]["var_deg"]}  # BRV's database value (5.5) is 3 deg off
    t0 = 1000.0
    for k in range(60):
        t = t0 + k
        lat, lon = 45.6 + 0.001 * k, 21.9
        cal.add_gps(t, lat, lon)
        items = []
        for i, idn in enumerate(("BRV", "CHR")):
            mag = (true_radial_to(S[idn], lat, lon) - true_dec[idn]) % 360
            items.append(SetItem(S[idn]["freq_khz"], t, 0.5, mag, 0.3, 25, candidates=[ref(S[idn], i)]))
        # ALF is co-channel with FXT, but FXT is out of range of the GPS position: still usable
        mag = (true_radial_to(S["ALF"], lat, lon) - S["ALF"]["var_deg"]) % 360
        items.append(SetItem(112600, t, 0.5, mag, 0.3, 25, candidates=[ref(S["ALF"], 7), ref(S["FXT"], 8)]))
        items.append(SetItem(116100, t, 9.0, 0.0, 0.3, 25, candidates=[ref(S["CHR"], 1)]))  # too old: ignored
        cal.add_set(items)
    res = {e.ident: e for e in cal.result(t0 + 60).items}
    assert abs(res["BRV"].est_var_deg - 2.5) < 0.05 and res["BRV"].n == 59  # the first second has no GPS track to interpolate yet
    assert abs(res["CHR"].est_var_deg - S["CHR"]["var_deg"]) < 0.05
    assert abs(res["ALF"].est_var_deg - S["ALF"]["var_deg"]) < 0.05
    csv = overrides_csv(cal.result(t0 + 60), min_n=30)
    assert "BRV,114.30,2.5,59" in csv
    # no GPS -> nothing collected; stale GPS track is not interpolated
    cal2 = DeclinationCalibrator()
    cal2.add_set([SetItem(114300, 5.0, 0.1, 10.0, 0.3, 25, candidates=[ref(S["BRV"], 0)])])
    assert cal2.samples == 0 and cal2.result(6.0).note


def test_simulated_flight_measures_a_wrong_database_declination(cfg):
    """Sim: BRV is really aligned to 2.5 E while the database says 5.5 E; the G3X GPS is the reference."""
    from vornav.aggregator.__main__ import AggregatorService
    from vornav.common.bus import Publisher, Subscriber
    from vornav.common.messages import T_AUX_STATE, T_DECL_CAL, AuxState
    from vornav.navdb.__main__ import NavDbService
    from vornav.sdr_capture.__main__ import SdrCapture
    from vornav.solver.__main__ import SolverService
    from vornav.tuner.__main__ import Tuner
    from vornav.vor_demod.__main__ import VorDemod

    make_db(cfg.nav.db_path)
    sc = f"{cfg.general.run_dir}/scen.toml"
    with open(sc, "w") as fh:
        fh.write("noise_rms = 0.01\namp_at_50nm = 0.06\n[aircraft]\nlat = 45.6\nlon = 21.9\nalt_ft = 5000\n"
                 "[true_declination]\nBRV = 2.5\n")
    d = cfg.sdr.dongles[0]
    d.source, d.scenario, d.sim_speed = "sim", sc, 10.0
    cfg.aux.enabled = True
    cfg.aggregator.publish_hz = 2.0
    ctx = zmq.Context()
    aux = Publisher(ctx, cfg.general.run_dir, "aux_in")
    mods = [NavDbService(cfg, ctx=ctx), SdrCapture(cfg, "sdr0", ctx=ctx), VorDemod(cfg, 0, ctx=ctx),
            AggregatorService(cfg, ctx=ctx), SolverService(cfg, ctx=ctx), Tuner(cfg, ctx=ctx)]
    out = Subscriber(ctx, cfg.general.run_dir, ["solver"], [T_DECL_CAL])
    ths = [threading.Thread(target=m.run, daemon=True) for m in mods]
    for t in ths:
        t.start()
    got = None
    t_end = time.time() + 60
    while time.time() < t_end:
        aux.send(T_AUX_STATE, AuxState(t_utc=time.time(), gps_valid=True, lat=45.6, lon=21.9, alt_m=1500.0))
        r = out.recv(250)
        if r:
            got = {e.ident: e for e in r[1].items}
            if "BRV" in got and got["BRV"].n >= 4 and len(got) >= 3:
                break
    for m in mods:
        m.stop()
    for t in ths:
        t.join(10)
    aux.close(); out.close(); ctx.term()
    assert got and "BRV" in got, got
    assert abs(got["BRV"].est_var_deg - 2.5) < 0.5 and got["BRV"].db_var_deg == 5.5
    others = [e for k, e in got.items() if k != "BRV"]
    assert others and all(abs(e.est_var_deg - e.db_var_deg) < 0.5 for e in others)
