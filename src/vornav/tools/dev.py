"""`vornav-dev`: run every module as a separate process on a development machine (no systemd).

    vornav-dev --config config/sim.toml --demo-db

Creates the virtual serial port for the NMEA output when its device does not exist, so the whole
chain can be watched with ``cat /tmp/vornav-sim/nmea.pty`` and the dashboard."""

from __future__ import annotations

import argparse
import os
import pty
import signal
import subprocess
import sys
import threading
import time
import tty

from ..common.config import Config, load_config
from .units import unit_names


def commands(cfg: Config, config_path: str) -> list[tuple[str, list[str]]]:
    py = [sys.executable, "-m"]
    base = ["--config", config_path]
    out = [("navdb", py + ["vornav.navdb"] + base)]
    if cfg.timekeeper.enabled:
        out.append(("timekeeper", py + ["vornav.timekeeper"] + base))
    if cfg.aux.enabled:
        out.append(("aux_in", py + ["vornav.aux_in"] + base))
    for d in cfg.sdr.dongles:
        out.append((f"sdr_capture_{d.name}", py + ["vornav.sdr_capture", "--dongle", d.name] + base))
    for k in range(max(1, cfg.demod.workers)):
        out.append((cfg.demod_names()[k], py + ["vornav.vor_demod", "--worker", str(k)] + base))
    out += [("tuner", py + ["vornav.tuner"] + base), ("aggregator", py + ["vornav.aggregator"] + base),
            ("solver", py + ["vornav.solver"] + base)]
    if cfg.nmea.enabled:
        out.append(("nmea_out", py + ["vornav.nmea_out"] + base))
    out.append(("webui", py + ["vornav.webui"] + base))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", required=True)
    ap.add_argument("--demo-db", action="store_true", help="build the fictional demo database if it is missing")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    for d in (cfg.general.run_dir, cfg.general.state_dir, os.path.dirname(cfg.nav.db_path)):
        os.makedirs(d, exist_ok=True)
    if args.demo_db and not os.path.exists(cfg.nav.db_path):
        from ..sim.demo_network import make_demo_db

        make_demo_db(cfg.nav.db_path)
        print(f"built demo database {cfg.nav.db_path}")
    keep = []
    if cfg.nmea.enabled and not os.path.exists(cfg.nmea.device):
        master, slave = pty.openpty()
        tty.setraw(slave)
        if os.path.islink(cfg.nmea.device):
            os.unlink(cfg.nmea.device)
        os.symlink(os.ttyname(slave), cfg.nmea.device)
        keep += [master, slave]

        def drain():
            while True:
                try:
                    os.read(master, 4096)
                except OSError:
                    return

        threading.Thread(target=drain, daemon=True).start()
        print(f"virtual NMEA port: {cfg.nmea.device} -> {os.ttyname(slave)}")
    procs = []
    for name, cmd in commands(cfg, args.config):
        procs.append((name, subprocess.Popen(cmd)))
        print(f"started {name}")
    print(f"dashboard: http://{'127.0.0.1' if cfg.web.host in ('0.0.0.0', '') else cfg.web.host}:{cfg.web.port}/   (Ctrl-C to stop)")
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    while not stop.is_set():
        for name, p in procs:
            if p.poll() is not None:
                print(f"module {name} exited with {p.returncode}; stopping")
                stop.set()
        time.sleep(0.5)
    for _, p in procs:
        p.terminate()
    for _, p in procs:
        try:
            p.wait(8)
        except subprocess.TimeoutExpired:
            p.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
