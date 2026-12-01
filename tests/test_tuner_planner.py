import itertools
import random

from tests.helpers import TEST_STATIONS
from vornav.common.messages import StationRef
from vornav.tuner.planner import candidates, cover_windows, plan_track, select_stations

FS, USE, GUARD = 1_200_000.0, 0.7, 20_000.0
HALF = FS * USE / 2


def check_cover(freqs, wins):
    got = [f for w in wins for f in w.freqs_khz]
    assert sorted(got) == sorted(set(freqs)), "every frequency exactly once"
    for w in wins:
        for f in w.freqs_khz:
            off = abs(f * 1e3 - w.center_hz)
            assert off <= HALF, (f, w)
            assert off >= GUARD, ("DC spur", f, w)


def test_cover_simple():
    fr = [112600, 114300, 116100, 113500, 115400]
    w = cover_windows(fr, FS, USE, GUARD)
    check_cover(fr, w)
    assert len(w) <= 4


def test_cover_dc_guard_and_dense():
    fr = [112000 + 50 * i for i in range(0, 14)]  # 112.00 .. 112.65 MHz, 50 kHz grid
    w = cover_windows(fr, FS, USE, GUARD)
    check_cover(fr, w)
    assert len(w) == 1


def test_cover_random_property():
    rng = random.Random(5)
    for _ in range(200):
        n = rng.randint(1, 12)
        fr = sorted(rng.sample(range(108000, 117950, 50), n))
        check_cover(fr, cover_windows(fr, FS, USE, GUARD))


def test_cover_empty_and_duplicates():
    assert cover_windows([], FS, USE, GUARD) == []
    w = cover_windows([112600, 112600], FS, USE, GUARD)
    check_cover([112600], w)


def refs():
    return [StationRef(id=i, ident=s["ident"], name=s["name"], type=s["type"], freq_khz=s["freq_khz"], lat=s["lat"],
                       lon=s["lon"], elev_ft=s["elev_ft"], var_deg=s["var_deg"]) for i, s in enumerate(TEST_STATIONS)]


def test_candidates_range_and_cochannel():
    pos = (45.6, 21.9)
    c = candidates(refs(), pos, 5000, 150, 8)
    names = {x.station.ident for x in c}
    assert "FXT" not in names and {"ALF", "BRV", "CHR"} <= names  # far co-channel station excluded
    assert len({x.freq_khz for x in c}) == len(c)
    # a station right overhead is skipped
    near = candidates(refs(), (45.80, 21.30), 5000, 150, 8)
    assert "ALF" not in {x.station.ident for x in near}


def test_select_prefers_good_geometry():
    pos = (45.6, 21.9)
    c = candidates(refs(), pos, 6000, 200, 8)
    two = select_stations(c, 2)
    import math
    sep = abs((two[0].az - two[1].az + 180) % 360 - 180)
    assert 40 < sep < 140 or 40 < 180 - sep  # not two nearly collinear stations
    allc = select_stations(c, 99)
    assert len(allc) == len(c)


def test_plan_respects_window_budget():
    pos = (45.6, 21.9)
    c = candidates(refs(), pos, 6000, 200, 8)
    wins, order = plan_track(c, FS, USE, GUARD, 8, 2)
    assert len(wins) <= 2 and len(order) >= 2
    check_cover([x.freq_khz for x in order], wins)
