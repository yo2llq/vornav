"""Typed configuration loaded from TOML.

Search order for the file: explicit path, $VORNAV_CONFIG, /etc/vornav/vornav.toml,
./config/vornav.toml.  Every key has a default, so an empty file is valid.
Unknown keys are errors: on an appliance a typo must fail loudly at start-up.
"""

from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass, field
from typing import Optional

from .dcutil import from_dict


@dataclass
class General:
    run_dir: str = "/run/vornav"
    state_dir: str = "/var/lib/vornav"
    log_level: str = "INFO"
    heartbeat_s: float = 1.0


@dataclass
class DongleCfg:
    name: str = "sdr0"
    source: str = "rtlsdr"  # rtlsdr | iqfile | sim
    device_index: int = 0
    ppm: float = 0.0
    gain_db: float = 0.0  # 0 = use [sdr].gain_db
    iq_file: str = ""  # for source = "iqfile" (raw interleaved uint8 I/Q)
    iq_center_hz: float = 0.0  # centre frequency the IQ file was recorded at
    scenario: str = ""  # for source = "sim": TOML scenario file
    sim_speed: float = 1.0  # for source = "sim": run faster than real time (tests only)


@dataclass
class SdrCfg:
    # Must be a multiple of 48 kHz.  1.2 MS/s keeps the Raspberry Pi 3B+ comfortably
    # real-time; 2.4 MS/s halves the number of scan windows but doubles the CPU load.
    # Measure on the target with `vornav-bench` before changing it.
    sample_rate: float = 1_200_000.0
    gain_db: float = 28.0  # fixed manual gain; AGC is never used
    settle_s: float = 0.15  # samples discarded after each retune
    usable_fraction: float = 0.70  # share of the sample rate treated as usable
    dc_guard_khz: float = 20.0  # keep wanted channels this far from the LO spur
    dongles: list[DongleCfg] = field(default_factory=lambda: [DongleCfg()])


@dataclass
class NavCfg:
    db_path: str = "/boot/firmware/vornav/navdb.sqlite"  # FAT boot partition: read-only in flight, writable only for updates
    initial_lat: Optional[float] = None  # start-up position hint (optional)
    initial_lon: Optional[float] = None
    default_altitude_ft: float = 4000.0  # used until an altitude source exists
    max_range_nm: float = 150.0
    horizon_margin_nm: float = 15.0


@dataclass
class TunerCfg:
    dwell_s: float = 2.0
    ident_dwell_s: float = 12.0
    ident_interval_s: float = 90.0
    max_stations: int = 8
    resend_after_s: float = 3.0
    replan_s: float = 20.0
    min_dist_nm: float = 8.0  # never rely on a station this close (cone of confusion, saturation)
    dead_after: int = 3  # consecutive "no carrier" results before a station is set aside
    dead_cooldown_s: float = 90.0
    window_budget: float = 0.6  # a full scan cycle may use at most this share of aggregator.max_age_s


@dataclass
class DemodCfg:
    bearing_sign: int = 1  # +1 or -1: calibrate against a VOT / known radial
    cal_offset_deg: float = 0.0  # fixed offset added to every radial
    min_cn_db: float = 12.0  # carrier-to-noise needed to accept a channel
    screen_cn_db: float = 8.0  # cheap spectral screening before demodulating
    mod30_min: float = 0.15
    mod30_max: float = 0.45
    dev_min_hz: float = 380.0
    dev_max_hz: float = 580.0
    carrier_search_hz: float = 3000.0
    segments: int = 4  # sub-blocks used to estimate the bearing scatter
    sigma_floor_deg: float = 0.1
    ident_enabled: bool = True
    workers: int = 1  # demodulator processes; channels are split between them (Pi 3B+ has 4 cores)


@dataclass
class AggregatorCfg:
    max_age_s: float = 20.0
    publish_hz: float = 1.0
    use_prior_for_candidates: bool = True


@dataclass
class SolverCfg:
    sigma_sys_deg: float = 1.5  # ground + airborne VOR system error (1 sigma)
    min_stations: int = 2
    motion_sigma_mps: float = 40.0  # position uncertainty growth with measurement age
    max_sigma_m: float = 20000.0  # refuse fixes worse than this
    chi2_alpha: float = 0.001  # consistency test false-alarm probability
    prior_radius_km: float = 150.0
    prior_max_age_s: float = 300.0
    max_combos: int = 400
    hdop_scale_m: float = 250.0  # nominal metres per HDOP unit in the NMEA output
    # Ground speed / track derived from successive VOR fixes.  Off by default: it is only
    # indicative, and wrong motion data fed to avionics is worse than none.
    publish_motion: bool = False
    speed_window_s: float = 120.0
    speed_min_span_s: float = 60.0
    stale_publish_s: float = 2.0  # publish an explicit "no fix" when no radials arrive for this long
    # Compare every radial with the G3X GPS position to measure each station's declination in flight
    # (shown on the dashboard, downloadable as a --declination-overrides file). Needs [aux] enabled.
    declination_calibration: bool = True


@dataclass
class NmeaCfg:
    """Serial position output to the avionics (the section keeps its historical name)."""

    enabled: bool = True
    # "aviation": Garmin "Aviation" RS-232 format, what a G3X GDU accepts on an RS-232 channel set to
    #             "Aviation In" (the G3X has no NMEA *input* option).
    # "nmea":     NMEA 0183 RMC/GGA/GSA/VTG, for other equipment.
    format: str = "aviation"
    device: str = "/dev/ttyUSB0"  # USB-RS232 adapter; /dev/serial0 for the GPIO UART
    baud: int = 9600
    rate_hz: float = 1.0
    sentences: list[str] = field(default_factory=lambda: ["RMC", "GGA", "GSA", "VTG"])
    talker: str = "GP"
    fix_quality: int = 6  # GGA quality indicator (6 = estimated)
    mode_indicator: str = "E"  # RMC/VTG mode (E = estimated)
    stale_s: float = 5.0  # after this the output switches to "no fix"
    # True: while neither the G3X nor the RTC has verified the clock, nothing is transmitted;
    # position and time are only shown on the dashboard.
    # False: transmit anyway, using the free-running software clock.
    require_trusted_time: bool = True
    unknown_motion: str = "empty"  # empty | zero: speed/course when not known


@dataclass
class AuxCfg:
    enabled: bool = False
    device: str = ""  # empty: the same port as [nmea] (full duplex RS-232)
    baud: int = 0  # 0: same as [nmea]
    stale_s: float = 3.0


@dataclass
class TimeCfg:
    """Clock policy: the Raspberry Pi software clock is the primary clock.

    * G3X NMEA time (when valid) disciplines it and, periodically, the DS3231 RTC.
    * Without the G3X, the DS3231 is read periodically and used to correct the software clock.
    * Without either, the software clock free-runs (reported as untrusted).
    """

    enabled: bool = True
    rtc_sysfs: str = "/sys/class/rtc/rtc0"
    rtc_device: str = "/dev/rtc0"
    use_rtc: bool = True
    use_g3x_time: bool = True
    step_threshold_s: float = 0.5  # step the software clock when it is further off than this
    rtc_check_interval_s: float = 600.0  # how often the RTC is compared with the software clock
    rtc_write_interval_s: float = 3600.0  # how often a G3X-verified clock is written to the RTC
    g3x_max_age_s: float = 5.0  # G3X time older than this is ignored
    trust_hold_s: float = 7200.0  # the clock stays "trusted" this long after the last verification
    min_valid_year: int = 2025  # earlier dates are treated as an unset clock


@dataclass
class WebCfg:
    host: str = "0.0.0.0"
    port: int = 8080
    push_hz: float = 2.0


@dataclass
class Config:
    general: General = field(default_factory=General)
    nav: NavCfg = field(default_factory=NavCfg)
    sdr: SdrCfg = field(default_factory=SdrCfg)
    tuner: TunerCfg = field(default_factory=TunerCfg)
    demod: DemodCfg = field(default_factory=DemodCfg)
    aggregator: AggregatorCfg = field(default_factory=AggregatorCfg)
    solver: SolverCfg = field(default_factory=SolverCfg)
    nmea: NmeaCfg = field(default_factory=NmeaCfg)
    aux: AuxCfg = field(default_factory=AuxCfg)
    timekeeper: TimeCfg = field(default_factory=TimeCfg)
    web: WebCfg = field(default_factory=WebCfg)

    # -- derived helpers -------------------------------------------------
    def capture_names(self) -> list[str]:
        return [f"sdr_capture_{d.name}" for d in self.sdr.dongles]

    def demod_names(self) -> list[str]:
        if self.demod.workers <= 1:
            return ["vor_demod"]
        return [f"vor_demod_{k}" for k in range(self.demod.workers)]

    def publisher_names(self) -> list[str]:
        """Every bus publisher the dashboard may listen to."""
        names = self.capture_names() + self.demod_names() + [
            "tuner",
            "aggregator",
            "solver",
            "nmea_out",
            "navdb",
        ]
        if self.aux.enabled:
            names.append("aux_in")
        if self.timekeeper.enabled:
            names.append("timekeeper")
        return names

    def validate(self) -> None:
        fs = self.sdr.sample_rate
        if abs(fs / 48_000.0 - round(fs / 48_000.0)) > 1e-9:
            raise ValueError("sdr.sample_rate must be a multiple of 48000 Hz")
        if not self.sdr.dongles:
            raise ValueError("at least one [[sdr.dongles]] entry is required")
        names = [d.name for d in self.sdr.dongles]
        if len(set(names)) != len(names):
            raise ValueError("dongle names must be unique")
        for n in names:
            if not n or not all(c.isalnum() or c in "_-" for c in n):
                raise ValueError(f"dongle name {n!r}: use letters, digits, '_' and '-' only (it becomes a systemd unit name)")
        for d in self.sdr.dongles:
            if d.source not in ("rtlsdr", "iqfile", "sim"):
                raise ValueError(f"dongle {d.name}: unknown source {d.source!r}")
        if self.demod.bearing_sign not in (1, -1):
            raise ValueError("demod.bearing_sign must be 1 or -1")
        if self.demod.workers < 1:
            raise ValueError("demod.workers must be at least 1")
        if self.nmea.format not in ("aviation", "nmea"):
            raise ValueError("nmea.format must be 'aviation' or 'nmea'")
        if self.nmea.unknown_motion not in ("empty", "zero"):
            raise ValueError("nmea.unknown_motion must be 'empty' or 'zero'")
        if self.nmea.fix_quality not in range(0, 9):
            raise ValueError("nmea.fix_quality must be 0..8")
        for s in self.nmea.sentences:
            if s not in ("RMC", "GGA", "GSA", "VTG", "GLL", "ZDA", "PGRME"):
                raise ValueError(f"nmea.sentences: unsupported sentence {s!r}")


DEFAULT_PATHS = ("/etc/vornav/vornav.toml", "config/vornav.toml")


def find_config_path(path: Optional[str] = None) -> Optional[str]:
    if path:
        return path
    env = os.environ.get("VORNAV_CONFIG")
    if env:
        return env
    for p in DEFAULT_PATHS:
        if os.path.isfile(p):
            return p
    return None


def load_config(path: Optional[str] = None) -> Config:
    found = find_config_path(path)
    data: dict = {}
    if found:
        with open(found, "rb") as fh:
            data = tomllib.load(fh)
    cfg = from_dict(Config, data, strict=True)
    cfg.validate()
    return cfg


def check_main(argv: Optional[list[str]] = None) -> int:
    """`vornav-check-config [file]`: validate a configuration file."""
    argv = sys.argv[1:] if argv is None else argv
    try:
        cfg = load_config(argv[0] if argv else None)
    except Exception as exc:  # noqa: BLE001 - report any problem to the user
        print(f"CONFIG ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"config OK ({len(cfg.sdr.dongles)} dongle(s), nmea on {cfg.nmea.device} @ {cfg.nmea.baud})")
    return 0


if __name__ == "__main__":
    raise SystemExit(check_main())
