import json
import os
import subprocess
import sys
import time
import urllib.request

import pytest

from tests.helpers import make_db
from vornav.common.config import Config, load_config
from vornav.tools import doctor, units


def test_unit_names_follow_configuration():
    cfg = Config()
    u = units.unit_names(cfg)
    assert "vornav-sdr-capture@sdr0.service" in u and "vornav-vor-demod@0.service" in u
    assert "vornav-aux-in.service" not in u and "vornav-timekeeper.service" in u
    cfg.aux.enabled = True
    cfg.demod.workers = 2
    cfg.nmea.enabled = False
    u = units.unit_names(cfg)
    assert "vornav-aux-in.service" in u and "vornav-vor-demod@1.service" in u and "vornav-nmea-out.service" not in u


def test_bad_dongle_name_rejected():
    cfg = Config()
    cfg.sdr.dongles[0].name = "my dongle"
    with pytest.raises(ValueError):
        cfg.validate()


def test_shipped_configs_load():
    root = os.path.dirname(os.path.dirname(__file__))
    for name in ("vornav.toml", "sim.toml"):
        load_config(os.path.join(root, "config", name))


def test_doctor_checks(cfg, tmp_path):
    cfg.nmea.device = str(tmp_path / "missing")
    r = doctor.check_serial("x", cfg.nmea.device)
    assert r.level == "FAIL" and "does not exist" in r.text
    dev = tmp_path / "ttyX"
    dev.write_text("")
    assert doctor.check_serial("x", str(dev)).level == "PASS"
    assert doctor.check_navdb(cfg)[0].level == "FAIL"
    make_db(cfg.nav.db_path)
    nav = doctor.check_navdb(cfg)
    assert nav[0].level == "PASS" and "6 stations" in nav[0].text
    # fake sysfs with one dongle
    usb = tmp_path / "usb" / "1-1"
    usb.mkdir(parents=True)
    (usb / "idVendor").write_text("0bda\n")
    (usb / "idProduct").write_text("2838\n")
    mods = tmp_path / "modules"
    mods.write_text("dvb_usb_rtl28xxu 28672 0 - Live 0x0\n")
    res = doctor.check_sdr(cfg, str(tmp_path / "usb"), str(mods))
    assert res[0].level == "PASS" and any(x.level == "FAIL" and "blacklist" in x.text for x in res)
    assert doctor.check_sdr(cfg, str(tmp_path / "none"), str(tmp_path / "nomods"))[0].level == "FAIL"


@pytest.mark.integration
def test_vornav_dev_runs_all_processes_and_serves_a_fix(tmp_path):
    """Real OS processes, started by the dev runner, find the simulated aircraft."""
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    work = f"/tmp/vnint{os.getpid()}"
    os.makedirs(work, exist_ok=True)
    scen = f"{work}/scenario.toml"
    with open(scen, "w") as fh:
        fh.write('noise_rms = 0.01\namp_at_50nm = 0.06\n[aircraft]\nlat = 45.6\nlon = 21.9\nalt_ft = 5000\n')
    cfgp = f"{work}/sim.toml"
    with open(cfgp, "w") as fh:
        fh.write(f'''[general]
run_dir = "{work}/run"
state_dir = "{work}"
heartbeat_s = 0.5
[nav]
db_path = "{work}/navdb.sqlite"
[[sdr.dongles]]
name = "sdr0"
source = "sim"
scenario = "{scen}"
sim_speed = 5.0
[nmea]
device = "{work}/nmea.pty"
[timekeeper]
enabled = false
[web]
host = "127.0.0.1"
port = {port}
''')
    p = subprocess.Popen([sys.executable, "-m", "vornav.tools.dev", "--config", cfgp, "--demo-db"],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    state = None
    try:
        t_end = time.time() + 90
        while time.time() < t_end:
            time.sleep(1.0)
            if p.poll() is not None:
                break
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=2) as r:
                    state = json.loads(r.read())
            except OSError:
                continue
            fx = state.get("fix")
            if fx and fx["status"] != "none" and state["nmea"] and state["nmea"]["tx_ok"] and state["nmea"]["state"] == "valid":
                break
    finally:
        p.terminate()
        try:
            out = p.communicate(timeout=20)[0]
        except subprocess.TimeoutExpired:
            p.kill()
            out = p.communicate()[0]
    assert state and state["fix"] and state["fix"]["status"] != "none", out[-2000:]
    from vornav.common.geo import distance_nm

    assert distance_nm(45.6, 21.9, state["fix"]["lat"], state["fix"]["lon"]) < 3.0
    assert state["nmea"]["state"] == "valid" and state["overall"] in ("ok", "warn")
    assert any(m["name"] == "vor_demod" and m["state"] == "ok" for m in state["modules"])


def test_every_unit_the_config_needs_has_a_unit_file():
    root = os.path.join(os.path.dirname(os.path.dirname(__file__)), "deploy", "systemd")
    cfg = Config()
    cfg.aux.enabled = True
    cfg.demod.workers = 2
    from vornav.common.config import DongleCfg

    cfg.sdr.dongles.append(DongleCfg(name="sdr1", device_index=1))
    import importlib.util
    import re

    for u in units.unit_names(cfg):
        fn = re.sub(r"@[^.]*\.service", "@.service", u)
        path = os.path.join(root, fn)
        assert os.path.exists(path), fn
        text = open(path).read()
        mod = re.search(r"-m (vornav\.\w+)", text).group(1)
        assert importlib.util.find_spec(mod) is not None
        assert "Type=notify" in text and "WantedBy=vornav.target" in text


def test_measure_from_recording_with_known_position(tmp_path, capsys, cfg):
    import numpy as np

    from tests.helpers import mag_radial_to, TEST_STATIONS
    from vornav.sim.vor_signal import SimStation, synth_iq
    from vornav.tools import measure

    make_db(cfg.nav.db_path)
    st = next(s for s in TEST_STATIONS if s["ident"] == "BRV")
    pos = (45.6, 21.9)
    mag = mag_radial_to(st, *pos)
    raw = synth_iq([SimStation(150_000.0, mag, amp=0.1, ident="BRV")], int(1.2e6 * 6), 1.2e6, noise_rms=0.01, seed=4)
    rec = tmp_path / "rec.u8"
    rec.write_bytes(raw)
    cfgfile = tmp_path / "c.toml"
    cfgfile.write_text(f'[nav]\ndb_path = "{cfg.nav.db_path}"\n[[sdr.dongles]]\nname = "sdr0"\n')
    rc = measure.main(["--config", str(cfgfile), "--freq", "114.30", "--seconds", "6", "--file", str(rec),
                       "--file-center", "114.15", "--ident", "BRV", "--at", "45.6,21.9"])
    out = capsys.readouterr().out
    assert rc == 0 and "expected radial" in out and "bearing_sign = 1" in out
    assert "BRV" in out  # ident decoded
    rc = measure.main(["--config", str(cfgfile), "--freq", "115.00", "--seconds", "6", "--file", str(rec), "--file-center", "114.15"])
    assert rc == 1
