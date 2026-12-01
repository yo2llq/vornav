"""Select one VOR channel from a wideband IQ block and decimate it to 48 kS/s.

Cost matters on a Raspberry Pi 3B+, so the decimation is split into two short
FIR stages instead of one long one (about 4x fewer multiplications for the
same alias rejection):

    stage 1:  fs        -> fs/D1   (wide transition band, ~45 taps)
    stage 2:  fs/D1     -> 48 kS/s (~40 taps)

Both filters are linear phase, so they add the same delay to the AM and FM
paths and cannot bias the VOR phase measurement.
"""

from __future__ import annotations

import functools

import numpy as np
from scipy import signal

FS_AUDIO = 48_000
PASS_HZ = 12_000.0  # everything a VOR transmits lies within +/-12 kHz of its carrier
STOP_ATTEN_DB = 60.0


def u8_to_complex(raw) -> np.ndarray:
    """Interleaved unsigned-8-bit I/Q (RTL-SDR format) -> complex64 in [-1, 1]."""
    a = np.frombuffer(raw, dtype=np.uint8)
    n = a.size // 2
    x = np.empty(n, dtype=np.complex64)
    x.real = (a[0 : 2 * n : 2].astype(np.float32) - 127.5) * (1.0 / 127.5)
    x.imag = (a[1 : 2 * n : 2].astype(np.float32) - 127.5) * (1.0 / 127.5)
    return x


def mix_to_dc(x: np.ndarray, fs: float, f_off_hz: float, block: int = 8192) -> np.ndarray:
    """Multiply by exp(-j 2 pi f_off t) without evaluating one exponential per sample.

    The oscillator is built from one short table (``block`` samples) times a
    per-block phase advance, which costs one complex multiply per sample.
    """
    n = x.size
    theta = -2.0 * np.pi * f_off_hz / fs
    base = np.exp(1j * theta * np.arange(block)).astype(np.complex64)
    nblk = -(-n // block)
    adv = np.exp(1j * theta * block * np.arange(nblk)).astype(np.complex64)
    osc = (adv[:, None] * base[None, :]).reshape(-1)[:n]
    return x * osc


def decimation_factor(fs: float) -> int:
    q = fs / FS_AUDIO
    if abs(q - round(q)) > 1e-9 or round(q) < 1:
        raise ValueError(f"sample rate {fs} is not a multiple of {FS_AUDIO}")
    return int(round(q))


def _split(q: int) -> tuple[int, int]:
    """Factor the total decimation q = D1 * D2 (D2 is the cheap second stage)."""
    for d2 in (5, 4, 3, 2):
        if q % d2 == 0 and q // d2 >= 2:
            return q // d2, d2
    return q, 1


def _lowpass(rate: float, pass_hz: float, stop_hz: float) -> np.ndarray:
    width = (stop_hz - pass_hz) / (rate / 2.0)
    numtaps, beta = signal.kaiserord(STOP_ATTEN_DB, width)
    numtaps |= 1  # odd length -> type I linear phase
    return signal.firwin(numtaps, (pass_hz + stop_hz) / 2.0, window=("kaiser", beta), fs=rate)


@functools.lru_cache(maxsize=8)
def decimator_filters(fs: float) -> tuple:
    """Return ((D1, h1), (D2, h2)) for the given input sample rate."""
    q = decimation_factor(fs)
    d1, d2 = _split(q)
    f2 = fs / d1  # rate between the stages
    # stage 1 must not let anything alias into +/-PASS_HZ of the stage-2 rate
    h1 = _lowpass(fs, PASS_HZ + 3_000.0, f2 - PASS_HZ - 3_000.0) if d1 > 1 else None
    # stage 2 must not let anything alias into +/-PASS_HZ of the 48 kS/s output
    h2 = _lowpass(f2, PASS_HZ + 1_000.0, FS_AUDIO - PASS_HZ - 1_000.0) if d2 > 1 else None
    return (d1, h1), (d2, h2)


def channelize(x: np.ndarray, fs: float, f_off_hz: float) -> np.ndarray:
    """Return the channel at ``f_off_hz`` (relative to the capture centre) as
    complex baseband at 48 kS/s."""
    (d1, h1), (d2, h2) = decimator_filters(float(fs))
    y = mix_to_dc(x, fs, f_off_hz)
    if h1 is not None:
        y = signal.resample_poly(y, 1, d1, window=h1)
    if h2 is not None:
        y = signal.resample_poly(y, 1, d2, window=h2)
    return np.asarray(y, dtype=np.complex64)


def window_psd(x: np.ndarray, fs: float, nperseg: int = 16384, max_samples: int = 1 << 19):
    """Two-sided power spectral density of the capture, frequencies relative to
    the centre, ascending.  Only the first ``max_samples`` are used: this is a
    cheap screen for carriers, not a measurement, and averaging ~30 segments is
    plenty."""
    x = x[:max_samples]
    nperseg = min(nperseg, max(256, x.size // 4))
    f, p = signal.welch(x, fs=fs, nperseg=nperseg, return_onesided=False, detrend=False)
    order = np.argsort(f)
    return f[order], p[order]
