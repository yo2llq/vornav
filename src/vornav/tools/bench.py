"""Measure demodulator CPU cost so the real-time margin can be judged on the
target hardware (run this on the Raspberry Pi 3B+).

    vornav-bench [--fs 2400000] [--dwell 2.0] [--channels 6]

``margin`` is dwell time divided by processing time for the whole block; it
must stay comfortably above 1 (say 2 or more) because other modules need CPU
too.  If it does not, lower the sample rate (1.2 MS/s halves the cost) or the
number of expected channels per window.
"""

from __future__ import annotations

import argparse
import time

from vornav.common.config import DemodCfg
from vornav.common.messages import ChannelExpect, IqBlock
from vornav.sim.vor_signal import SimStation, synth_iq
from vornav.vor_demod.engine import DemodEngine


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="demodulator real-time margin benchmark")
    ap.add_argument("--fs", type=float, default=2_400_000.0)
    ap.add_argument("--dwell", type=float, default=2.0)
    ap.add_argument("--channels", type=int, default=6)
    ap.add_argument("--usable", type=float, default=0.70)
    args = ap.parse_args(argv)

    fs, n = args.fs, int(args.fs * args.dwell)
    center = 113_000_000.0
    span = fs * args.usable * 0.8
    offsets = [(-span / 2 + i * span / max(1, args.channels - 1)) for i in range(args.channels)]
    offsets = [round(o / 50_000.0) * 50_000.0 + 25_000.0 for o in offsets]
    stations = [SimStation(offset_hz=o, radial_deg=(37.0 * i) % 360, amp=0.8 / (2 * args.channels)) for i, o in enumerate(offsets)]
    t0 = time.perf_counter()
    raw = synth_iq(stations, n, fs, noise_rms=0.01, seed=1)
    print(f"synthesised {n} samples in {time.perf_counter() - t0:.1f} s")

    expect = [ChannelExpect(freq_khz=int((center + o) / 1e3)) for o in offsets]
    hdr = IqBlock(seq=1, plan_seq=1, dongle="bench", t_utc=0.0, center_hz=center, fs=fs, n_samples=n,
                  gain_db=30.0, dwell_s=args.dwell, expect=expect)
    engine = DemodEngine(DemodCfg(), args.usable)
    for run in range(3):
        res = engine.process(hdr, raw)
        print(f"run {run}: {len(res.radials)} radials, {len(res.rejects)} rejected, "
              f"{res.proc_s:.2f} s CPU for {args.dwell:.1f} s of data -> margin {args.dwell / res.proc_s:.1f}x")


if __name__ == "__main__":
    main()
