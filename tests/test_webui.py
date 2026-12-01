import json
import time

import zmq
from starlette.testclient import TestClient

from vornav.common.messages import (T_AUX_STATE, T_CAP_STATUS, T_FIX, T_HEARTBEAT, T_NMEA_STATUS, T_RADIAL, T_TIME_STATUS,
                                    AuxState, CaptureStatus, Fix, FixStation, Heartbeat, NmeaStatus, RadialMeasurement,
                                    TimeStatus)
from vornav.webui.__main__ import WebService, make_app
from vornav.webui.state import State


def feed(st, cfg, names, now):
    for n in names:
        st.update(T_HEARTBEAT, Heartbeat(name=n, t_utc=now, pid=1, uptime_s=60, status="ok", info={"x": 1}), now)


def test_state_health_levels(cfg):
    cfg.sdr.dongles[0].name = "sdr0"
    st = State(cfg)
    now = time.time()
    feed(st, cfg, cfg.publisher_names(), now)
    st.update(T_FIX, Fix(t_utc=now, status="ok", lat=45.0, lon=21.0, hdop=2.0, n_used=3, dof=1, chi2=0.5,
                         stations=[FixStation(1, "ALF", 112600, 100.0, 0.1, 50.0, 1.5)]), now)
    st.update(T_NMEA_STATUS, NmeaStatus(t_utc=now, state="valid", port="/dev/ttyUSB0", baud=9600, tx_ok=True, time_trusted=True), now)
    st.update(T_TIME_STATUS, TimeStatus(t_utc=now, trusted=True, source="g3x"), now)
    s = st.snapshot(now)
    assert s["overall"] == "ok", s["health"]
    # a dead module and a broken serial port are faults
    s = st.snapshot(now + 20)
    assert s["overall"] == "err"
    assert any(h["what"] == "solver" for h in s["health"])
    st.update(T_NMEA_STATUS, NmeaStatus(t_utc=now, state="stopped", port="/dev/ttyUSB0", tx_ok=False, error="gone"), now + 20)
    assert any(h["what"] == "nmea" and h["level"] == "err" for h in st.snapshot(now + 20)["health"])


def test_untrusted_time_is_warning_not_fault(cfg):
    st = State(cfg)
    now = time.time()
    feed(st, cfg, cfg.publisher_names(), now)
    st.update(T_FIX, Fix(t_utc=now, status="ok", lat=1.0, lon=1.0, n_used=3), now)
    st.update(T_NMEA_STATUS, NmeaStatus(t_utc=now, state="valid", tx_ok=True), now)
    st.update(T_TIME_STATUS, TimeStatus(t_utc=now, trusted=False, note="free-running"), now)
    s = st.snapshot(now)
    assert s["overall"] == "warn" and any(h["what"] == "time" for h in s["health"])


def test_http_api(cfg):
    st = State(cfg)
    now = time.time()
    st.update(T_RADIAL, RadialMeasurement(dongle="d", plan_seq=0, t_utc=now, freq_khz=114300, bearing_mag_deg=90.0,
                                          sigma_deg=0.3, snr_db=20, mod30=0.3, dev_hz=480), now)
    st.update(T_CAP_STATUS, CaptureStatus(dongle="sdr0", t_utc=now, state="reading"), now)
    st.update(T_AUX_STATE, AuxState(t_utc=now, gps_valid=True, lat=45.0, lon=21.0), now)
    c = TestClient(make_app(st))
    j = c.get("/api/state").json()
    assert j["radials"][0]["freq_khz"] == 114300 and j["dongles"][0]["dongle"] == "sdr0"
    assert j["aux"]["gps_valid"] is True
    assert c.get("/healthz").text == "ok"
    html = c.get("/").text
    assert "VOR-Fix" in html and "/static/app.js" in html
    assert c.get("/static/app.js").status_code == 200 and c.get("/static/style.css").status_code == 200
    assert c.get("/api/spectrum").json() == {}


def test_sse_generator_emits_json(cfg):
    import asyncio

    st = State(cfg)
    app = make_app(st, push_hz=50)
    route = next(r for r in app.routes if getattr(r, "path", "") == "/api/stream")

    class Req:
        async def is_disconnected(self):
            return False

    async def first():
        resp = await route.endpoint(Req())
        it = resp.body_iterator.__aiter__()
        chunk = await it.__anext__()
        await it.aclose()
        return chunk

    chunk = asyncio.run(first())
    assert chunk.startswith("data: ") and json.loads(chunk[6:])["overall"] in ("ok", "warn", "err")


def test_service_collects_from_bus(cfg):
    import threading

    from vornav.common.bus import Publisher

    ctx = zmq.Context()
    svc = WebService(cfg, ctx=ctx, serve=False)
    pub = Publisher(ctx, cfg.general.run_dir, "solver")
    th = threading.Thread(target=svc.run, daemon=True)
    th.start()
    time.sleep(0.4)
    for _ in range(5):
        pub.send(T_FIX, Fix(t_utc=time.time(), status="ok", lat=45.0, lon=21.0, n_used=3))
        time.sleep(0.1)
    time.sleep(0.3)
    svc.stop(); th.join(5)
    assert svc.state.snapshot()["fix"]["lat"] == 45.0
    pub.close(); ctx.term()


def test_declination_csv_endpoint(cfg):
    from vornav.common.messages import T_DECL_CAL, DeclCal, DeclEstimate

    st = State(cfg)
    c = TestClient(make_app(st))
    assert c.get("/api/declinations.csv").status_code == 404
    st.update(T_DECL_CAL, DeclCal(t_utc=time.time(), samples=80, items=[
        DeclEstimate(1, "BRV", 114300, 5.5, "openaip", 2.5, 0.2, 80, 60.0),
        DeclEstimate(2, "CHR", 116100, 4.9, "openaip", 4.8, 2.0, 80, 50.0)]))
    r = c.get("/api/declinations.csv")
    assert r.status_code == 200 and "inflight" in r.headers["content-disposition"]
    assert "BRV,114.30,2.5,80" in r.text and "CHR,116.10,,80" in r.text  # scatter too large: no value
    assert c.get("/api/state").json()["decl"]["samples"] == 80
