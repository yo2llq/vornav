"""Tuner + navdb on the bus with a fake capture module answering like the real one."""

import threading
import time

import zmq

from tests.helpers import TEST_STATIONS, make_db
from vornav.common.bus import Publisher, Subscriber
from vornav.common.messages import (T_CAP_STATUS, T_REJECT, T_TUNE_CMD, T_TUNE_PLAN, CaptureStatus, RadialReject, TuneCmd)
from vornav.navdb.__main__ import NavDbService
from vornav.tuner.__main__ import Tuner


class FakeCapture(threading.Thread):
    def __init__(self, ctx, cfg, name="sdr0", delay=0.05, ignore_first=0):
        super().__init__(daemon=True)
        self.pub = Publisher(ctx, cfg.general.run_dir, f"sdr_capture_{name}")
        self.sub = Subscriber(ctx, cfg.general.run_dir, ["tuner"], [T_TUNE_CMD])
        self.name, self.delay = name, delay
        self.cmds: list[TuneCmd] = []
        self.ignore = ignore_first
        self.blocks = 0
        self.last_seq = -1
        self.stop_ev = threading.Event()

    def run(self):
        while not self.stop_ev.is_set():
            got = self.sub.recv(50)
            if got and got[1].dongle == self.name:
                cmd = got[1]
                if self.ignore > 0:
                    self.ignore -= 1
                    self.cmds.append(cmd)
                    continue
                if cmd.seq <= self.last_seq:
                    self.cmds.append(cmd)
                    continue
                self.last_seq = cmd.seq
                self.cmds.append(cmd)
                time.sleep(self.delay)
                self.blocks += 1
            self.pub.send(T_CAP_STATUS, CaptureStatus(dongle=self.name, t_utc=time.time(), state="idle", plan_seq=self.last_seq,
                                                      blocks=self.blocks))

    def stop(self):
        self.stop_ev.set()
        self.join(3)
        self.pub.close()
        self.sub.close()


def run_tuner(cfg, secs, setup=None, **cap_kw):
    make_db(cfg.nav.db_path)
    cfg.tuner.dwell_s = 0.2
    cfg.sdr.settle_s = 0.0
    cfg.tuner.resend_after_s = 0.3
    ctx = zmq.Context()
    nav = NavDbService(cfg, ctx=ctx)
    tun = Tuner(cfg, ctx=ctx)
    cap = FakeCapture(ctx, cfg, **cap_kw)
    plans = Subscriber(ctx, cfg.general.run_dir, ["tuner"], [T_TUNE_PLAN])
    rej = Publisher(ctx, cfg.general.run_dir, "vor_demod")
    ths = [threading.Thread(target=s.run, daemon=True) for s in (nav, tun)]
    cap.start()
    for t in ths:
        t.start()
    time.sleep(0.5)
    if setup:
        setup(tun, rej)
    got = []
    t_end = time.time() + secs
    while time.time() < t_end:
        r = plans.recv(100)
        if r:
            got.append(r[1])
    nav.stop(); tun.stop()
    for t in ths:
        t.join(5)
    cap.stop()
    for x in (rej, plans):
        x.close()
    ctx.term()
    return tun, cap, got


def test_survey_without_position_scans_all_database_frequencies(cfg):
    tun, cap, plans = run_tuner(cfg, 3.0)
    assert plans and plans[0].mode == "survey"
    want = {s["freq_khz"] for s in TEST_STATIONS}
    seen = {e.freq_khz for c in cap.cmds for e in c.expect}
    assert seen == want
    assert len({c.seq for c in cap.cmds}) > len(want) // 2
    # centres never put a channel on the DC spur or outside the usable band
    for c in cap.cmds:
        for e in c.expect:
            off = abs(e.freq_khz * 1e3 - c.center_hz)
            assert cfg.sdr.dc_guard_khz * 1e3 <= off <= cfg.sdr.sample_rate * cfg.sdr.usable_fraction / 2


def test_track_mode_with_position_selects_nearby_stations(cfg):
    cfg.nav.initial_lat, cfg.nav.initial_lon = 45.6, 21.9
    tun, cap, plans = run_tuner(cfg, 3.0)
    assert plans and plans[0].mode == "track"
    seen = {e.freq_khz for c in cap.cmds for e in c.expect}
    assert 112600 in seen and 114300 in seen and 116100 in seen
    assert all(c.purpose in ("scan", "ident") for c in cap.cmds)


def test_resends_until_capture_accepts(cfg):
    cfg.nav.initial_lat, cfg.nav.initial_lon = 45.6, 21.9
    tun, cap, plans = run_tuner(cfg, 3.0, ignore_first=2)
    first = cap.cmds[0].seq
    assert sum(1 for c in cap.cmds if c.seq == first) >= 3  # sent, resent, accepted


def test_dead_station_is_set_aside_and_replanned(cfg):
    cfg.nav.initial_lat, cfg.nav.initial_lon = 45.6, 21.9
    cfg.tuner.dead_after = 2

    def kill(tun, rej):
        for _ in range(3):
            rej.send(T_REJECT, RadialReject("sdr0", time.time(), 116100, "no carrier"))
            time.sleep(0.1)

    tun, cap, plans = run_tuner(cfg, 2.5, setup=kill)
    assert 116100 in tun.dead
    late = [e.freq_khz for c in cap.cmds[-6:] for e in c.expect]
    assert 116100 not in late


def test_ident_dwell_for_unconfirmed_station(cfg):
    from vornav.common.messages import SetItem, StationRef, VorSet

    cfg.nav.initial_lat, cfg.nav.initial_lon = 45.6, 21.9
    cfg.tuner.ident_interval_s = 0.5
    cfg.tuner.ident_dwell_s = 0.4

    def feed(tun, rej):
        ref = StationRef(id=1, ident="BRV", name="", type="", freq_khz=114300, lat=46.6, lon=22.5)
        ref2 = StationRef(id=2, ident="XXX", name="", type="", freq_khz=114300, lat=40.0, lon=20.0)
        tun.on_message("vor.set", VorSet(t_utc=0, items=[SetItem(114300, 0, 0, 0, 0.3, 20, candidates=[ref, ref2])]), None)
        tun.last_ident = 0.0

    tun, cap, plans = run_tuner(cfg, 3.0, setup=feed)
    ids = [c for c in cap.cmds if c.purpose == "ident"]
    assert ids and all(114300 in [e.freq_khz for e in c.expect] for c in ids)
