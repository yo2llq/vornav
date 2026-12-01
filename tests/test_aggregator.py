from tests.helpers import TEST_STATIONS
from vornav.aggregator.tracker import Tracker
from vornav.common.messages import RadialMeasurement, StationRef
from vornav.sim.vor_signal import morse_pattern

REFS = [StationRef(id=i, ident=s["ident"], name=s["name"], type=s["type"], freq_khz=s["freq_khz"], lat=s["lat"],
                   lon=s["lon"], elev_ft=s["elev_ft"], var_deg=s["var_deg"]) for i, s in enumerate(TEST_STATIONS)]


def lookup(freq, lat, lon, radius):
    return [r for r in REFS if r.freq_khz == freq]


def meas(freq, t, **kw):
    return RadialMeasurement(dongle="d", plan_seq=0, t_utc=t, freq_khz=freq, bearing_mag_deg=90.0,
                             sigma_deg=0.3, snr_db=20, mod30=0.3, dev_hz=480, **kw)


def test_latest_wins_and_ageing():
    tr = Tracker(lookup, max_age_s=20)
    tr.add(meas(114300, 100.0))
    m2 = meas(114300, 105.0)
    m2.bearing_mag_deg = 91.0
    tr.add(m2)
    tr.add(meas(114300, 101.0))  # stale, ignored
    vs = tr.build(110.0, None)
    assert len(vs.items) == 1 and vs.items[0].bearing_mag_deg == 91.0 and abs(vs.items[0].age_s - 5.0) < 1e-9
    assert vs.items[0].n_obs == 2
    assert tr.build(140.0, None).items == []


def test_unknown_frequency_reported():
    tr = Tracker(lookup)
    tr.add(meas(108000, 1.0))
    assert tr.build(2.0, None).items == [] and 108000 in tr.dropped


def test_ident_text_filters_cochannel():
    tr = Tracker(lookup)
    tr.add(meas(112600, 1.0, ident_text="FXT"))
    it = tr.build(2.0, None).items[0]
    assert [c.ident for c in it.candidates] == ["FXT"] and it.ident_ok is True


def test_ident_text_mismatch_drops():
    tr = Tracker(lookup)
    tr.add(meas(114300, 1.0, ident_text="XYZ"))
    assert tr.build(2.0, None).items == [] and "ident" in tr.dropped[114300]


def test_ident_fragment_confirms():
    tr = Tracker(lookup)
    tr.add(meas(112600, 1.0, ident_symbols=morse_pattern("ALF")))
    it = tr.build(2.0, None).items[0]
    assert it.ident == "ALF" and it.ident_ok is True


def test_no_ident_keeps_all_candidates():
    tr = Tracker(lookup)
    tr.add(meas(112600, 1.0))
    it = tr.build(2.0, None).items[0]
    assert len(it.candidates) == 2 and it.ident_ok is None


def test_db_down_uses_cache():
    calls = {"down": False}

    def lk(*a):
        return None if calls["down"] else lookup(*a)

    tr = Tracker(lk)
    tr.add(meas(114300, 1.0))
    assert tr.build(2.0, None).items
    calls["down"] = True
    tr.cache[114300].t -= 100  # force a refresh attempt
    assert tr.build(3.0, None).items
