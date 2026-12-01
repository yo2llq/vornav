"""Quality gates applied to every demodulated channel.

Anything outside the nominal VOR signal parameters is rejected, because it is
most likely noise, an ILS localizer, a co-channel station or an overloaded
front end.  The reason is published so the dashboard can show why.
"""

from __future__ import annotations

from typing import Optional

from ..common.config import DemodCfg
from .vor import ChannelResult


def gate(res: ChannelResult, cfg: DemodCfg) -> Optional[str]:
    """Return None when the channel passes, otherwise a short reason string."""
    if res.snr_db < cfg.min_cn_db:
        return f"low SNR ({res.snr_db:.1f} dB)"
    if abs(res.carrier_offset_hz) > cfg.carrier_search_hz * 0.95:
        return f"carrier offset {res.carrier_offset_hz:.0f} Hz"
    if not (cfg.mod30_min <= res.mod30 <= cfg.mod30_max):
        return f"30 Hz depth {res.mod30:.2f} out of range"
    if not (cfg.dev_min_hz <= res.dev_hz <= cfg.dev_max_hz):
        return f"deviation {res.dev_hz:.0f} Hz out of range"
    return None
