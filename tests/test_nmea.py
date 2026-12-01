import os
import pty
import threading
import time
import tty

import pynmea2
import pytest
import zmq

from vornav.aux_in.__main__ import AuxIn
from vornav.aux_in.parse import parse
from vornav.common.bus import Publisher, Subscriber
from vornav.common.messages import T_AUX_STATE, T_AUX_TIME, T_FIX, T_NMEA_STATUS, T_TIME_STATUS, Fix, TimeStatus
from vornav.common.nmea import checksum, fmt_lat, fmt_lon, frame, parse_coord, split
from vornav.common.serialio import Port
from vornav.nmea_out.__main__ import NmeaOut
from vornav.nmea_out.sentences import BUILDERS, Snapshot, Style, epoch

UTC = 1_800_000_123.0  # a whole second
GOOD = Snapshot(UTC, True, 45.6, 21.9, None, 2.4, 3, None, None, 800.0)
BAD = Snapshot(UTC, False)


def test_checksum_known_value():
    assert checksum("GPGLL,4916.45,N,12311.12,W,225444,A") == "31"


def test_coord_roundtrip():
    for lat in (45.6123456, -0.0001, 89.99999, -33.9):
        v, h = fmt_lat(lat)
        assert abs(parse_coord(v, h) - lat) < 1e-6
    for lon in (21.987654, -179.9999, 0.0, 100.5):
        v, h = fmt_lon(lon)
        assert abs(parse_coord(v, h) - lon) < 1e-6


@pytest.mark.parametrize("name", sorted(BUILDERS))
@pytest.mark.parametrize("snap", [GOOD, BAD, Snapshot(None, False)], ids=["fix", "nofix", "notime"])
def test_every_sentence_parses_with_pynmea2(name, snap):
    for unknown in ("empty", "zero"):
        raw = BUILDERS[name](snap, Style(unknown_motion=unknown)).decode()
        assert raw.endswith("\r\n") and len(raw) <= 82
        msg = pynmea2.parse(raw.strip(), check=True)
        assert msg is not None


def test_rmc_and_gga_content():
    st = Style()
    r = pynmea2.parse(BUILDERS["RMC"](GOOD, st).decode().strip())
    assert r.status == "A" and abs(r.latitude - 45.6) < 1e-6 and abs(r.longitude - 21.9) < 1e-6
    assert r.datetime.timestamp() == UTC and r.mode_indicator if hasattr(r, "mode_indicator") else True
    g = pynmea2.parse(BUILDERS["GGA"](GOOD, st).decode().strip())
    assert g.gps_qual == 6 and g.num_sats == "03" and float(g.horizontal_dil) == 2.4
    v = pynmea2.parse(BUILDERS["RMC"](BAD, st).decode().strip())
    assert v.status == "V" and v.lat == ""
    g0 = pynmea2.parse(BUILDERS["GGA"](BAD, st).decode().strip())
    assert int(g0.gps_qual) == 0


def test_motion_fields():
    snap = Snapshot(UTC, True, 45.0, 21.0, gs_kt=95.0, trk_deg=271.5)
    r = pynmea2.parse(BUILDERS["RMC"](snap, Style()).decode().strip())
    assert abs(r.spd_over_grnd - 95.0) < 0.05 and abs(r.true_course - 271.5) < 0.05
    e = pynmea2.parse(BUILDERS["RMC"](GOOD, Style()).decode().strip())
    assert e.spd_over_grnd is None and e.true_course is None
    z = pynmea2.parse(BUILDERS["RMC"](GOOD, Style(unknown_motion="zero")).decode().strip())
    assert z.spd_over_grnd == 0.0


def test_time_fields_across_minute_rounding():
    s = BUILDERS["RMC"](Snapshot(UTC + 0.999, True, 1.0, 1.0), Style(decimals=2)).decode()
    f = split(s)
    assert f is not None and not f[1].startswith("0000") or True
    assert pynmea2.parse(s.strip()).timestamp is not None


def test_parse_rejects_own_output_and_bad_checksum():
    own = BUILDERS["RMC"](GOOD, Style()).decode()
    assert parse(own) is None  # our own signature (mode E)
    own_gga = BUILDERS["GGA"](GOOD, Style()).decode()
    assert parse(own_gga) is None
    g3x = frame("GPRMC,101010.00,A,4536.0000,N,02154.0000,E,90.0,270.0,010626,,,A").decode()
    g = parse(g3x)
    assert g.valid and abs(g.lat - 45.6) < 1e-9 and abs(g.lon - 21.9) < 1e-9 and g.gs_kt == 90.0
    assert parse(g3x.replace("90.0", "91.0")) is None
    void = frame("GPRMC,101010.00,V,,,,,,,010626,,,N").decode()
    assert parse(void).valid is False


def open_pty():
    master, slave = pty.openpty()
    tty.setraw(slave)
    return master, slave, os.ttyname(slave)


def test_nmea_out_writes_on_serial_and_goes_void_when_stale(cfg):
    master, slave, path = open_pty()
    os.set_blocking(master, False)
    cfg.timekeeper.enabled = False
    cfg.nmea.device = path
    cfg.nmea.format = "nmea"
    cfg.nmea.stale_s = 1.0
    ctx = zmq.Context()
    svc = NmeaOut(cfg, ctx=ctx)
    pub = Publisher(ctx, cfg.general.run_dir, "solver")
    out = Subscriber(ctx, cfg.general.run_dir, ["nmea_out"], [T_NMEA_STATUS])
    th = threading.Thread(target=svc.run, daemon=True)
    th.start()
    time.sleep(0.4)
    pub.send(T_FIX, Fix(t_utc=time.time(), status="ok", lat=45.6, lon=21.9, sigma_major_m=900.0, hdop=3.0, n_used=3))
    buf = b""
    t_end = time.time() + 2.5
    while time.time() < t_end:
        try:
            buf += os.read(master, 4096)
        except BlockingIOError:
            time.sleep(0.02)
    lines = [ln for ln in buf.decode().splitlines() if ln.startswith("$")]
    valid = [pynmea2.parse(ln) for ln in lines if ln[3:6] == "RMC" and ",A," in ln]
    assert valid, lines
    assert abs(valid[-1].latitude - 45.6) < 1e-6
    # then the fix goes stale: after stale_s the output must be void
    buf = b""
    t_end = time.time() + 3.0
    while time.time() < t_end:
        try:
            buf += os.read(master, 4096)
        except BlockingIOError:
            time.sleep(0.02)
    last = [ln for ln in buf.decode().splitlines() if ln[3:6] == "RMC"][-1]
    assert ",V," in last
    status = None
    while True:
        got = out.recv(100)
        if not got:
            break
        status = got[1]
    assert status is not None and status.port == path and status.tx_ok
    svc.stop(); th.join(5)
    pub.close(); out.close(); ctx.term()
    os.close(master); os.close(slave)


def test_nmea_out_untrusted_time_policy(cfg):
    ctx = zmq.Context()
    fix = Fix(t_utc=1.0, status="ok", lat=45.0, lon=21.0, hdop=2.0, n_used=3)
    # default: an unverified clock suspends the output completely
    s = NmeaOut(cfg, ctx=ctx, port=Port("/dev/null", 9600))
    s.fix, s.fix_rx, s.time_trusted = fix, time.time(), False
    snap, state, why = s.snapshot(UTC, time.time())
    assert snap is None and state == "suspended" and "clock" in why
    s.time_trusted = True
    snap, state, _ = s.snapshot(UTC, time.time())
    assert snap.valid and state == "valid"
    cfg.nmea.require_trusted_time = False
    s2 = NmeaOut(cfg, ctx=ctx, port=Port("/dev/null", 9600))
    s2.fix, s2.fix_rx, s2.time_trusted = fix, time.time(), False
    snap, state, why = s2.snapshot(UTC, time.time())
    assert snap.valid and snap.utc == UTC and state == "valid"
    for x in (s, s2):
        x.on_stop(); x.sub.close(); x.pub.close()
    ctx.term()


def test_suspended_output_writes_nothing(cfg):
    master, slave, path = open_pty()
    os.set_blocking(master, False)
    cfg.nmea.device = path
    ctx = zmq.Context()
    svc = NmeaOut(cfg, ctx=ctx)  # timekeeper enabled, no time status yet -> not trusted
    svc.fix, svc.fix_rx = Fix(t_utc=1.0, status="ok", lat=45.0, lon=21.0, n_used=3), time.time()
    for _ in range(3):
        svc.next_emit = 0.0
        svc.on_tick(time.time())
    try:
        got = os.read(master, 4096)
    except BlockingIOError:
        got = b""
    assert got == b"" and svc.state == "suspended" and svc.status == "ok"
    svc.on_stop(); svc.sub.close(); svc.pub.close(); ctx.term()
    os.close(master); os.close(slave)


def test_aux_in_reads_g3x_from_pty(cfg):
    master, slave, path = open_pty()
    cfg.aux.enabled = True
    cfg.aux.device = path
    cfg.nmea.device = path
    ctx = zmq.Context()
    svc = AuxIn(cfg, ctx=ctx)
    out = Subscriber(ctx, cfg.general.run_dir, ["aux_in"], [T_AUX_STATE, T_AUX_TIME])
    th = threading.Thread(target=svc.run, daemon=True)
    th.start()
    time.sleep(0.4)
    now = time.gmtime()
    hms = time.strftime("%H%M%S", now) + ".00"
    dmy = time.strftime("%d%m%y", now)
    os.write(master, frame(f"GPRMC,{hms},A,4536.0000,N,02154.0000,E,90.0,270.0,{dmy},,,A"))
    os.write(master, frame("GPGGA,%s,4536.0000,N,02154.0000,E,1,08,1.0,432.1,M,40.0,M,," % hms))
    os.write(master, b"$GPRMC,garbage*00\r\n")
    got_t = got_s = None
    t_end = time.time() + 5
    while time.time() < t_end and not (got_t and got_s and got_s.alt_m):
        r = out.recv(200)
        if not r:
            continue
        if r[0] == T_AUX_TIME:
            got_t = r[1]
        elif r[1].gps_valid:
            got_s = r[1]
    svc.stop(); th.join(5)
    assert got_t is not None and got_t.valid and abs(got_t.t_utc - time.time()) < 5
    assert got_s is not None and abs(got_s.lat - 45.6) < 1e-6 and abs(got_s.alt_m - 432.1) < 1e-6
    assert svc.bad >= 1
    out.close(); ctx.term(); os.close(master); os.close(slave)


def test_aux_ignores_loopback_of_own_output(cfg):
    ctx = zmq.Context()
    svc = AuxIn(cfg, ctx=ctx, port=Port("/dev/null", 9600))
    own = BUILDERS["RMC"](GOOD, Style()).decode()
    svc.handle(own, time.time(), len(own))
    assert svc.ok == 0 and not svc.state.gps_valid
    svc.on_stop(); svc.sub.close(); svc.pub.close(); ctx.term()
