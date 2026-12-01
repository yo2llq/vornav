"""`vornav-measure`: measure one VOR channel directly (no database lookup, no fix).

Use it to check the antenna and gain, to calibrate the bearing against a VOR test facility (VOT)
or a known position, and to listen to the Morse ident.

    vornav-measure --freq 113.50                        # radio: live measurement for ~10 s
    vornav-measure --freq 113.50 --ident ALF --at 45.6,21.9
        # expected radial from the database for a known aircraft position, and the correction to use
    vornav-measure --freq 108.20 --expect-radial 0      # a VOT transmits a fixed radial (usually 0 or 180)
    vornav-measure --file rec.u8 --file-center 113.0 --freq 113.50
"""

from __future__ import annotations

import argparse
import sys
import time
from typing import Optional

from ..common import geo
from ..common.config import DemodCfg, DongleCfg, load_config
from ..common.messages import ChannelExpect, IqBlock
from ..vor_demod.engine import DemodEngine


def capture(freq_khz: int, fs: float, seconds: float, gain_db: float, dongle: DongleCfg, file: Optional[str],
            file_center_hz: float) -> tuple[bytes, float]:
    """Return (raw uint8 IQ, centre frequency)."""
    n = int(seconds * 100) * int(fs / 100)
    if file:
        import numpy as np

        data = np.fromfile(file, dtype=np.uint8)
        if data.size < 2 * n:
            n = data.size // 2
        return data[: 2 * n].tobytes(), file_center_hz
    from ..sdr_capture.sources import RtlSdrSource

    center = freq_khz * 1e3 + 150_000.0  # keep the channel clear of the RTL-SDR's DC spur
    src = RtlSdrSource(fs, dongle, gain_db)
    try:
        src.request(center, n, int(0.3 * fs), gain_db)
        t_end = time.time() + seconds + 30
        while time.time() < t_end:
            blk = src.poll()
            if blk is not None:
                return blk.raw, center
            if src.error:
                raise RuntimeError(src.error)
            time.sleep(0.05)
        raise RuntimeError("timed out waiting for the dongle")
    finally:
        src.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=None)
    ap.add_argument("--freq", type=float, required=True, help="channel frequency in MHz, e.g. 113.50")
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--gain", type=float, default=None, help="dB (default: [sdr].gain_db)")
    ap.add_argument("--ident", help="expected station ident, to look up its position and variation in the database")
    ap.add_argument("--at", help="aircraft position LAT,LON (degrees) for a bearing calibration")
    ap.add_argument("--expect-radial", type=float, help="known magnetic radial, e.g. 0 for a VOT")
    ap.add_argument("--file", help="raw uint8 IQ recording instead of a dongle")
    ap.add_argument("--file-center", type=float, default=0.0, help="recording centre frequency in MHz")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    fs = cfg.sdr.sample_rate
    gain = args.gain if args.gain is not None else cfg.sdr.gain_db
    freq_khz = int(round(args.freq * 1000))
    try:
        raw, center = capture(freq_khz, fs, args.seconds, gain, cfg.sdr.dongles[0], args.file, args.file_center * 1e6)
    except Exception as exc:  # noqa: BLE001
        print(f"capture failed: {exc}", file=sys.stderr)
        return 2
    n = len(raw) // 2
    hdr = IqBlock(seq=1, plan_seq=1, dongle="measure", t_utc=time.time(), center_hz=center, fs=fs, n_samples=n,
                  gain_db=gain, dwell_s=n / fs, expect=[ChannelExpect(freq_khz)])
    # measure with neutral calibration so that the numbers printed are the raw radial
    dcfg = DemodCfg(**{**cfg.demod.__dict__, "bearing_sign": 1, "cal_offset_deg": 0.0})
    res = DemodEngine(dcfg, cfg.sdr.usable_fraction).process(hdr, raw)
    if not res.radials:
        why = res.rejects[0].reason if res.rejects else "nothing"
        print(f"no usable VOR signal at {args.freq:.2f} MHz ({why}).  Check the antenna, the gain and the frequency.")
        return 1
    r = res.radials[0]
    print(f"{args.freq:.2f} MHz: radial {r.bearing_mag_deg:6.1f} deg (raw), scatter {r.sigma_deg:.2f} deg, "
          f"C/N {r.snr_db:.0f} dB, 30 Hz AM {r.mod30 * 100:.0f} %, deviation {r.dev_hz:.0f} Hz, carrier offset {r.carrier_offset_hz:+.0f} Hz")
    print(f"Morse ident: {r.ident_text or r.ident_symbols or 'not decoded (needs a 4 s+ capture; ident repeats every ~10 s)'}")

    expected: Optional[float] = args.expect_radial
    if args.at:
        lat, lon = (float(x) for x in args.at.split(","))
        db_path = cfg.nav.db_path
        from ..navdb.store import NavDb

        try:
            stations = NavDb(db_path).by_freq(freq_khz)
        except Exception as exc:  # noqa: BLE001
            print(f"cannot read the navigation database: {exc}", file=sys.stderr)
            return 2
        if args.ident:
            stations = [s for s in stations if s.ident.upper() == args.ident.upper()] or stations
        if not stations:
            print(f"no station on {args.freq:.2f} MHz in the database")
            return 1
        st = min(stations, key=lambda s: geo.distance_nm(lat, lon, s.lat, s.lon))
        az, d = geo.inverse(st.lat, st.lon, lat, lon)
        expected = geo.mag_radial_from_true(az, st.var_deg or 0.0, st.aligned_true_north)
        print(f"station {st.ident} ({st.name}), {d / geo.NM:.1f} NM away: expected radial {expected:.1f} deg magnetic")
    if expected is not None:
        diff = geo.wrap180(r.bearing_mag_deg - expected)
        mirrored = geo.wrap180(-r.bearing_mag_deg - expected)
        print(f"measured - expected = {diff:+.1f} deg")
        if abs(diff) < 3.0:
            print("-> bearing_sign = 1, cal_offset_deg = 0 is fine")
        else:
            print(f"-> if this is a single measurement near the facility: try cal_offset_deg = {-diff:+.1f}")
            print(f"   (if a second measurement at a different bearing does not fit, the sense is mirrored:"
                  f" bearing_sign = -1 would give an error of {mirrored:+.1f} deg here)")
        print("   Position error of a few km moves the expected radial a lot close to the station: measure 20+ NM away.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
