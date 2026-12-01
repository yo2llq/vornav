"""`python -m vornav.sdr_capture --dongle NAME`: capture IQ on tuner command, publish blocks."""

from __future__ import annotations

import math
import time
from typing import Any, Optional

import numpy as np

from ..common.config import Config
from ..common.messages import (T_CAP_STATUS, T_IQ_BLOCK, T_SPECTRUM, T_TUNE_CMD, CaptureStatus, IqBlock, SpectrumSnap,
                               TuneCmd)
from ..common.service import Service, run_module
from .sources import Source, make_source

SPEC_BINS = 512


def block_stats(raw: bytes) -> tuple[float, float]:
    """(clipping fraction, level in dBFS) of an interleaved uint8 block."""
    a = np.frombuffer(raw, dtype=np.uint8)
    clip = (np.count_nonzero(a == 0) + np.count_nonzero(a == 255)) / max(a.size, 1)
    sub = a[: 1 << 18].astype(np.float32) - 127.5
    rms = math.sqrt(float(np.mean(sub * sub)) * 2.0) / 127.5 if sub.size else 0.0  # I and Q together
    return clip, 20.0 * math.log10(max(rms, 1e-6))


def spectrum_db(raw: bytes, bins: int = SPEC_BINS) -> list[float]:
    a = np.frombuffer(raw, dtype=np.uint8)[: 2 * (1 << 17)].astype(np.float32) - 127.5
    x = a[0::2] + 1j * a[1::2]
    nfft = 1024
    k = x.size // nfft
    if k < 1:
        return []
    seg = x[: k * nfft].reshape(k, nfft) * np.hanning(nfft)
    p = np.mean(np.abs(np.fft.fftshift(np.fft.fft(seg, axis=1), axes=1)) ** 2, axis=0) + 1e-9
    db = 10 * np.log10(p / (127.5**2 * nfft))
    m = nfft // bins
    db = db[: bins * m].reshape(bins, m).max(axis=1)  # peak-hold keeps narrow carriers visible
    return [round(float(v), 1) for v in db]


class SdrCapture(Service):
    def __init__(self, cfg: Config, dongle: str, ctx=None, source: Optional[Source] = None):
        self.dc = next(d for d in cfg.sdr.dongles if d.name == dongle)
        super().__init__(f"sdr_capture_{dongle}", cfg, sources=["tuner"], topics=[T_TUNE_CMD], ctx=ctx, sndhwm=3)
        self.dongle = dongle
        self.source = source
        self.fs = cfg.sdr.sample_rate
        self.state = "idle"
        self.error = ""
        self.cmd: Optional[TuneCmd] = None  # capture in progress
        self.queued: Optional[TuneCmd] = None
        self.last_seq = -1
        self.blocks = 0
        self.seq = 0
        self.clip = 0.0
        self.level = -99.0
        self.center = 0.0
        self.gain = 0.0
        self.last_status = 0.0
        self.last_open_try = 0.0
        self.t_request = 0.0

    def on_start(self) -> None:
        self._open()

    def _open(self) -> None:
        self.last_open_try = time.monotonic()
        try:
            self.source = make_source(self.cfg, self.dc)
            self.error = ""
        except Exception as exc:  # noqa: BLE001
            self.source = None
            self.error = f"{type(exc).__name__}: {exc}"
            self.log.error("cannot start source: %s", self.error)

    def on_message(self, topic: str, msg: Any, blob: Optional[bytes]) -> None:
        if not isinstance(msg, TuneCmd) or msg.dongle != self.dongle:
            return
        if msg.seq <= self.last_seq or (self.cmd is not None and msg.seq == self.cmd.seq) \
                or (self.queued is not None and msg.seq == self.queued.seq):
            return  # a repeated command (the tuner resends until it sees us busy)
        self.queued = msg
        self.last_status = 0.0  # acknowledge quickly

    def _start(self, cmd: TuneCmd) -> None:
        self.cmd, self.queued = cmd, None
        self.last_seq = cmd.seq
        step = self.fs / 100.0  # dwell granularity of 10 ms
        n = max(int(round(cmd.dwell_s * 100.0)), 1) * int(step)
        settle = int(self.cfg.sdr.settle_s * self.fs)
        gain = cmd.gain_db if cmd.gain_db else (self.dc.gain_db or self.cfg.sdr.gain_db)
        self.center, self.gain = cmd.center_hz, gain
        self.n = n
        self.state = "settling"
        self.t_request = time.time()
        self.source.request(cmd.center_hz, n, settle, gain)

    def on_tick(self, now: float) -> None:
        if self.source is None:
            if time.monotonic() - self.last_open_try > 3.0:
                self._open()
            self.state = "error"
        else:
            if self.source.error:
                self.error, self.state = self.source.error, "error"
            blk = self.source.poll()
            if blk is not None:
                self._publish_block(blk)
            if self.cmd is None and self.queued is not None and self.state != "error":
                self._start(self.queued)
            elif self.cmd is None and self.queued is not None and self.state == "error":
                self._start(self.queued)  # a failed dongle is reopened by the next request
            elif self.cmd is not None and self.state == "settling" and time.time() - self.t_request > self.cfg.sdr.settle_s:
                self.state = "reading"
            if self.cmd is not None and time.time() - self.t_request > self.cmd.dwell_s * 2 + 10.0 and self.state != "error":
                self.log.error("capture timed out")
                self.cmd, self.state, self.error = None, "error", "capture timed out"
        if now - self.last_status >= 1.0:
            self.last_status = now
            self.status = "degraded" if self.state == "error" else "ok"
            self.publish(T_CAP_STATUS, CaptureStatus(
                dongle=self.dongle, t_utc=now, state=self.state, source=self.dc.source, center_hz=self.center, fs=self.fs,
                gain_db=self.gain, plan_seq=self.last_seq, clip_frac=self.clip, level_dbfs=self.level,
                blocks=self.blocks, error=self.error if self.state == "error" else ""))

    def _publish_block(self, blk) -> None:
        cmd = self.cmd
        if cmd is None:
            return
        self.cmd = None
        self.state = "idle"
        self.error = ""
        self.seq += 1
        self.blocks += 1
        self.clip, self.level = block_stats(blk.raw)
        hdr = IqBlock(
            seq=self.seq, plan_seq=cmd.seq, dongle=self.dongle, t_utc=blk.t_start, center_hz=blk.center_hz, fs=blk.fs,
            n_samples=len(blk.raw) // 2, gain_db=blk.gain_db, dwell_s=len(blk.raw) / 2 / blk.fs, purpose=cmd.purpose,
            expect=cmd.expect, clip_frac=self.clip)
        self.publish(T_IQ_BLOCK, hdr, blk.raw)
        bins = spectrum_db(blk.raw)
        if bins:
            self.publish(T_SPECTRUM, SpectrumSnap(self.dongle, blk.t_start, blk.center_hz, blk.fs, bins))
        self.last_status = 0.0
        if self.clip > 0.02:
            self.log.warning("ADC clipping %.1f %%: lower [sdr].gain_db", 100 * self.clip)

    def on_stop(self) -> None:
        if self.source is not None:
            self.source.close()

    def info(self) -> dict:
        return {"state": self.state, "blocks": self.blocks, "source": self.dc.source, "clip_pct": round(100 * self.clip, 2),
                "level_dbfs": round(self.level, 1)}


def main() -> None:
    def extra(p):
        p.add_argument("--dongle", default=None, help="dongle name from [[sdr.dongles]] (default: the first)")

    def factory(cfg, args):
        name = args.dongle or cfg.sdr.dongles[0].name
        if name not in [d.name for d in cfg.sdr.dongles]:
            raise SystemExit(f"unknown dongle {name!r}")
        return SdrCapture(cfg, name)

    run_module(factory, "SDR IQ capture", extra)


if __name__ == "__main__":
    main()
