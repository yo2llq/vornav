import math

from tests.helpers import TEST_STATIONS, angdiff, dist_m, mag_radial_to, seeded
from vornav.common.config import NavCfg, SolverCfg
from vornav.common.messages import SetItem, StationRef
from vornav.solver.__main__ import make_fix
from vornav.solver.ambiguity import resolve
from vornav.solver.motion import MotionEstimator

TRUTH = (45.6, 21.9)
S = {s["ident"]: s for s in TEST_STATIONS}


def ref(st, i):
    return StationRef(id=i, ident=st["ident"], name=st["name"], type=st["type"], freq_khz=st["freq_khz"],
                      lat=st["lat"], lon=st["lon"], elev_ft=st["elev_ft"], var_deg=st["var_deg"])


def item(st, pos, cands, noise=0.0, rng=None, sigma=0.3, bias=0.0):
    return SetItem(freq_khz=st["freq_khz"], t_utc=0.0, age_s=0.0,
                   bearing_mag_deg=(mag_radial_to(st, *pos, noise_deg=noise, rng=rng) + bias) % 360,
                   sigma_deg=sigma, snr_db=25, candidates=cands)


def items_for(idents, pos=TRUTH, **kw):
    out = []
    for k, i in enumerate(idents):
        st = S[i]
        cands = [ref(st, k)]
        if i == "ALF":
            cands.append(ref(S["FXT"], 99))
        out.append(item(st, pos, cands, **kw))
    return out


CFG, NAV = SolverCfg(), NavCfg()


def test_noise_free_recovery():
    r = resolve(items_for(["ALF", "BRV", "CHR"]), None, 4000, CFG, NAV)
    assert r.solution is not None
    assert dist_m(*TRUTH, r.solution.lat, r.solution.lon) < 20.0
    assert r.solution.dof == 1


def test_two_stations_degraded():
    r = resolve(items_for(["BRV", "CHR"]), None, 4000, CFG, NAV)
    assert r.solution is not None and r.solution.dof == 0
    assert make_fix(r, 1.0, 250.0).status == "degraded"


def test_monte_carlo_consistency():
    rng = seeded(3)
    errs = []
    sig = []
    for _ in range(150):
        r = resolve(items_for(["ALF", "BRV", "CHR", "DLT"], noise=1.5, rng=rng, sigma=0.3), None, 4000, CFG, NAV)
        if r.solution:
            errs.append(dist_m(*TRUTH, r.solution.lat, r.solution.lon))
            sig.append(r.solution.sigma_major_m)
    assert len(errs) > 140
    rms = math.sqrt(sum(e * e for e in errs) / len(errs))
    # 2-D rms should be about sqrt(sigma_major^2+sigma_minor^2) ~ <= 1.5 * sigma_major
    assert rms < 1.6 * (sum(sig) / len(sig))
    assert rms > 0.2 * (sum(sig) / len(sig))


def test_cochannel_with_prior():
    r = resolve(items_for(["ALF", "BRV", "CHR"]), (45.5, 21.5), 4000, CFG, NAV)
    assert r.solution and [o.ident for o in r.used][0] == "ALF"


def test_cochannel_without_prior_is_resolved_or_refused_never_wrong():
    r = resolve(items_for(["ALF", "BRV", "CHR"]), None, 4000, CFG, NAV)
    if r.solution:
        assert dist_m(*TRUTH, r.solution.lat, r.solution.lon) < 100.0


def test_fault_exclusion_with_four():
    its = items_for(["ALF", "BRV", "CHR", "DLT"])
    its[1].bearing_mag_deg = (its[1].bearing_mag_deg + 25) % 360
    r = resolve(its, None, 4000, CFG, NAV)
    assert r.solution is not None
    assert [o.ident for o in r.excluded] == ["BRV"]
    assert dist_m(*TRUTH, r.solution.lat, r.solution.lon) < 50.0


def test_three_with_fault_gives_none():
    its = items_for(["ALF", "BRV", "CHR"])
    its[1].bearing_mag_deg = (its[1].bearing_mag_deg + 25) % 360
    r = resolve(its, None, 4000, CFG, NAV)
    assert r.solution is None and r.reason


def test_unknown_variation_skipped():
    its = items_for(["ALF", "BRV", "CHR"])
    for c in its[0].candidates:
        c.var_deg = None
    r = resolve(its, None, 4000, CFG, NAV)
    assert r.solution is not None and r.solution.dof == 0  # only the two usable radials remain
    assert all(o.ident != "ALF" for o in r.used)
    r1 = resolve(its[:1] + its[1:2], None, 4000, CFG, NAV)
    assert r1.solution is None and "variation" in r1.reason


def test_out_of_range_station_rejected():
    far = dict(S["FXT"], freq_khz=117000)
    its = items_for(["BRV", "CHR"]) + [item(far, TRUTH, [ref(far, 7)])]
    r = resolve(its, None, 4000, CFG, NAV)
    assert r.solution is None or all(o.ident != "FXT" for o in r.used)


def test_make_fix_hdop_and_none():
    r = resolve(items_for(["ALF", "BRV", "CHR"]), None, 4000, CFG, NAV)
    f = make_fix(r, 5.0, 250.0)
    assert f.status == "ok" and 0.5 <= f.hdop <= 99.9 and f.n_used == 3
    n = make_fix(resolve([], None, 4000, CFG, NAV), 5.0, 250.0)
    assert n.status == "none" and n.lat is None


def test_motion_estimator():
    m = MotionEstimator()
    lat, lon = 45.0, 21.0
    from vornav.common.geo import forward
    for k in range(10):
        la, lo = forward(lat, lon, 90.0, 30.0 * 10 * k)  # 30 m/s due east
        m.add(10.0 * k, la, lo, 100.0)
    gs, trk = m.estimate()
    assert gs is not None and abs(trk - 90.0) < 1.0 and abs(gs - 30.0 * 3600 / 1852) < 1.5
    m2 = MotionEstimator()
    for k in range(10):
        m2.add(10.0 * k, 45.0, 21.0, 100.0)
    assert m2.estimate() == (None, None)


def test_solver_service_prefers_g3x_position_and_reports_delta(cfg):
    import time

    import zmq

    from vornav.common.messages import AuxState, VorSet
    from vornav.solver.__main__ import SolverService

    cfg.aux.enabled = True
    ctx = zmq.Context()
    svc = SolverService(cfg, ctx=ctx)
    assert svc.prior(time.time()) is None
    svc.on_message("aux.state", AuxState(t_utc=0, gps_valid=True, lat=45.5, lon=21.5, alt_m=1200.0), None)
    assert svc.prior(time.time()) == (45.5, 21.5)
    fix = svc.process(VorSet(t_utc=0, items=items_for(["ALF", "BRV", "CHR"])), time.time())
    assert fix.status == "ok" and fix.alt_m == 1200.0
    assert 20_000 < svc.gps_delta_m < 40_000  # TRUTH is ~ 33 km from (45.5, 21.5)
    svc.on_message("aux.state", AuxState(t_utc=0, gps_valid=False), None)
    assert svc.aux_pos is None
    svc.sub.close(); svc.pub.close(); ctx.term()


def test_fix_carries_local_magnetic_variation():
    r = resolve(items_for(["ALF", "BRV", "CHR"]), None, 4000, CFG, NAV)
    f = make_fix(r, 1.0, 250.0)
    expect = sum(S[i]["var_deg"] for i in ("ALF", "BRV", "CHR")) / 3
    assert abs(f.mag_var_deg - expect) < 1e-9 and all(s.var_deg is not None for s in f.stations)
