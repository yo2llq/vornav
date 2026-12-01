"""Pure-logic demodulation engine (no bus): one IQ block in, measurements out."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from ..common.config import DemodCfg
from ..common.messages import IqBlock, RadialMeasurement, RadialReject
from .channelizer import channelize, u8_to_complex, window_psd
from .ident import decode_ident
from .quality import gate
from .vor import analyse_channel


@dataclass
class BlockResult:
    radials: list[RadialMeasurement] = field(default_factory=list)
    rejects: list[RadialReject] = field(default_factory=list)
    proc_s: float = 0.0  # CPU time spent, to judge real-time margin on the target hardware


def screen_cn_db(freqs: np.ndarray, psd: np.ndarray, f_off: float) -> float:
    """Carrier-to-noise in an 800 Hz bandwidth from the whole-window spectrum."""
    df = freqs[1] - freqs[0]
    near = np.abs(freqs - f_off) <= 400.0
    d = freqs - f_off
    guard = ((d >= 14_000) & (d <= 20_000)) | ((d <= -14_000) & (d >= -20_000))
    if not near.any() or not guard.any():
        return -99.0
    noise_density = float(np.mean(psd[guard]))
    carrier = float(np.sum(psd[near]) * df) - noise_density * near.sum() * df
    noise = noise_density * 800.0
    return 10.0 * np.log10(max(carrier, 1e-18) / max(noise, 1e-18))


class DemodEngine:
    def __init__(self, cfg: DemodCfg, usable_fraction: float = 0.70):
        self.cfg = cfg
        self.usable_fraction = usable_fraction

    def process(self, hdr: IqBlock, raw: bytes, worker: int = 0, workers: int = 1) -> BlockResult:
        """Demodulate the expected channels of one block.

        With several demodulator processes (``workers`` > 1) every process sees
        the same block but handles only every ``workers``-th channel.
        """
        t0 = time.perf_counter()
        out = BlockResult()
        channels = [ch for i, ch in enumerate(hdr.expect) if i % workers == worker]
        if not channels:
            return out
        x = u8_to_complex(raw)
        fs = hdr.fs
        half = fs * self.usable_fraction / 2.0
        freqs, psd = window_psd(x, fs)
        t_mid = hdr.t_utc + hdr.dwell_s / 2.0
        for ch in channels:
            f_off = ch.freq_khz * 1e3 - hdr.center_hz
            if abs(f_off) > half:
                out.rejects.append(RadialReject(hdr.dongle, t_mid, ch.freq_khz, "outside usable window"))
                continue
            cn = screen_cn_db(freqs, psd, f_off)
            if cn < self.cfg.screen_cn_db:
                out.rejects.append(RadialReject(hdr.dongle, t_mid, ch.freq_khz, "no carrier", snr_db=cn))
                continue
            y = channelize(x, fs, f_off)
            res = analyse_channel(
                y,
                segments=self.cfg.segments,
                sign=self.cfg.bearing_sign,
                cal_offset_deg=self.cfg.cal_offset_deg,
                sigma_floor_deg=self.cfg.sigma_floor_deg,
                search_hz=self.cfg.carrier_search_hz,
                keep_am=self.cfg.ident_enabled,
            )
            reason = gate(res, self.cfg)
            if reason:
                out.rejects.append(
                    RadialReject(hdr.dongle, t_mid, ch.freq_khz, reason, snr_db=res.snr_db, mod30=res.mod30, dev_hz=res.dev_hz)
                )
                continue
            symbols, text = "", None
            if self.cfg.ident_enabled and hdr.dwell_s >= 4.0:
                idr = decode_ident(res.am)
                symbols, text = idr.symbols, idr.text
            out.radials.append(
                RadialMeasurement(
                    dongle=hdr.dongle,
                    plan_seq=hdr.plan_seq,
                    t_utc=t_mid,
                    freq_khz=ch.freq_khz,
                    bearing_mag_deg=res.radial_deg,
                    sigma_deg=res.sigma_deg,
                    snr_db=res.snr_db,
                    mod30=res.mod30,
                    dev_hz=res.dev_hz,
                    carrier_offset_hz=res.carrier_offset_hz,
                    n_cycles=res.n_cycles,
                    ident_symbols=symbols,
                    ident_text=text,
                )
            )
        out.proc_s = time.perf_counter() - t0
        return out
