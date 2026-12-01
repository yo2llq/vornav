"""Client for the navigation database service (REQ/REP over ipc)."""

from __future__ import annotations

from typing import Optional

import zmq

from ..common.bus import RpcClient
from ..common.dcutil import from_dict
from ..common.messages import StationRef


class NavDbClient:
    """Every method returns None when the service did not answer in time, so the
    caller can tell "database unavailable" apart from "no such station"."""

    def __init__(self, ctx: zmq.Context, run_dir: str, timeout_ms: int = 1500):
        self.rpc = RpcClient(ctx, run_dir, "navdb", timeout_ms)

    @staticmethod
    def _stations(reply) -> Optional[list[StationRef]]:
        if not isinstance(reply, dict) or not reply.get("ok"):
            return None
        return [from_dict(StationRef, s) for s in reply.get("stations", [])]

    def by_freq(self, freq_khz: int, lat: Optional[float] = None, lon: Optional[float] = None,
                radius_nm: Optional[float] = None) -> Optional[list[StationRef]]:
        return self._stations(self.rpc.call({"op": "by_freq", "freq_khz": freq_khz, "lat": lat, "lon": lon, "radius_nm": radius_nm}))

    def near(self, lat: float, lon: float, radius_nm: float, limit: int = 500) -> Optional[list[StationRef]]:
        return self._stations(self.rpc.call({"op": "near", "lat": lat, "lon": lon, "radius_nm": radius_nm, "limit": limit}))

    def frequencies(self) -> Optional[list[int]]:
        reply = self.rpc.call({"op": "frequencies"})
        return list(reply["frequencies"]) if isinstance(reply, dict) and reply.get("ok") else None

    def info(self) -> Optional[dict]:
        reply = self.rpc.call({"op": "info"})
        return reply.get("info") if isinstance(reply, dict) and reply.get("ok") else None

    def close(self) -> None:
        self.rpc.close()
