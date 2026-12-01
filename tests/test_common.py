"""Unit tests for vornav.common: config, messages, bus, service, geodesy."""

from __future__ import annotations

import threading
import time

import numpy as np
import pytest
import zmq

from vornav.common import geo
from vornav.common.bus import Publisher, RpcClient, RpcServer, Subscriber
from vornav.common.config import Config, load_config
from vornav.common.messages import (
    T_FIX,
    T_HEARTBEAT,
    T_IQ_BLOCK,
    T_VOR_SET,
    ChannelExpect,
    Fix,
    FixStation,
    Heartbeat,
    IqBlock,
    SetItem,
    StationRef,
    VorSet,
    pack,
    unpack,
)
from vornav.common.service import Service


# ------------------------------------------------------------------ config
def test_default_config_is_valid():
    cfg = Config()
    cfg.validate()
    assert cfg.sdr.sample_rate == 1_200_000.0
    assert cfg.nmea.baud == 9600
    assert "vor_demod" in cfg.publisher_names()
    cfg.demod.workers = 3
    assert cfg.demod_names() == ["vor_demod_0", "vor_demod_1", "vor_demod_2"]
    assert "vor_demod_2" in cfg.publisher_names() and "vor_demod" not in cfg.publisher_names()


def test_load_config_overrides(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text(
        """
[nmea]
device = "/dev/serial0"
baud = 19200
[[sdr.dongles]]
name = "a"
source = "sim"
[[sdr.dongles]]
name = "b"
source = "iqfile"
"""
    )
    cfg = load_config(str(f))
    assert cfg.nmea.device == "/dev/serial0" and cfg.nmea.baud == 19200
    assert [d.name for d in cfg.sdr.dongles] == ["a", "b"]
    assert cfg.capture_names() == ["sdr_capture_a", "sdr_capture_b"]


def test_unknown_key_is_rejected(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text("[nmea]\nbadrate = 5\n")
    with pytest.raises(ValueError, match="unknown key"):
        load_config(str(f))


def test_wrong_type_is_rejected(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text('[nmea]\nbaud = "fast"\n')
    with pytest.raises(TypeError):
        load_config(str(f))


def test_sample_rate_must_divide_by_48k(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text("[sdr]\nsample_rate = 2000000\n")
    with pytest.raises(ValueError, match="48000"):
        load_config(str(f))


def test_shipped_config_is_valid():
    import os

    path = os.path.join(os.path.dirname(__file__), "..", "config", "vornav.toml")
    if os.path.exists(path):
        load_config(path)


# ---------------------------------------------------------------- messages
def test_message_roundtrip_nested():
    st = StationRef(id=1, ident="TIM", name="Timisoara", type="VOR-DME", freq_khz=112600, lat=45.8, lon=21.3, var_deg=5.0)
    vs = VorSet(t_utc=10.0, items=[SetItem(freq_khz=112600, t_utc=9.0, age_s=1.0, bearing_mag_deg=123.4, sigma_deg=0.5, snr_db=30.0, candidates=[st])])
    out = unpack(T_VOR_SET, pack(vs))
    assert isinstance(out, VorSet)
    assert out.items[0].candidates[0].ident == "TIM"
    assert out.items[0].candidates[0].var_deg == 5.0


def test_message_optional_none_survives():
    fx = Fix(t_utc=1.0, status="none", reason="no radials")
    out = unpack(T_FIX, pack(fx))
    assert out.lat is None and out.status == "none" and out.stations == []


def test_unknown_fields_are_ignored():
    import msgpack

    payload = msgpack.packb({"name": "x", "t_utc": 1.0, "future_field": 99})
    hb = unpack(T_HEARTBEAT, payload)
    assert isinstance(hb, Heartbeat) and hb.name == "x"


# --------------------------------------------------------------------- bus
def test_pubsub_with_binary_blob(run_dir):
    ctx = zmq.Context()
    pub = Publisher(ctx, run_dir, "cap")
    sub = Subscriber(ctx, run_dir, ["cap"], [T_IQ_BLOCK])
    time.sleep(0.3)  # slow-joiner
    hdr = IqBlock(seq=1, plan_seq=7, dongle="d", t_utc=1.0, center_hz=1.1e8, fs=1.2e6, n_samples=4, gain_db=30.0, dwell_s=2.0, expect=[ChannelExpect(freq_khz=112600, station_ids=[3])])
    blob = bytes(range(8))
    pub.send(T_IQ_BLOCK, hdr, blob)
    got = sub.recv(1000)
    assert got is not None
    topic, msg, data = got
    assert topic == T_IQ_BLOCK and msg.plan_seq == 7 and msg.expect[0].station_ids == [3]
    assert data == blob
    pub.close(); sub.close(); ctx.term()


def test_subscriber_can_connect_before_publisher_exists(run_dir):
    ctx = zmq.Context()
    sub = Subscriber(ctx, run_dir, ["late"], [T_FIX])
    time.sleep(0.1)
    pub = Publisher(ctx, run_dir, "late")
    got = None
    for _ in range(40):  # keep publishing until the connection is up
        pub.send(T_FIX, Fix(t_utc=2.0, status="ok", lat=45.0, lon=21.0))
        got = sub.recv(100)
        if got:
            break
    assert got is not None and got[1].lat == 45.0
    pub.close(); sub.close(); ctx.term()


def test_topic_filtering(run_dir):
    ctx = zmq.Context()
    pub = Publisher(ctx, run_dir, "p")
    sub = Subscriber(ctx, run_dir, ["p"], [T_FIX])
    time.sleep(0.3)
    pub.send(T_HEARTBEAT, Heartbeat(name="x", t_utc=1.0))
    pub.send(T_FIX, Fix(t_utc=1.0, status="none"))
    got = sub.recv(1000)
    assert got is not None and got[0] == T_FIX
    assert sub.recv(100) is None
    pub.close(); sub.close(); ctx.term()


def test_rpc_roundtrip_and_timeout(run_dir):
    ctx = zmq.Context()
    srv = RpcServer(ctx, run_dir, "svc")
    cli = RpcClient(ctx, run_dir, "svc", timeout_ms=300)
    stop = threading.Event()
    paused = threading.Event()
    paused.set()  # server starts paused: it does not answer

    def serve():
        while not stop.is_set():
            if paused.is_set():
                time.sleep(0.02)
                continue
            req = srv.poll_request(50)
            if req is not None:
                srv.reply({"echo": req["x"]})

    t = threading.Thread(target=serve)
    t.start()
    # nobody answers: the client must time out instead of hanging
    assert cli.call({"x": 6}) is None
    # server comes back (it will first see the stale request, then the new one)
    paused.clear()
    assert cli.call({"x": 7}) == {"echo": 7}
    assert cli.call({"x": 8}) == {"echo": 8}
    stop.set()
    t.join()
    srv.close(); cli.close(); ctx.term()


# ----------------------------------------------------------------- service
class Echo(Service):
    def __init__(self, cfg, ctx=None):
        super().__init__("echo", cfg, sources=["echo"], topics=[T_HEARTBEAT], ctx=ctx)
        self.seen = []
        self.ticks = 0

    def on_message(self, topic, msg, blob):
        self.seen.append(msg)

    def on_tick(self, now):
        self.ticks += 1

    def info(self):
        return {"ticks": self.ticks}


def test_service_heartbeat_and_loop(cfg):
    svc = Echo(cfg)  # subscribes to its own heartbeats
    t = threading.Thread(target=svc.run, daemon=True)
    t.start()
    deadline = time.time() + 5
    while time.time() < deadline and len(svc.seen) < 3:
        time.sleep(0.05)
    svc.stop()
    t.join(3)
    assert not t.is_alive()
    assert len(svc.seen) >= 3
    hb = svc.seen[-1]
    assert hb.name == "echo" and hb.info["ticks"] > 0 and hb.pid > 0


class Boom(Service):
    def __init__(self, cfg):
        super().__init__("boom", cfg, sources=["boom"], topics=[T_HEARTBEAT])
        self.n = 0

    def on_message(self, topic, msg, blob):
        self.n += 1
        raise RuntimeError("bad handler")


def test_service_survives_handler_exception(cfg):
    svc = Boom(cfg)
    time.sleep(0.2)
    for _ in range(30):
        svc.step(50)
        if svc.n >= 2:
            break
    assert svc.n >= 2  # kept running after the first exception
    svc.sub.close(); svc.pub.close(); svc.ctx.term()


# ------------------------------------------------------------------- geo
def test_inverse_forward_consistent():
    az, d = geo.inverse(45.0, 21.0, 46.0, 22.0)
    lat, lon = geo.forward(45.0, 21.0, az, d)
    assert abs(lat - 46.0) < 1e-7 and abs(lon - 22.0) < 1e-7
    assert 0 <= az < 360 and 130_000 < d < 150_000


def test_true_radial_conversion():
    assert geo.true_radial(100.0, 5.0) == pytest.approx(105.0)  # east variation: true = mag + var
    assert geo.true_radial(358.0, 5.0) == pytest.approx(3.0)
    assert geo.true_radial(100.0, None) is None
    assert geo.true_radial(100.0, None, aligned_true_north=True) == pytest.approx(100.0)
    assert geo.mag_radial_from_true(105.0, 5.0) == pytest.approx(100.0)


def test_radio_horizon():
    assert geo.radio_horizon_nm(10_000, 0) == pytest.approx(123.0)
    assert geo.radio_horizon_nm(4_000, 400) == pytest.approx(1.23 * (63.2456 + 20.0), rel=1e-3)


def test_intersect_radials_finds_aircraft():
    ac = (45.5, 21.5)
    s1, s2 = (46.2, 20.6), (44.8, 20.7)  # roughly 90 degrees apart as seen from the aircraft
    b1, _ = geo.inverse(*s1, *ac)
    b2, _ = geo.inverse(*s2, *ac)
    lat, lon = geo.intersect_radials(*s1, b1, *s2, b2)
    assert geo.distance_nm(lat, lon, *ac) < 1.0
    # stations on opposite sides give anti-parallel radials: no usable crossing
    s3 = (44.9, 22.4)
    b3, _ = geo.inverse(*s3, *ac)
    assert geo.intersect_radials(*s1, b1, *s3, b3) is None


def test_intersect_rejects_parallel_and_reciprocal():
    assert geo.intersect_radials(45.0, 21.0, 90.0, 45.1, 21.0, 90.0) is None
    # crossing exists only on the reciprocal side of station 1
    assert geo.intersect_radials(45.0, 21.0, 270.0, 45.0, 23.0, 360.0) is None
