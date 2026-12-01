"""Pure aggregation logic: latest radial per frequency, ageing, candidate stations
and ident confirmation.  No I/O, so it can be tested without any process."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from ..common import geo
from ..common.messages import RadialMeasurement, SetItem, StationRef, VorSet
from ..vor_demod.ident import match_ident

Lookup = Callable[[int, Optional[float], Optional[float], Optional[float]], Optional[list]]

CACHE_TTL_S = 30.0
CACHE_MOVE_NM = 20.0
MIN_FRAGMENT_REJECT = 8  # Morse symbols needed before a non-match counts as a mismatch


@dataclass
class _Track:
    last: RadialMeasurement
    n_obs: int = 1
    symbols: str = ""
    symbols_t: float = 0.0
    text: Optional[str] = None
    text_t: float = 0.0


@dataclass
class _Cache:
    t: float
    pos: Optional[tuple[float, float]]
    stations: list[StationRef] = field(default_factory=list)


class Tracker:
    def __init__(self, lookup: Lookup, max_age_s: float = 20.0, range_nm: float = 150.0, ident_memory_s: float = 120.0):
        self.lookup = lookup
        self.max_age_s = max_age_s
        self.range_nm = range_nm
        self.ident_memory_s = ident_memory_s
        self.tracks: dict[int, _Track] = {}
        self.cache: dict[int, _Cache] = {}
        self.dropped: dict[int, str] = {}  # freq -> why it is not in the set (for the dashboard)

    def add(self, m: RadialMeasurement) -> None:
        tr = self.tracks.get(m.freq_khz)
        if tr is None:
            tr = self.tracks[m.freq_khz] = _Track(m)
        elif m.t_utc >= tr.last.t_utc:
            tr.last = m
            tr.n_obs += 1
        else:
            return  # out-of-order, older than what we hold
        if m.ident_symbols:
            tr.symbols, tr.symbols_t = m.ident_symbols, m.t_utc
        if m.ident_text:
            tr.text, tr.text_t = m.ident_text, m.t_utc

    def _candidates(self, freq: int, prior: Optional[tuple[float, float]], now: float) -> Optional[list[StationRef]]:
        c = self.cache.get(freq)
        if c is not None and now - c.t < CACHE_TTL_S:
            moved = (c.pos is None) != (prior is None) or (
                prior is not None and c.pos is not None
                and geo.distance_nm(c.pos[0], c.pos[1], prior[0], prior[1]) > CACHE_MOVE_NM)
            if not moved:
                return c.stations
        lat, lon = prior if prior else (None, None)
        res = self.lookup(freq, lat, lon, self.range_nm if prior else None)
        if res is None:  # database unavailable: reuse an old answer if we have one
            return c.stations if c is not None else None
        self.cache[freq] = _Cache(now, prior, res)
        return res

    def _apply_ident(self, tr: _Track, cands: list[StationRef], now: float):
        """Return (candidates, ident, ident_ok) after using the Morse evidence."""
        idents = sorted({c.ident for c in cands})
        if tr.text and now - tr.text_t < self.ident_memory_s:
            hits = [c for c in cands if c.ident.upper() == tr.text.upper()]
            if hits:
                return hits, tr.text, True
            return [], tr.text, False
        if tr.symbols and now - tr.symbols_t < self.ident_memory_s:
            scores = match_ident(tr.symbols, idents)
            if scores:
                hits = [c for c in cands if c.ident in scores]
                best = max(scores, key=scores.get)
                return hits, best if len(scores) == 1 else None, True
            n_sym = sum(1 for ch in tr.symbols if ch in ".-")
            if n_sym >= MIN_FRAGMENT_REJECT:
                return [], None, False
        return cands, None, None

    def build(self, now: float, prior: Optional[tuple[float, float]]) -> VorSet:
        items: list[SetItem] = []
        self.dropped.clear()
        for freq in list(self.tracks):
            tr = self.tracks[freq]
            age = now - tr.last.t_utc
            if age > max(self.max_age_s, self.ident_memory_s):
                del self.tracks[freq]
                continue
            if age > self.max_age_s:
                continue
            cands = self._candidates(freq, prior, now)
            if cands is None:
                self.dropped[freq] = "navigation database unavailable"
                continue
            if not cands:
                self.dropped[freq] = "no station on this frequency in range"
                continue
            cands, ident, ok = self._apply_ident(tr, cands, now)
            if not cands:
                self.dropped[freq] = "Morse ident does not match any candidate"
                continue
            m = tr.last
            items.append(SetItem(
                freq_khz=freq, t_utc=m.t_utc, age_s=age, bearing_mag_deg=m.bearing_mag_deg,
                sigma_deg=m.sigma_deg, snr_db=m.snr_db, dongle=m.dongle, n_obs=tr.n_obs,
                ident=ident, ident_ok=ok, candidates=list(cands)))
        items.sort(key=lambda i: i.freq_khz)
        return VorSet(t_utc=now, items=items)
