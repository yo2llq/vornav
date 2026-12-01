"""Bus message definitions.

Every message is a dataclass serialised with msgpack.  Each topic maps to
exactly one dataclass (TOPICS).  Large binary payloads (IQ samples) travel as
an extra ZeroMQ frame next to the msgpack header.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import msgpack

from .dcutil import from_dict, to_dict

# ----------------------------------------------------------------- topics
T_HEARTBEAT = "hb"
T_TUNE_CMD = "tune.cmd"
T_TUNE_PLAN = "tune.plan"
T_CAP_STATUS = "cap.status"
T_IQ_BLOCK = "iq.block"
T_SPECTRUM = "spec.snap"
T_RADIAL = "vor.radial"
T_REJECT = "vor.reject"
T_VOR_SET = "vor.set"
T_FIX = "pos.fix"
T_NMEA_STATUS = "nmea.status"
T_AUX_STATE = "aux.state"
T_AUX_TIME = "aux.time"
T_TIME_STATUS = "time.status"
T_DECL_CAL = "cal.decl"


# ------------------------------------------------------------------ system
@dataclass
class Heartbeat:
    name: str
    t_utc: float
    pid: int = 0
    uptime_s: float = 0.0
    status: str = "ok"  # ok | degraded | error
    version: str = ""
    info: dict[str, Any] = field(default_factory=dict)


# ------------------------------------------------------------ tuning / RF
@dataclass
class ChannelExpect:
    freq_khz: int
    station_ids: list[int] = field(default_factory=list)


@dataclass
class TuneCmd:
    seq: int
    dongle: str
    center_hz: float
    dwell_s: float
    gain_db: Optional[float] = None
    purpose: str = "scan"  # scan | ident
    expect: list[ChannelExpect] = field(default_factory=list)
    t_utc: float = 0.0


@dataclass
class PlanWindow:
    center_hz: float
    freqs_khz: list[int]
    dwell_s: float
    dongle: str
    purpose: str = "scan"
    score: float = 0.0


@dataclass
class TunePlan:
    t_utc: float
    windows: list[PlanWindow] = field(default_factory=list)
    mode: str = "track"  # track | survey
    note: str = ""


@dataclass
class CaptureStatus:
    dongle: str
    t_utc: float
    state: str  # idle | settling | reading | error
    source: str = ""
    center_hz: float = 0.0
    fs: float = 0.0
    gain_db: float = 0.0
    plan_seq: int = -1
    clip_frac: float = 0.0
    level_dbfs: float = -99.0
    blocks: int = 0
    error: str = ""


@dataclass
class IqBlock:
    """Header of an IQ block; the samples follow as a separate binary frame."""

    seq: int
    plan_seq: int
    dongle: str
    t_utc: float
    center_hz: float
    fs: float
    n_samples: int
    gain_db: float
    dwell_s: float
    purpose: str = "scan"
    expect: list[ChannelExpect] = field(default_factory=list)
    clip_frac: float = 0.0
    fmt: str = "u8iq"


@dataclass
class SpectrumSnap:
    dongle: str
    t_utc: float
    center_hz: float
    fs: float
    bins_db: list[float] = field(default_factory=list)


# ------------------------------------------------------------ measurements
@dataclass
class RadialMeasurement:
    dongle: str
    plan_seq: int
    t_utc: float
    freq_khz: int
    bearing_mag_deg: float
    sigma_deg: float
    snr_db: float
    mod30: float
    dev_hz: float
    carrier_offset_hz: float = 0.0
    n_cycles: int = 0
    ident_symbols: str = ""  # Morse fragment, "." "-" and "/" between letters
    ident_text: Optional[str] = None  # complete decode when available


@dataclass
class RadialReject:
    dongle: str
    t_utc: float
    freq_khz: int
    reason: str
    snr_db: float = 0.0
    mod30: float = 0.0
    dev_hz: float = 0.0


@dataclass
class StationRef:
    id: int
    ident: str
    name: str
    type: str
    freq_khz: int
    lat: float
    lon: float
    elev_ft: float = 0.0
    var_deg: Optional[float] = None  # station magnetic variation, east positive
    aligned_true_north: bool = False
    range_nm: float = 0.0
    country: str = ""
    var_source: str = ""  # where var_deg came from (openaip, ourairports, aip, inflight, ...)


@dataclass
class SetItem:
    freq_khz: int
    t_utc: float
    age_s: float
    bearing_mag_deg: float
    sigma_deg: float
    snr_db: float
    dongle: str = ""
    n_obs: int = 1
    ident: Optional[str] = None
    ident_ok: Optional[bool] = None  # None unknown, True confirmed, False mismatch
    candidates: list[StationRef] = field(default_factory=list)


@dataclass
class VorSet:
    t_utc: float
    items: list[SetItem] = field(default_factory=list)


# ------------------------------------------------------------------ position
@dataclass
class FixStation:
    id: int
    ident: str
    freq_khz: int
    radial_true_deg: float
    resid_deg: float
    dist_nm: float
    sigma_deg: float
    lat: float = 0.0
    lon: float = 0.0
    var_deg: Optional[float] = None


@dataclass
class Fix:
    t_utc: float
    status: str  # ok | degraded | none
    reason: str = ""
    lat: Optional[float] = None
    lon: Optional[float] = None
    alt_m: Optional[float] = None
    sigma_major_m: Optional[float] = None
    sigma_minor_m: Optional[float] = None
    ellipse_az_deg: Optional[float] = None
    hdop: Optional[float] = None
    n_used: int = 0
    chi2: Optional[float] = None
    dof: int = 0
    meas_age_s: float = 0.0
    gs_kt: Optional[float] = None
    trk_deg: Optional[float] = None  # true
    mag_var_deg: Optional[float] = None  # local magnetic variation estimate (mean of the stations used, east positive)
    stations: list[FixStation] = field(default_factory=list)


@dataclass
class NmeaStatus:
    t_utc: float
    state: str  # valid | degraded | nofix | stopped
    port: str = ""
    baud: int = 0
    rate_hz: float = 0.0
    tx_ok: bool = False
    time_trusted: bool = False
    last_sentences: list[str] = field(default_factory=list)
    error: str = ""
    format: str = ""


@dataclass
class AuxState:
    t_utc: float
    source: str = "g3x"
    gps_valid: bool = False
    gps_utc: Optional[float] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    alt_m: Optional[float] = None
    gs_kt: Optional[float] = None
    trk_deg: Optional[float] = None
    sentences_ok: int = 0
    sentences_bad: int = 0


@dataclass
class AuxTime:
    t_utc: float  # local clock when the sentence arrived
    gps_utc: float  # UTC claimed by the sentence (epoch seconds)
    valid: bool = True
    source: str = "g3x"


@dataclass
class TimeStatus:
    t_utc: float
    trusted: bool  # clock verified by the G3X or the RTC recently enough
    source: str = "system"  # g3x | rtc | system: what last verified the software clock
    rtc_ok: bool = False
    rtc_present: bool = False
    rtc_offset_s: Optional[float] = None  # RTC minus software clock (whole-second resolution)
    g3x_ok: bool = False
    g3x_offset_s: Optional[float] = None  # G3X time minus software clock (median)
    verified_age_s: Optional[float] = None
    last_sync_utc: Optional[float] = None  # last time the software clock was verified/corrected
    last_rtc_write_utc: Optional[float] = None
    drift_ppm: Optional[float] = None  # software clock drift measured against the G3X
    steps: int = 0
    note: str = ""


@dataclass
class DeclEstimate:
    id: int
    ident: str
    freq_khz: int
    db_var_deg: Optional[float]
    db_var_source: str
    est_var_deg: float  # station declination that fits the G3X GPS positions (east positive)
    spread_deg: float  # robust 1-sigma scatter of the individual estimates
    n: int
    mean_dist_nm: float


@dataclass
class DeclCal:
    """In-flight station declination calibration against the G3X GPS position."""

    t_utc: float
    items: list[DeclEstimate] = field(default_factory=list)
    samples: int = 0
    note: str = ""


TOPICS: dict[str, type] = {
    T_HEARTBEAT: Heartbeat,
    T_TUNE_CMD: TuneCmd,
    T_TUNE_PLAN: TunePlan,
    T_CAP_STATUS: CaptureStatus,
    T_IQ_BLOCK: IqBlock,
    T_SPECTRUM: SpectrumSnap,
    T_RADIAL: RadialMeasurement,
    T_REJECT: RadialReject,
    T_VOR_SET: VorSet,
    T_FIX: Fix,
    T_NMEA_STATUS: NmeaStatus,
    T_AUX_STATE: AuxState,
    T_AUX_TIME: AuxTime,
    T_TIME_STATUS: TimeStatus,
    T_DECL_CAL: DeclCal,
}


def pack(obj: Any) -> bytes:
    data = to_dict(obj) if hasattr(obj, "__dataclass_fields__") else obj
    return msgpack.packb(data, use_bin_type=True)


def unpack(topic: str, payload: bytes) -> Any:
    data = msgpack.unpackb(payload, raw=False)
    cls = TOPICS.get(topic)
    if cls is None:
        # Allow prefix-compatible topics such as "vor.radial.extra".
        for name, c in TOPICS.items():
            if topic.startswith(name):
                cls = c
                break
    if cls is None or not isinstance(data, dict):
        return data
    return from_dict(cls, data, strict=False)
