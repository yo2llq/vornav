from vornav.common.config import TimeCfg
from vornav.common.messages import AuxTime
from vornav.timekeeper.clock import FakeBackend
from vornav.timekeeper.core import Timekeeper

T0 = 1_800_000_000.0  # a valid date (2027)


def run(tk, b, secs, g=True, err_fn=None):
    st = None
    for _ in range(secs):
        b.advance(1.0)
        if g:
            tk.on_g3x(AuxTime(t_utc=b.now(), gps_utc=b.now() + (err_fn() if err_fn else 0.0), valid=True))
        st = tk.tick()
    return st


def test_free_running_untrusted():
    b = FakeBackend(T0, rtc_present=False)
    tk = Timekeeper(TimeCfg(), b)
    st = run(tk, b, 5, g=False)
    assert not st.trusted and st.source == "system" and not st.rtc_present


def test_g3x_steps_clock_and_writes_rtc():
    b = FakeBackend(T0 + 100.0, rtc_t=None)  # system 100 s fast, RTC invalid
    tk = Timekeeper(TimeCfg(), b)
    st = run(tk, b, 6, err_fn=lambda: 0.0 if b.sets else -100.0)  # G3X is 100 s behind until stepped
    assert len(b.sets) == 1 and abs(b.now() - (T0 + 6.0)) < 1.0  # stepped back ~100 s
    assert st.trusted and st.source == "g3x" and st.steps == 1
    assert b.rtc_writes == 1 and st.rtc_ok


def test_small_error_is_not_stepped():
    b = FakeBackend(T0, rtc_t=T0)
    tk = Timekeeper(TimeCfg(), b)
    st = run(tk, b, 8, err_fn=lambda: 0.2)
    assert not b.sets and st.trusted and st.source == "g3x"


def test_single_bad_sentence_ignored():
    b = FakeBackend(T0, rtc_t=T0)
    tk = Timekeeper(TimeCfg(), b)
    run(tk, b, 5, err_fn=lambda: 0.0)
    b.advance(1.0)
    tk.on_g3x(AuxTime(t_utc=b.now(), gps_utc=b.now() + 3600, valid=True))
    tk.tick()
    assert not b.sets


def test_rtc_corrects_software_clock_without_g3x():
    b = FakeBackend(T0 + 30.0, rtc_t=T0 + 30.0 - 30.0 + 0.0)
    b.rtc_t = T0  # RTC says T0, software clock is 30 s ahead
    tk = Timekeeper(TimeCfg(), b)
    st = tk.tick()
    assert b.sets and st.trusted and st.source == "rtc"
    assert abs(b.now() - T0) < 2


def test_rtc_invalid_stays_untrusted_with_note():
    b = FakeBackend(T0, rtc_t=None)
    tk = Timekeeper(TimeCfg(), b)
    st = tk.tick()
    assert not st.trusted and "RTC" in st.note and not b.sets


def test_g3x_wins_over_rtc_then_rtc_recalibrated_periodically():
    b = FakeBackend(T0, rtc_t=T0 + 5.0)  # RTC 5 s ahead
    cfg = TimeCfg(rtc_write_interval_s=100.0)
    tk = Timekeeper(cfg, b)
    run(tk, b, 10)
    assert not b.sets  # system clock is right; RTC must not drag it
    assert b.rtc_writes == 1 and abs(b.rtc_t - b.t) <= 1
    run(tk, b, 205)
    assert b.rtc_writes >= 3


def test_trust_expires_without_references():
    b = FakeBackend(T0, rtc_t=T0)
    cfg = TimeCfg(trust_hold_s=60.0, rtc_check_interval_s=1e9)
    tk = Timekeeper(cfg, b)
    run(tk, b, 5)
    assert tk.tick().trusted
    st = run(tk, b, 100, g=False)
    assert not st.trusted and st.verified_age_s > 60


def test_no_permission_reports_note():
    b = FakeBackend(T0 + 50, rtc_t=T0)
    b.can_set = False
    tk = Timekeeper(TimeCfg(), b)
    st = tk.tick()
    assert "cannot set" in st.note and not st.trusted


def test_drift_estimate():
    b = FakeBackend(T0, rtc_t=None)
    tk = Timekeeper(TimeCfg(), b)
    # system clock slow by 50 ppm: G3X - system grows 50 us per second
    st = None
    for k in range(300):
        b.advance(1.0)
        tk.on_g3x(AuxTime(t_utc=b.now(), gps_utc=b.now() + 50e-6 * k, valid=True))
        st = tk.tick()
    assert st.drift_ppm is not None and abs(st.drift_ppm - 50.0) < 5.0
