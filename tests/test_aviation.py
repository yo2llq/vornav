import os
import pty
import threading
import time
import tty

import zmq

from vornav.common.bus import Publisher
from vornav.common.messages import T_FIX, Fix
from vornav.nmea_out import aviation
from vornav.nmea_out.__main__ import NmeaOut
from vornav.nmea_out.sentences import Snapshot


def test_frame_layout_matches_the_format():
    f = aviation.frame(Snapshot(0.0, True, 45.6, 21.9, gs_kt=95.4, trk_deg=275.0), mag_var_deg=6.1)
    assert f.startswith(b"\x02z-----\r\nAN 45 3600\r\nBE 021 5400\r\n") and f.endswith(b"w01\x40\r\n\x03")
    lines = f[1:-1].split(b"\r\n")
    assert lines[3] == b"C269" and lines[4] == b"D095"  # 275 true - 6.1 E = 268.9 -> 269 magnetic
    assert b"QE061" in lines and b"S-----" in lines and b"T---------" in lines and b"l------" in lines
    for ln in lines[:-1]:
        if ln and not ln.startswith(b"w"):
            ln.decode("ascii")  # printable only


def test_roundtrip_and_hemispheres():
    for lat, lon in [(45.6123, 21.987), (-33.9, -70.65), (0.00001, -0.00001), (59.999999, 179.999999)]:
        p = aviation.parse(aviation.frame(Snapshot(0.0, True, lat, lon), None))
        assert p["valid"] and abs(p["lat"] - lat) < 1.0 / 6000 and abs(p["lon"] - lon) < 1.0 / 6000
        assert p["track_mag"] is None and p["gs_kt"] is None and p["mag_var"] is None


def test_invalid_frame_is_flagged_with_dashes():
    p = aviation.parse(aviation.frame(Snapshot(0.0, False), 5.0))
    assert not p["valid"] and p["lat"] is None and p["lon"] is None
    assert p["records"]["S"] == "----N"


def test_service_sends_aviation_frames_on_serial(cfg):
    master, slave = pty.openpty()
    tty.setraw(slave)
    os.set_blocking(master, False)
    cfg.timekeeper.enabled = False  # clock counts as verified
    cfg.nmea.device = os.ttyname(slave)
    ctx = zmq.Context()
    svc = NmeaOut(cfg, ctx=ctx)
    pub = Publisher(ctx, cfg.general.run_dir, "solver")
    th = threading.Thread(target=svc.run, daemon=True)
    th.start()
    time.sleep(0.4)
    pub.send(T_FIX, Fix(t_utc=time.time(), status="ok", lat=45.6, lon=21.9, n_used=3, mag_var_deg=6.0))
    buf = b""
    t_end = time.time() + 3.0
    while time.time() < t_end:
        try:
            buf += os.read(master, 4096)
        except BlockingIOError:
            time.sleep(0.02)
    svc.stop(); th.join(5)
    pub.close(); ctx.term()
    os.close(master); os.close(slave)
    frames = [b"\x02" + x.split(b"\x03")[0] + b"\x03" for x in buf.split(b"\x02")[1:] if b"\x03" in x]
    parsed = [aviation.parse(fr) for fr in frames]
    assert parsed and parsed[-1]["valid"] and abs(parsed[-1]["lat"] - 45.6) < 1e-3 and parsed[-1]["mag_var"] == 6.0
