"""VOR bearing extraction from a 48 kS/s complex baseband channel.

The radial is the phase by which the 30 Hz *variable* AM tone lags the 30 Hz
*reference* (the FM modulation of the 9960 Hz subcarrier).  Both are measured
as complex correlations against exp(-j 2 pi 30 t) over a whole number of
30 Hz cycles, with zero-phase filtering so that no filter delay can bias the
phase difference (1 ms of delay would already be 10.8 degrees).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy import signal

from .channelizer import FS_AUDIO

F30 = 30.0
F_SUB = 9960.0
_SOS_SUB = signal.butter(4, [8_400.0, 11_500.0], "bandpass", fs=FS_AUDIO, output="sos")
EDGE_TRIM_S = 0.05  # discard filter/decimator edge transients


@dataclass
class ChannelResult:
    radial_deg: float
    sigma_deg: float
    mod30: float
    dev_hz: float
    snr_db: float
    carrier_offset_hz: float
    n_cycles: int
    am: np.ndarray = field(repr=False, default_factory=lambda: np.zeros(0))


def carrier_offset_and_snr(y: np.ndarray, fs: float = FS_AUDIO, search_hz: float = 3000.0):
    """Locate the carrier line near DC and estimate the SNR in a 24 kHz band.

    Returns (offset_hz, snr_db).  The noise density is taken from signal-free
    guard bands 14-20 kHz either side of the carrier.
    """
    nperseg = 8192
    f, p = signal.welch(y, fs=fs, nperseg=min(nperseg, y.size), return_onesided=False, detrend=False)
    order = np.argsort(f)
    f, p = f[order], p[order]
    df = f[1] - f[0]
    sel = np.abs(f) <= search_hz
    idx = np.where(sel)[0]
    k = idx[np.argmax(p[idx])]
    if 0 < k < p.size - 1:  # parabolic interpolation of the peak
        a, b, c = np.log(p[k - 1] + 1e-30), np.log(p[k] + 1e-30), np.log(p[k + 1] + 1e-30)
        denom = a - 2 * b + c
        delta = 0.5 * (a - c) / denom if denom != 0 else 0.0
    else:
        delta = 0.0
    offset = f[k] + delta * df
    guard = ((f - offset) >= 14_000) & ((f - offset) <= 20_000) | ((f - offset) <= -14_000) & ((f - offset) >= -20_000)
    noise_density = float(np.mean(p[guard])) if guard.any() else float(np.median(p))
    return float(offset), noise_density


def _correlate(am, fi, t_am, t_fi, sl_am, sl_fi):
    w = np.hanning(sl_am.stop - sl_am.start)
    wf = np.hanning(sl_fi.stop - sl_fi.start)
    am_s = am[sl_am]
    fi_s = fi[sl_fi]
    v = np.sum(w * (am_s - np.average(am_s, weights=w)) * np.exp(-2j * np.pi * F30 * t_am[sl_am]))
    r = np.sum(wf * (fi_s - np.average(fi_s, weights=wf)) * np.exp(-2j * np.pi * F30 * t_fi[sl_fi]))
    return v, r, w.sum(), wf.sum()


def analyse_channel(y: np.ndarray, segments: int = 4, sign: int = 1, cal_offset_deg: float = 0.0,
                    sigma_floor_deg: float = 0.1, search_hz: float = 3000.0, keep_am: bool = False) -> ChannelResult:
    """Demodulate one channel (complex baseband at 48 kS/s) into a radial."""
    fs = float(FS_AUDIO)
    # -- re-centre the carrier and measure carrier offset / noise density
    offset, noise_density = carrier_offset_and_snr(y, fs, search_hz)
    n_all = y.size
    if abs(offset) > 1.0:
        y = y * np.exp(-2j * np.pi * offset * np.arange(n_all) / fs).astype(np.complex64)

    trim = int(EDGE_TRIM_S * fs)
    y = y[trim : n_all - trim] if n_all > 4 * trim else y
    env = np.abs(y).astype(np.float64)
    carrier = float(np.mean(env))
    am = env / carrier - 1.0
    n = am.size

    # -- carrier-to-noise ratio in the 24 kHz channel bandwidth
    noise_power = noise_density * 24_000.0
    snr_db = 10.0 * np.log10(max(carrier**2 - noise_power, 1e-18) / max(noise_power, 1e-18))

    # -- reference: FM on the 9960 Hz subcarrier, conjugate-product discriminator (no unwrapping)
    sub = signal.sosfiltfilt(_SOS_SUB, am)
    z = signal.hilbert(sub)
    fi = np.angle(z[1:] * np.conj(z[:-1])) * fs / (2.0 * np.pi)  # Hz, valid at t = (k + 0.5)/fs
    t_am = np.arange(n) / fs
    t_fi = (np.arange(n - 1) + 0.5) / fs  # half-sample offset compensated here

    # whole number of 30 Hz cycles (the Hann window makes this forgiving anyway)
    n_cycles = int(n / fs * F30)
    n_use = int(round(n_cycles * fs / F30))
    n_use = min(n_use, n - 1)
    full_am, full_fi = slice(0, n_use), slice(0, n_use)
    v, r, sw, swf = _correlate(am, fi, t_am, t_fi, full_am, full_fi)
    radial = np.degrees(np.angle(r * np.conj(v)))
    mod30 = 2.0 * abs(v) / sw
    dev_hz = 2.0 * abs(r) / swf

    # -- scatter estimate from independent sub-blocks
    sigma = float("nan")
    if segments >= 2 and n_use // segments >= int(fs * 0.25):
        seg_len = n_use // segments
        phasors = []
        for k in range(segments):
            sl = slice(k * seg_len, (k + 1) * seg_len)
            vk, rk, _, _ = _correlate(am, fi, t_am, t_fi, sl, sl)
            phasors.append(np.exp(1j * np.angle(rk * np.conj(vk))))
        mean_ph = np.mean(phasors)
        rbar = min(max(abs(mean_ph), 1e-9), 1.0)
        circ_std = np.degrees(np.sqrt(-2.0 * np.log(rbar))) if rbar < 1.0 else 0.0
        sigma = circ_std / np.sqrt(segments)
    if not np.isfinite(sigma):
        sigma = 1.0
    sigma = max(sigma, sigma_floor_deg)

    radial_out = (sign * radial + cal_offset_deg) % 360.0
    return ChannelResult(
        radial_deg=float(radial_out),
        sigma_deg=float(sigma),
        mod30=float(mod30),
        dev_hz=float(dev_hz),
        snr_db=float(snr_db),
        carrier_offset_hz=float(offset),
        n_cycles=n_cycles,
        am=am if keep_am else np.zeros(0),
    )
