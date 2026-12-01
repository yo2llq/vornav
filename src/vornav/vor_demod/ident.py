"""Morse identification (1020 Hz keyed tone) decoding and matching.

A VOR repeats its three-letter ident only a few times per minute, so a short
dwell often sees just a fragment.  ``decode_ident`` therefore reports the raw
dot/dash fragment as well as any complete groups, and ``match_ident`` checks a
fragment against the idents of candidate stations from the database.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
from scipy import signal

from ..sim.vor_signal import MORSE, morse_pattern
from .channelizer import FS_AUDIO

_REV = {v: k for k, v in MORSE.items()}
_SOS_ID = signal.butter(4, [930.0, 1110.0], "bandpass", fs=FS_AUDIO, output="sos")
NOMINAL_UNIT_S = 0.17  # about 7 words per minute


@dataclass
class IdentResult:
    symbols: str = ""  # e.g. "-/../--": '.', '-', '/' between letters, ' ' between groups
    text: Optional[str] = None  # complete group decoded, if one was seen
    unit_s: float = 0.0
    contrast_db: float = 0.0


def _runs(binary: np.ndarray):
    """Run-length encode a boolean array -> list of (value, length_in_samples)."""
    if binary.size == 0:
        return []
    change = np.flatnonzero(np.diff(binary.astype(np.int8))) + 1
    starts = np.concatenate(([0], change))
    ends = np.concatenate((change, [binary.size]))
    return [(bool(binary[s]), int(e - s)) for s, e in zip(starts, ends)]


def decode_ident(am: np.ndarray, fs: float = FS_AUDIO) -> IdentResult:
    """Decode the keyed 1020 Hz tone from the demodulated AM audio."""
    if am.size < fs:  # need at least a second
        return IdentResult()
    tone = signal.sosfiltfilt(_SOS_ID, am)
    env = np.abs(signal.hilbert(tone))
    k = int(0.02 * fs)
    env = np.convolve(env, np.ones(k) / k, mode="same")
    hi = float(np.percentile(env, 98))
    lo = float(np.percentile(env, 25))
    contrast = 20.0 * np.log10(max(hi, 1e-12) / max(lo, 1e-12))
    if contrast < 9.0:  # no keyed tone present
        return IdentResult(contrast_db=contrast)
    on = env > (lo + 0.5 * (hi - lo))
    runs = _runs(on)
    # merge glitches shorter than 30 ms into their neighbours
    min_len = int(0.03 * fs)
    cleaned: list[list] = []
    for val, ln in runs:
        if cleaned and (ln < min_len or cleaned[-1][0] == val):
            cleaned[-1][1] += ln
        else:
            cleaned.append([val, ln])
    merged: list[list] = []
    for val, ln in cleaned:
        if merged and merged[-1][0] == val:
            merged[-1][1] += ln
        else:
            merged.append([val, ln])
    if len(merged) < 3:
        return IdentResult(contrast_db=contrast)

    # first/last runs touch the block edge, so their true length is unknown
    inner = merged[1:-1]
    on_len = np.array([ln for v, ln in inner if v], dtype=float) / fs
    if on_len.size == 0:
        return IdentResult(contrast_db=contrast)
    unit = NOMINAL_UNIT_S
    if on_len.size >= 2 and on_len.max() / max(on_len.min(), 1e-6) > 1.8:
        thr = np.sqrt(on_len.min() * on_len.max())
        dots = on_len[on_len < thr]
        if dots.size:
            unit = float(np.median(dots))
    elif on_len.size >= 2:
        unit = float(np.median(on_len)) if np.median(on_len) < 0.25 else float(np.median(on_len)) / 3.0
    unit = float(np.clip(unit, 0.08, 0.30))

    out = []
    last = len(merged) - 1
    for i, (val, ln) in enumerate(merged):
        d = ln / fs
        if i in (0, last):
            # A run touching the block edge is truncated, so its length is only a
            # lower bound: a tone is unusable, but a silence that is already a
            # long gap is still a valid group boundary.
            if not val and d >= 5.0 * unit:
                out.append(" ")
            continue
        if val:
            out.append("." if d < 2.0 * unit else "-")
        else:
            if d < 2.0 * unit:
                continue  # gap between symbols of one letter
            if d < 5.0 * unit:
                out.append("/")
            else:
                out.append(" ")
    symbols = "".join(out)
    text = None
    # complete groups lie between two long gaps
    parts = symbols.split(" ")
    if len(parts) >= 3:
        for grp in parts[1:-1]:
            letters = grp.split("/")
            if letters and all(l in _REV for l in letters):
                text = "".join(_REV[l] for l in letters)
                break
    return IdentResult(symbols=symbols.strip(), text=text, unit_s=unit, contrast_db=contrast)


def match_ident(symbols: str, candidates: list[str], min_symbols: int = 4) -> dict[str, float]:
    """Score each candidate ident against a (possibly partial) Morse fragment.

    A fragment matches when it appears inside the endlessly repeated ident
    pattern.  Returns {ident: score}, score in (0, 1] growing with the amount
    of evidence.  Fragments that are too short to be meaningful match nothing.
    """
    frag = symbols.strip()
    n_sym = sum(1 for c in frag if c in ".-")
    if n_sym < min_symbols:
        return {}
    scores: dict[str, float] = {}
    for cand in candidates:
        pat = morse_pattern(cand)
        if not pat:
            continue
        # the transmitter repeats: group, long gap (' '), group, ...
        repeated = " ".join([pat] * 3)
        if frag in repeated:
            scores[cand] = min(1.0, n_sym / max(1, sum(1 for c in pat if c in ".-")))
    return scores
