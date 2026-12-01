"""Synthetic VOR signal generator.

A conventional VOR transmits a carrier amplitude-modulated by

* a 30 Hz *variable* tone whose phase lags the reference by the radial angle,
* a 9960 Hz subcarrier frequency-modulated at 30 Hz with +/-480 Hz deviation
  (the 30 Hz *reference*), and
* a keyed 1020 Hz Morse identification tone.

The generator produces complex baseband IQ (optionally several stations at
different offsets plus noise) quantised to 8 bit like an RTL-SDR, so the whole
receive chain can be exercised on a desk.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

F_REF = 30.0
F_SUB = 9960.0
DEV_HZ = 480.0
F_IDENT = 1020.0

MORSE = {
    "A": ".-", "B": "-...", "C": "-.-.", "D": "-..", "E": ".", "F": "..-.", "G": "--.",
    "H": "....", "I": "..", "J": ".---", "K": "-.-", "L": ".-..", "M": "--", "N": "-.",
    "O": "---", "P": ".--.", "Q": "--.-", "R": ".-.", "S": "...", "T": "-", "U": "..-",
    "V": "...-", "W": ".--", "X": "-..-", "Y": "-.--", "Z": "--..",
    "0": "-----", "1": ".----", "2": "..---", "3": "...--", "4": "....-",
    "5": ".....", "6": "-....", "7": "--...", "8": "---..", "9": "----.",
}


def morse_pattern(text: str) -> str:
    """'TIM' -> '-/../--' (letters separated by '/')."""
    return "/".join(MORSE[c] for c in text.upper() if c in MORSE)


def ident_slots(text: str) -> np.ndarray:
    """Return a 0/1 array with one entry per Morse unit for one ident group
    (dot = 1 on, dash = 3 on, 1 off between symbols, 3 off between letters,
    7 off at the end of the group)."""
    slots: list[int] = []
    for li, letter in enumerate(text.upper()):
        code = MORSE.get(letter)
        if code is None:
            continue
        if li:
            slots += [0, 0, 0]
        for si, sym in enumerate(code):
            if si:
                slots += [0]
            slots += [1] * (1 if sym == "." else 3)
    slots += [0] * 7
    return np.array(slots, dtype=np.float64)


def vor_audio(
    t: np.ndarray,
    radial_deg: float,
    ident: str = "",
    ident_period_s: float = 10.0,
    ident_phase_s: float = 0.0,
    unit_s: float = 0.17,
    m_var: float = 0.30,
    m_ref: float = 0.30,
    m_ident: float = 0.10,
    dev_hz: float = DEV_HZ,
) -> np.ndarray:
    """Composite modulating signal m(t); the RF envelope is carrier * (1 + m)."""
    w = 2.0 * np.pi * F_REF * t
    var = m_var * np.cos(w - np.radians(radial_deg))
    ref = m_ref * np.cos(2.0 * np.pi * F_SUB * t + (dev_hz / F_REF) * np.sin(w))
    out = var + ref
    if ident:
        slots = ident_slots(ident)
        group_s = slots.size * unit_s
        phase = np.mod(t - ident_phase_s, ident_period_s)
        idx = np.floor(phase / unit_s).astype(np.int64)
        key = np.zeros_like(t)
        inside = phase < group_s
        key[inside] = slots[np.clip(idx[inside], 0, slots.size - 1)]
        out = out + m_ident * key * np.cos(2.0 * np.pi * F_IDENT * t)
    return out


@dataclass
class SimStation:
    offset_hz: float  # carrier offset from the SDR centre frequency
    radial_deg: float  # radial the aircraft would decode (magnetic)
    amp: float = 0.10  # carrier amplitude, 1.0 = ADC full scale
    ident: str = ""
    ident_period_s: float = 10.0
    ident_phase_s: float = 0.0
    carrier_phase: float = 0.0
    m_var: float = 0.30  # set to 0 to build a signal that is *not* a valid VOR
    m_ref: float = 0.30


def synth_iq(
    stations: list[SimStation],
    n: int,
    fs: float,
    noise_rms: float = 0.01,
    seed: int = 0,
    t0: float = 0.0,
    quantize: bool = True,
):
    """Return interleaved uint8 IQ bytes (or complex128 if quantize is False)."""
    rng = np.random.default_rng(seed)
    t = t0 + np.arange(n, dtype=np.float64) / fs
    x = np.zeros(n, dtype=np.complex128)
    for st in stations:
        m = vor_audio(t, st.radial_deg, st.ident, st.ident_period_s, st.ident_phase_s, m_var=st.m_var, m_ref=st.m_ref)
        env = st.amp * (1.0 + m)
        x += env * np.exp(1j * (2.0 * np.pi * st.offset_hz * t + st.carrier_phase))
    if noise_rms > 0:
        x += noise_rms * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    if not quantize:
        return x
    out = np.empty(2 * n, dtype=np.uint8)
    out[0::2] = np.clip(np.round(x.real * 127.5 + 127.5), 0, 255).astype(np.uint8)
    out[1::2] = np.clip(np.round(x.imag * 127.5 + 127.5), 0, 255).astype(np.uint8)
    return out.tobytes()
