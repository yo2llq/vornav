"""Unit tests for the simulator and the VOR demodulator (no bus, no hardware)."""

from __future__ import annotations

import numpy as np
import pytest

from vornav.common.config import DemodCfg
from vornav.common.messages import ChannelExpect, IqBlock
from vornav.sim.vor_signal import SimStation, ident_slots, morse_pattern, synth_iq, vor_audio
from vornav.vor_demod.channelizer import FS_AUDIO, channelize, mix_to_dc, u8_to_complex, window_psd
from vornav.vor_demod.engine import DemodEngine
from vornav.vor_demod.ident import decode_ident, match_ident
from vornav.vor_demod.quality import gate
from vornav.vor_demod.vor import ChannelResult, analyse_channel

FS = 1_200_000.0


def angdiff(a, b):
    return (a - b + 180.0) % 360.0 - 180.0


def demod_one(radial, amp=0.10, noise=0.01, offset=0.0, seed=1, dwell=2.0, fs=FS, **kw):
    n = int(fs * dwell)
    raw = synth_iq([SimStation(offset_hz=offset, radial_deg=radial, amp=amp, **kw)], n, fs, noise_rms=noise, seed=seed)
    y = channelize(u8_to_complex(raw), fs, offset)
    return analyse_channel(y)


# ------------------------------------------------------------- simulator
def test_morse_helpers():
    assert morse_pattern("TIM") == "-/../--"
    s = ident_slots("E")  # dot (1 on) + 7 off
    assert s.tolist() == [1, 0, 0, 0, 0, 0, 0, 0]


def test_vor_audio_has_the_three_components():
    fs = 48_000
    t = np.arange(fs * 2) / fs
    m = vor_audio(t, 90.0, ident="TIM", ident_phase_s=0.0)
    spec = np.abs(np.fft.rfft(m * np.hanning(m.size)))
    f = np.fft.rfftfreq(m.size, 1 / fs)
    for target in (30.0, 1020.0, 9960.0):
        band = (f > target - 600) & (f < target + 600) if target > 5000 else (f > target - 3) & (f < target + 3)
        assert spec[band].max() > 0.05 * spec.max(), target


def test_u8_conversion_range():
    raw = bytes([0, 255, 128, 127])
    x = u8_to_complex(raw)
    assert x.dtype == np.complex64 and x.size == 2
    assert x[0].real == pytest.approx(-1.0) and x[0].imag == pytest.approx(1.0)


# ----------------------------------------------------------- channelizer
def test_mix_to_dc_matches_direct_exponential():
    rng = np.random.default_rng(0)
    x = (rng.standard_normal(50_000) + 1j * rng.standard_normal(50_000)).astype(np.complex64)
    fs, f = 1.2e6, 123_456.7
    ref = x * np.exp(-2j * np.pi * f * np.arange(x.size) / fs)
    assert np.max(np.abs(mix_to_dc(x, fs, f) - ref)) < 2e-4


def test_decimation_factor_checks():
    from vornav.vor_demod.channelizer import decimation_factor

    assert decimation_factor(2_400_000) == 50 and decimation_factor(1_200_000) == 25
    with pytest.raises(ValueError):
        decimation_factor(2_000_000)


# ------------------------------------------------------- bearing accuracy
@pytest.mark.parametrize("radial", [0.0, 12.5, 90.0, 137.5, 180.0, 271.0, 359.0])
def test_radial_accuracy_high_snr(radial):
    res = demod_one(radial)
    assert abs(angdiff(res.radial_deg, radial)) < 0.15, res
    assert res.mod30 == pytest.approx(0.30, abs=0.03)
    assert res.dev_hz == pytest.approx(480.0, abs=30.0)
    assert res.snr_db > 25


def test_radial_accuracy_with_carrier_offset():
    res = demod_one(200.0, offset=-2_000.0)  # transmitter crystal tolerance
    # the channel is mixed at 0 Hz, so the residual carrier offset is -2 kHz
    y = channelize(u8_to_complex(synth_iq([SimStation(-2_000.0, 200.0)], int(FS * 2), FS, noise_rms=0.01, seed=3)), FS, 0.0)
    res = analyse_channel(y)
    assert abs(angdiff(res.radial_deg, 200.0)) < 0.2
    assert res.carrier_offset_hz == pytest.approx(-2_000.0, abs=30.0)


def test_noise_degrades_gracefully_and_sigma_is_honest():
    """At lower SNR the error grows; the reported sigma must be the right order of magnitude."""
    errs, sigmas = [], []
    for seed in range(12):
        res = demod_one(75.0, amp=0.02, noise=0.01, seed=seed)  # ~20 dB SNR in 24 kHz
        errs.append(angdiff(res.radial_deg, 75.0))
        sigmas.append(res.sigma_deg)
        assert 15 < res.snr_db < 25
    rms = float(np.sqrt(np.mean(np.square(errs))))
    assert rms < 1.5  # still usable
    assert 0.2 < np.mean(sigmas) / max(rms, 1e-3) < 6.0  # honest to within a small factor


def test_bearing_sign_and_calibration_offset():
    n = int(FS * 2)
    raw = synth_iq([SimStation(0.0, 60.0)], n, FS, noise_rms=0.01, seed=5)
    y = channelize(u8_to_complex(raw), FS, 0.0)
    base = analyse_channel(y).radial_deg
    flipped = analyse_channel(y, sign=-1).radial_deg
    shifted = analyse_channel(y, cal_offset_deg=3.5).radial_deg
    assert abs(angdiff(flipped, -base)) < 1e-6
    assert abs(angdiff(shifted, base + 3.5)) < 1e-6


# ----------------------------------------------------------- quality gates
def test_gates_reject_bad_signals():
    cfg = DemodCfg()
    good = ChannelResult(90.0, 0.2, 0.30, 480.0, 25.0, 100.0, 60)
    assert gate(good, cfg) is None
    assert "SNR" in gate(ChannelResult(90, 0.2, 0.30, 480, 5.0, 0, 60), cfg)
    assert "30 Hz" in gate(ChannelResult(90, 0.2, 0.02, 480, 25.0, 0, 60), cfg)
    assert "deviation" in gate(ChannelResult(90, 0.2, 0.30, 100, 25.0, 0, 60), cfg)
    assert "offset" in gate(ChannelResult(90, 0.2, 0.30, 480, 25.0, 3000, 60), cfg)


def test_plain_carrier_is_not_accepted_as_vor():
    n = int(FS * 2)
    raw = synth_iq([SimStation(0.0, 0.0, m_var=0.0, m_ref=0.0)], n, FS, noise_rms=0.01, seed=2)
    hdr = IqBlock(seq=1, plan_seq=1, dongle="d", t_utc=0.0, center_hz=112.0e6, fs=FS, n_samples=n, gain_db=30, dwell_s=2.0,
                  expect=[ChannelExpect(freq_khz=112000)])
    out = DemodEngine(DemodCfg()).process(hdr, raw)
    assert out.radials == [] and len(out.rejects) == 1


# ------------------------------------------------- multi-station windows
def test_three_stations_in_one_window_plus_empty_channel():
    center = 112_000_000.0
    st = [
        SimStation(offset_hz=-300_000.0, radial_deg=33.0, amp=0.07, ident="AAA", ident_phase_s=1.0),
        SimStation(offset_hz=+100_000.0, radial_deg=212.0, amp=0.05),
        SimStation(offset_hz=+350_000.0, radial_deg=301.5, amp=0.04),
    ]
    n = int(FS * 2)
    raw = synth_iq(st, n, FS, noise_rms=0.008, seed=11)
    expect = [ChannelExpect(freq_khz=int((center + s.offset_hz) / 1e3)) for s in st]
    expect.append(ChannelExpect(freq_khz=int((center - 150_000.0) / 1e3)))  # nobody transmits here
    hdr = IqBlock(seq=1, plan_seq=1, dongle="d", t_utc=100.0, center_hz=center, fs=FS, n_samples=n, gain_db=30, dwell_s=2.0, expect=expect)
    out = DemodEngine(DemodCfg()).process(hdr, raw)
    got = {r.freq_khz: r for r in out.radials}
    assert set(got) == {e.freq_khz for e in expect[:3]}
    for s, e in zip(st, expect[:3]):
        assert abs(angdiff(got[e.freq_khz].bearing_mag_deg, s.radial_deg)) < 0.5, (s, got[e.freq_khz])
    assert [r.reason for r in out.rejects] == ["no carrier"]
    assert out.proc_s > 0


def test_channel_outside_usable_window_is_rejected():
    n = int(FS * 1)
    raw = synth_iq([], n, FS, noise_rms=0.01)
    hdr = IqBlock(seq=1, plan_seq=1, dongle="d", t_utc=0.0, center_hz=112e6, fs=FS, n_samples=n, gain_db=30, dwell_s=1.0,
                  expect=[ChannelExpect(freq_khz=112_590)])
    out = DemodEngine(DemodCfg()).process(hdr, raw)
    assert out.rejects[0].reason == "outside usable window"


def test_window_psd_finds_a_carrier():
    n = int(FS)
    raw = synth_iq([SimStation(250_000.0, 0.0)], n, FS, noise_rms=0.01)
    f, p = window_psd(u8_to_complex(raw), FS)
    assert abs(f[np.argmax(p)] - 250_000.0) < 500.0


# ----------------------------------------------------------------- ident
def test_ident_full_decode_from_audio():
    fs = FS_AUDIO
    t = np.arange(int(fs * 14)) / fs
    am = vor_audio(t, 10.0, ident="TIM", ident_period_s=9.0, ident_phase_s=1.0)
    am = am + 0.02 * np.random.default_rng(0).standard_normal(am.size)
    r = decode_ident(am, fs)
    assert r.text == "TIM", r
    assert abs(r.unit_s - 0.17) < 0.03


def test_ident_fragment_matching():
    fs = FS_AUDIO
    t = np.arange(int(fs * 14)) / fs
    am = vor_audio(t, 10.0, ident="TIM", ident_period_s=9.0, ident_phase_s=1.0)
    # a slice covering only the middle of one group ("../--": the end of T is cut off)
    frag = decode_ident(am[int(fs * 1.9): int(fs * 4.6)], fs)
    assert frag.symbols == "../--", frag
    assert frag.text is None  # not a complete group
    scores = match_ident(frag.symbols, ["TIM", "BCN", "ARD", "ABC"])
    assert "TIM" in scores and "ABC" not in scores and "BCN" not in scores
    # a fragment that is too short must not "confirm" anything
    assert match_ident("./--", ["TIM"]) == {}
    # and a complete group identifies uniquely
    full = decode_ident(am, fs)
    assert list(match_ident(full.symbols, ["TIM", "BCN", "ARD"])) == ["TIM"]


def test_ident_absent_gives_nothing():
    fs = FS_AUDIO
    t = np.arange(int(fs * 6)) / fs
    am = vor_audio(t, 10.0, ident="") + 0.02 * np.random.default_rng(1).standard_normal(t.size)
    r = decode_ident(am, fs)
    assert r.text is None and r.symbols == ""


def test_ident_through_the_whole_rf_chain():
    fs = 480_000.0  # keeps the long capture light
    n = int(fs * 14)
    # 1.2 s of silence before the group proves its start; the gap after it proves its end
    raw = synth_iq([SimStation(0.0, 140.0, amp=0.12, ident="BCN", ident_period_s=8.0, ident_phase_s=1.2)], n, fs, noise_rms=0.01, seed=4)
    hdr = IqBlock(seq=1, plan_seq=1, dongle="d", t_utc=0.0, center_hz=113e6, fs=fs, n_samples=n, gain_db=30, dwell_s=14.0,
                  expect=[ChannelExpect(freq_khz=113_000)], purpose="ident")
    out = DemodEngine(DemodCfg(), usable_fraction=0.7).process(hdr, raw)
    assert len(out.radials) == 1
    r = out.radials[0]
    assert abs(angdiff(r.bearing_mag_deg, 140.0)) < 0.2
    assert r.ident_text == "BCN"
    assert list(match_ident(r.ident_symbols, ["BCN", "TIM"])) == ["BCN"]
