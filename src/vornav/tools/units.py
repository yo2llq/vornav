"""`vornav-units`: which systemd units this configuration needs, and (de)activating them.

The unit list depends on the configuration (number of dongles and demodulator workers, optional
G3X input, ...), so it is derived from it instead of being hard-wired in a target file."""

from __future__ import annotations

import argparse
import subprocess
import sys

from ..common.config import Config, load_config


def unit_names(cfg: Config) -> list[str]:
    units = ["vornav-navdb.service"]
    if cfg.timekeeper.enabled:
        units.append("vornav-timekeeper.service")
    if cfg.aux.enabled:
        units.append("vornav-aux-in.service")
    units += [f"vornav-sdr-capture@{d.name}.service" for d in cfg.sdr.dongles]
    units += [f"vornav-vor-demod@{k}.service" for k in range(max(1, cfg.demod.workers))]
    units += ["vornav-tuner.service", "vornav-aggregator.service", "vornav-solver.service"]
    if cfg.nmea.enabled:
        units.append("vornav-nmea-out.service")
    units.append("vornav-webui.service")
    return units


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=["list", "enable", "disable"])
    ap.add_argument("--config", default=None)
    ap.add_argument("--now", action="store_true", help="also start/stop the units")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    units = unit_names(cfg)
    if args.action == "list":
        print("\n".join(units))
        return 0
    cmd = ["systemctl", args.action] + (["--now"] if args.now else []) + units
    if args.action == "enable":
        cmd = ["systemctl", "enable"] + (["--now"] if args.now else []) + ["vornav.target"] + units
    print(" ".join(cmd))
    return subprocess.call(cmd)


if __name__ == "__main__":
    sys.exit(main())
