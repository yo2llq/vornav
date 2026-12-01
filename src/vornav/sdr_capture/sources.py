"""IQ sources behind one non-blocking interface.

    src.request(center_hz, n_samples, settle_samples, gain_db)   # start one capture
    src.poll() -> Block | None                                   # None until it is done
    src.error  -> str                                            # non-empty when the hardware failed

``rtlsdr`` runs the blocking driver calls in a worker thread so the module's event loop keeps
sending heartbeats.  ``iqfile`` and ``sim`` are for development and tests."""

from __future__ import annotations

import logging
import math
import os
import queue
import threading
import time
import tomllib
from dataclasses import dataclass
from typing import Optional

import numpy as np

from ..common import geo
from ..common.config import Config, DongleCfg

log = logging.getLogger("source")


@dataclass
class Block:
    raw: bytes  # interleaved uint8 I/Q
    t_start: float  # time of the first sample (system clock)
    center_hz: float
    fs: float
    gain_db: float


class Source:
    error = ""

    def __init__(self, fs: float):
        self.fs = fs

    def request(self, center_hz: float, n_samples: int, settle_samples: int, gain_db: float) -> None:
        raise NotImplementedError

    def poll(self) -> Optional[Block]:
        raise NotImplementedError

    def close(self) -> None:
        pass


# ----------------------------------------------------------------- RTL-SDR
class RtlSdrSource(Source):
    def __init__(self, fs: float, dongle: DongleCfg, default_gain_db: float):
        super().__init__(fs)
        self.dc = dongle
        self.default_gain = default_gain_db
        self.req: "queue.Queue" = queue.Queue(maxsize=1)
        self.out: "queue.Queue" = queue.Queue(maxsize=1)
        self.stop_ev = threading.Event()
        self.sdr = None
        self.cur_center = None
        self.cur_gain = None
        self.thread = threading.Thread(target=self._run, name=f"rtlsdr-{dongle.name}", daemon=True)
        self.thread.start()

    # -- public ----------------------------------------------------------
    def request(self, center_hz, n_samples, settle_samples, gain_db):
        try:
            self.req.get_nowait()
        except queue.Empty:
            pass
        self.req.put((center_hz, n_samples, settle_samples, gain_db or self.dc.gain_db or self.default_gain))

    def poll(self):
        try:
            return self.out.get_nowait()
        except queue.Empty:
            return None

    def close(self):
        self.stop_ev.set()
        self.thread.join(5)
        self._close_dev()

    # -- worker ----------------------------------------------------------
    def _open(self):
        from rtlsdr import RtlSdr  # imported late: needs librtlsdr, absent on development machines

        sdr = RtlSdr(device_index=self.dc.device_index)
        sdr.sample_rate = self.fs
        if self.dc.ppm:
            sdr.freq_correction = int(round(self.dc.ppm))
        sdr.center_freq = 100e6
        self.sdr = sdr
        self.cur_center = self.cur_gain = None
        log.info("opened RTL-SDR #%d", self.dc.device_index)

    def _close_dev(self):
        if self.sdr is not None:
            try:
                self.sdr.close()
            except Exception:  # noqa: BLE001
                pass
        self.sdr = None

    def _run(self):
        while not self.stop_ev.is_set():
            try:
                job = self.req.get(timeout=0.2)
            except queue.Empty:
                continue
            center, n, settle, gain = job
            try:
                if self.sdr is None:
                    self._open()
                if self.cur_gain != gain:
                    self.sdr.gain = float(gain)  # manual gain: AGC is never used
                    self.cur_gain = gain
                if self.cur_center != center:
                    self.sdr.center_freq = center
                    self.cur_center = center
                if settle > 0:
                    self.sdr.read_bytes(2 * settle)  # discard the retune transient
                t0 = time.time()
                raw = self.sdr.read_bytes(2 * n)
                self.error = ""
                blk = Block(bytes(raw), t0, center, self.fs, float(gain))
                try:
                    self.out.get_nowait()
                except queue.Empty:
                    pass
                self.out.put(blk)
            except Exception as exc:  # noqa: BLE001 - USB errors of every kind
                self.error = f"{type(exc).__name__}: {exc}"
                log.error("RTL-SDR: %s", self.error)
                self._close_dev()
                self.stop_ev.wait(3.0)  # back off, the next request reopens the dongle


# --------------------------------------------------------------- IQ file
class IqFileSource(Source):
    """Replays a raw uint8 IQ recording in a loop at a fixed centre frequency."""

    def __init__(self, fs: float, dongle: DongleCfg):
        super().__init__(fs)
        self.data = np.fromfile(dongle.iq_file, dtype=np.uint8)
        self.center = dongle.iq_center_hz
        self.pos = 0
        self.pending = None
        self.due = 0.0

    def request(self, center_hz, n_samples, settle_samples, gain_db):
        self.pending = (n_samples, gain_db)
        self.due = time.time() + (n_samples + settle_samples) / self.fs

    def poll(self):
        if self.pending is None or time.time() < self.due:
            return None
        n, gain = self.pending
        self.pending = None
        need = 2 * n
        idx = (self.pos + np.arange(need)) % self.data.size
        self.pos = (self.pos + need) % self.data.size
        return Block(self.data[idx].tobytes(), time.time() - n / self.fs, self.center, self.fs, gain)


# -------------------------------------------------------------- simulator
class SimSource(Source):
    """Synthesises what an aircraft at a given position would receive from the stations in the
    navigation database (free-space amplitude, radio-horizon limited), including Morse idents."""

    def __init__(self, fs: float, dongle: DongleCfg, cfg: Config):
        super().__init__(fs)
        from ..navdb.store import NavDb

        sc = {}
        if dongle.scenario:
            with open(dongle.scenario, "rb") as fh:
                sc = tomllib.load(fh)
        ac = sc.get("aircraft", {})
        self.lat0, self.lon0 = float(ac.get("lat", 45.6)), float(ac.get("lon", 21.9))
        self.alt_ft = float(ac.get("alt_ft", 5000.0))
        self.gs_mps = float(ac.get("gs_kt", 0.0)) * geo.NM / 3600.0
        self.trk = float(ac.get("trk_deg", 0.0))
        self.noise = float(sc.get("noise_rms", 0.01))
        self.amp_ref = float(sc.get("amp_at_50nm", 0.06))
        self.speed = max(dongle.sim_speed, 0.01)
        self.seed = int(sc.get("seed", 1))
        # [true_declination] IDENT = degrees: the station's real alignment when it differs from the
        # database (to test declination errors and their in-flight calibration)
        self.true_dec = {k.upper(): float(v) for k, v in sc.get("true_declination", {}).items()}
        self.t_origin = time.time()
        self.stations = NavDb(cfg.nav.db_path).near(self.lat0, self.lon0, 400.0, limit=2000)
        self.pending = None
        self.due = 0.0
        self.k = 0

    def position(self, t: float) -> tuple[float, float]:
        d = self.gs_mps * (t - self.t_origin)
        if d <= 0:
            return self.lat0, self.lon0
        return geo.forward(self.lat0, self.lon0, self.trk, d)

    def request(self, center_hz, n_samples, settle_samples, gain_db):
        self.pending = (center_hz, n_samples, gain_db)
        self.due = time.time() + (n_samples + settle_samples) / self.fs / self.speed

    def poll(self):
        if self.pending is None or time.time() < self.due:
            return None
        from ..sim.vor_signal import SimStation, synth_iq

        center, n, gain = self.pending
        self.pending = None
        t_start = time.time() - n / self.fs / self.speed
        lat, lon = self.position(t_start + n / self.fs / 2)
        sts = []
        for st in self.stations:
            off = st.freq_khz * 1e3 - center
            if abs(off) > 0.46 * self.fs:
                continue
            az_sta_to_ac, dist = geo.inverse(st.lat, st.lon, lat, lon)
            dist_nm = dist / geo.NM
            if dist_nm > geo.radio_horizon_nm(self.alt_ft, st.elev_ft) or dist_nm < 0.3:
                continue
            dec = self.true_dec.get(st.ident.upper(), st.var_deg or 0.0)
            mag = geo.mag_radial_from_true(az_sta_to_ac, dec, st.aligned_true_north)
            amp = min(0.3, self.amp_ref * 50.0 / max(dist_nm, 5.0))
            period = 10.0
            sts.append(SimStation(off, mag, amp=amp, ident=st.ident, ident_period_s=period,
                                  ident_phase_s=(st.id * 1.37) % period, carrier_phase=(st.id * 0.77) % 6.28))
        self.k += 1
        raw = synth_iq(sts, n, self.fs, noise_rms=self.noise, seed=self.seed + self.k, t0=t_start - self.t_origin)
        return Block(raw, t_start, center, self.fs, gain)


def make_source(cfg: Config, dongle: DongleCfg) -> Source:
    fs = cfg.sdr.sample_rate
    if dongle.source == "rtlsdr":
        return RtlSdrSource(fs, dongle, cfg.sdr.gain_db)
    if dongle.source == "iqfile":
        if not os.path.isfile(dongle.iq_file):
            raise FileNotFoundError(dongle.iq_file)
        return IqFileSource(fs, dongle)
    if dongle.source == "sim":
        return SimSource(fs, dongle, cfg)
    raise ValueError(dongle.source)
