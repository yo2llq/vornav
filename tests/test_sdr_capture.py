import sys
import threading
import time
import types

import numpy as np
import zmq

from tests.helpers import make_db
from vornav.common.bus import Publisher, Subscriber
from vornav.common.config import DongleCfg
from vornav.common.messages import (T_CAP_STATUS, T_IQ_BLOCK, T_SPECTRUM, T_TUNE_CMD, ChannelExpect, TuneCmd)
from vornav.sdr_capture.__main__ import SdrCapture, block_stats, spectrum_db
from vornav.sdr_capture.sources import RtlSdrSource
from vornav.sim.vor_signal import SimStation, synth_iq


def test_block_stats_and_spectrum():
    fs = 1.2e6
    raw = synth_iq([SimStation(100_000.0, 10.0, amp=0.2)], 300_000, fs, noise_rms=0.005)
    clip, level = block_stats(raw)
    assert clip == 0.0 and -30 < level < -5
    clipped = np.full(1000, 255, dtype=np.uint8).tobytes()
    assert block_stats(clipped)[0] == 1.0
    db = spectrum_db(raw)
    assert len(db) == 512
    k = int(np.argmax(db))
    assert abs((k / 512 - 0.5) * fs - 100_000.0) < 10_000  # the carrier shows up where it should


def start(cfg, dongle="sdr0"):
    ctx = zmq.Context()
    svc = SdrCapture(cfg, dongle, ctx=ctx)
    tuner = Publisher(ctx, cfg.general.run_dir, "tuner")
    out = Subscriber(ctx, cfg.general.run_dir, [f"sdr_capture_{dongle}"], [T_IQ_BLOCK, T_SPECTRUM, T_CAP_STATUS])
    th = threading.Thread(target=svc.run, daemon=True)
    th.start()
    time.sleep(0.5)
    return ctx, svc, tuner, out, th


def finish(ctx, svc, tuner, out, th):
    svc.stop(); th.join(10)
    tuner.close(); out.close(); ctx.term()


def collect(out, secs, want_blocks=1):
    got = {"blk": [], "spec": [], "st": []}
    t_end = time.time() + secs
    while time.time() < t_end and len(got["blk"]) < want_blocks:
        r = out.recv(100)
        if not r:
            continue
        if r[0] == T_IQ_BLOCK:
            got["blk"].append((r[1], r[2]))
        elif r[0] == T_SPECTRUM:
            got["spec"].append(r[1])
        else:
            got["st"].append(r[1])
    time.sleep(0.2)
    while True:
        r = out.recv(50)
        if not r:
            break
        if r[0] == T_CAP_STATUS:
            got["st"].append(r[1])
        elif r[0] == T_SPECTRUM:
            got["spec"].append(r[1])
    return got


def test_capture_with_sim_source(cfg):
    make_db(cfg.nav.db_path)
    cfg.sdr.settle_s = 0.05
    d = cfg.sdr.dongles[0]
    d.source, d.sim_speed = "sim", 20.0
    ctx, svc, tuner, out, th = start(cfg)
    cmd = TuneCmd(seq=77, dongle="sdr0", center_hz=114_000_000.0, dwell_s=2.0, purpose="scan",
                  expect=[ChannelExpect(114300)])
    for _ in range(3):  # the tuner resends: only one capture may result
        tuner.send(T_TUNE_CMD, cmd)
        time.sleep(0.05)
    tuner.send(T_TUNE_CMD, TuneCmd(seq=78, dongle="other", center_hz=1e8, dwell_s=1.0))
    got = collect(out, 10, want_blocks=1)
    time.sleep(1.0)
    got2 = collect(out, 1, want_blocks=1)
    finish(ctx, svc, tuner, out, th)
    assert len(got["blk"]) == 1 and not got2["blk"]
    hdr, raw = got["blk"][0]
    assert hdr.plan_seq == 77 and hdr.dongle == "sdr0" and hdr.center_hz == 114e6
    assert hdr.n_samples == 2_400_000 and len(raw) == 2 * hdr.n_samples and hdr.dwell_s == 2.0
    assert hdr.expect[0].freq_khz == 114300 and abs(hdr.t_utc - time.time()) < 30
    assert got["spec"] and len(got["spec"][0].bins_db) == 512
    assert any(s.state == "idle" and s.plan_seq == 77 and s.blocks == 1 for s in got["st"])


def test_missing_source_reports_error_and_recovers(cfg):
    d = cfg.sdr.dongles[0]
    d.source, d.iq_file = "iqfile", "/nonexistent.iq"
    ctx, svc, tuner, out, th = start(cfg)
    got = collect(out, 2.5, want_blocks=99)
    assert any(s.state == "error" and "nonexistent" in s.error for s in got["st"])
    assert svc.status == "degraded"
    finish(ctx, svc, tuner, out, th)


class FakeRtl:
    log: list = []
    fail_next = False

    def __init__(self, device_index=0):
        FakeRtl.log.append(("open", device_index))
        self._cf = 0.0

    sample_rate = property(lambda s: 0, lambda s, v: FakeRtl.log.append(("fs", v)))
    freq_correction = property(lambda s: 0, lambda s, v: FakeRtl.log.append(("ppm", v)))
    gain = property(lambda s: 0, lambda s, v: FakeRtl.log.append(("gain", v)))
    center_freq = property(lambda s: 0, lambda s, v: FakeRtl.log.append(("fc", v)))

    def read_bytes(self, n):
        FakeRtl.log.append(("read", n))
        if FakeRtl.fail_next:
            FakeRtl.fail_next = False
            raise OSError("usb_bulk_read failed")
        return bytes([127, 128]) * (n // 2)

    def close(self):
        FakeRtl.log.append(("close",))


def test_rtlsdr_source_driver_sequence_and_recovery(monkeypatch):
    mod = types.ModuleType("rtlsdr")
    mod.RtlSdr = FakeRtl
    monkeypatch.setitem(sys.modules, "rtlsdr", mod)
    FakeRtl.log = []
    src = RtlSdrSource(1.2e6, DongleCfg(device_index=2, ppm=1.0), 28.0)
    src.request(113.4e6, 1000, 400, 0.0)
    blk = None
    for _ in range(100):
        blk = src.poll()
        if blk:
            break
        time.sleep(0.02)
    assert blk is not None and len(blk.raw) == 2000 and blk.center_hz == 113.4e6 and blk.gain_db == 28.0
    names = [x[0] for x in FakeRtl.log]
    assert names[:1] == ["open"] and ("fs", 1.2e6) in FakeRtl.log and ("gain", 28.0) in FakeRtl.log
    assert FakeRtl.log.index(("read", 800)) < FakeRtl.log.index(("read", 2000))  # settle discarded first
    # a USB error is reported, the device is closed and reopened by the next request
    FakeRtl.fail_next = True
    src.request(113.4e6, 1000, 0, 0.0)
    for _ in range(100):
        if src.error:
            break
        time.sleep(0.02)
    assert "usb_bulk_read" in src.error and ("close",) in FakeRtl.log
    src.stop_ev.wait(0)  # back-off is 3 s; wait for it, then the next request must succeed
    time.sleep(3.2)
    src.request(113.4e6, 1000, 0, 0.0)
    blk = None
    for _ in range(150):
        blk = src.poll()
        if blk:
            break
        time.sleep(0.02)
    assert blk is not None and src.error == ""
    src.close()
