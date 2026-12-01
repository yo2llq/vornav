"""The demodulator as a bus service: IQ block in, radial out."""

from __future__ import annotations

import threading
import time

import zmq

from vornav.common.bus import Publisher, Subscriber
from vornav.common.messages import T_HEARTBEAT, T_IQ_BLOCK, T_RADIAL, T_REJECT, ChannelExpect, IqBlock
from vornav.sim.vor_signal import SimStation, synth_iq
from vornav.vor_demod.__main__ import VorDemod


def test_demod_service_roundtrip(cfg):
    fs = cfg.sdr.sample_rate
    ctx = zmq.Context()
    cap = Publisher(ctx, cfg.general.run_dir, "sdr_capture_sdr0", sndhwm=3)
    svc = VorDemod(cfg, ctx=ctx)
    out = Subscriber(ctx, cfg.general.run_dir, ["vor_demod"], [T_RADIAL, T_REJECT, T_HEARTBEAT])
    th = threading.Thread(target=svc.run, daemon=True)
    th.start()
    time.sleep(0.4)

    n = int(fs * 2)
    center = 112_000_000.0
    raw = synth_iq([SimStation(+50_000.0, 123.0, amp=0.1)], n, fs, noise_rms=0.01, seed=9)
    hdr = IqBlock(seq=1, plan_seq=5, dongle="sdr0", t_utc=1000.0, center_hz=center, fs=fs, n_samples=n,
                  gain_db=30.0, dwell_s=2.0,
                  expect=[ChannelExpect(freq_khz=112_050), ChannelExpect(freq_khz=111_900)])
    cap.send(T_IQ_BLOCK, hdr, raw)

    radial = reject = heartbeat = None
    deadline = time.time() + 20
    while time.time() < deadline and not (radial and reject and heartbeat and heartbeat.info.get("blocks")):
        got = out.recv(200)
        if not got:
            continue
        topic, msg, _ = got
        if topic == T_RADIAL:
            radial = msg
        elif topic == T_REJECT:
            reject = msg
        elif topic == T_HEARTBEAT:
            heartbeat = msg
    svc.stop()
    th.join(5)

    assert radial is not None, "no radial published"
    assert heartbeat.name == "vor_demod"
    assert radial.freq_khz == 112_050 and radial.plan_seq == 5 and radial.dongle == "sdr0"
    assert abs(((radial.bearing_mag_deg - 123.0 + 180) % 360) - 180) < 0.3
    assert radial.t_utc == 1001.0  # midpoint of the dwell
    assert reject is not None and reject.freq_khz == 111_900 and reject.reason == "no carrier"
    assert heartbeat is not None and heartbeat.info["blocks"] >= 1 and heartbeat.info["realtime_margin"] > 0
    cap.close(); out.close(); ctx.term()


def test_workers_split_channels_without_overlap():
    """Two workers together must cover every channel exactly once."""
    from vornav.common.config import DemodCfg
    from vornav.vor_demod.engine import DemodEngine

    fs = 1_200_000.0
    center = 112_000_000.0
    n = int(fs * 2)
    stations = [SimStation(-300_000.0, 20.0, amp=0.06), SimStation(-100_000.0, 110.0, amp=0.06),
                SimStation(100_000.0, 200.0, amp=0.06), SimStation(300_000.0, 290.0, amp=0.06)]
    raw = synth_iq(stations, n, fs, noise_rms=0.008, seed=21)
    expect = [ChannelExpect(freq_khz=int((center + s.offset_hz) / 1e3)) for s in stations]
    hdr = IqBlock(seq=1, plan_seq=1, dongle="d", t_utc=0.0, center_hz=center, fs=fs, n_samples=n, gain_db=30, dwell_s=2.0, expect=expect)
    eng = DemodEngine(DemodCfg())
    a = eng.process(hdr, raw, worker=0, workers=2)
    b = eng.process(hdr, raw, worker=1, workers=2)
    fa = {r.freq_khz for r in a.radials}
    fb = {r.freq_khz for r in b.radials}
    assert fa.isdisjoint(fb) and fa | fb == {e.freq_khz for e in expect}
    assert len(fa) == 2 and len(fb) == 2
