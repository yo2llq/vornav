"""`python -m vornav.navdb`: serve the navigation database to the other modules."""

from __future__ import annotations

import dataclasses
from typing import Optional

from ..common.bus import RpcServer
from ..common.config import Config
from ..common.service import Service, run_module
from .store import NavDb


class NavDbService(Service):
    poll_ms = 10  # keep request latency low; this module does nothing else

    def __init__(self, cfg: Config, ctx=None):
        super().__init__("navdb", cfg, ctx=ctx)
        self.rpc = RpcServer(self.ctx, cfg.general.run_dir, "navdb")
        self.db: Optional[NavDb] = None
        self.requests = 0
        self.error = ""

    def on_start(self) -> None:
        try:
            self.db = NavDb(self.cfg.nav.db_path)
            self.log.info("database %s: %d stations", self.cfg.nav.db_path, self.db.count())
        except Exception as exc:  # noqa: BLE001 - keep serving errors instead of crashing
            self.error = str(exc)
            self.status = "error"
            self.log.error("cannot open navigation database: %s", exc)

    def on_tick(self, now: float) -> None:
        while True:
            req = self.rpc.poll_request(0)
            if req is None:
                return
            self.requests += 1
            try:
                self.rpc.reply(self.handle(req))
            except Exception as exc:  # noqa: BLE001
                self.log.exception("request failed")
                self.rpc.reply({"ok": False, "error": str(exc)})

    def handle(self, req: dict) -> dict:
        if self.db is None:
            return {"ok": False, "error": self.error or "database not open"}
        op = req.get("op")
        if op == "by_freq":
            st = self.db.by_freq(int(req["freq_khz"]), req.get("lat"), req.get("lon"), req.get("radius_nm"))
            return {"ok": True, "stations": [dataclasses.asdict(s) for s in st]}
        if op == "near":
            st = self.db.near(float(req["lat"]), float(req["lon"]), float(req["radius_nm"]), int(req.get("limit", 500)))
            return {"ok": True, "stations": [dataclasses.asdict(s) for s in st]}
        if op == "frequencies":
            return {"ok": True, "frequencies": self.db.all_frequencies()}
        if op == "info":
            return {"ok": True, "info": {"stations": self.db.count(), **self.db.meta()}}
        return {"ok": False, "error": f"unknown op {op!r}"}

    def on_stop(self) -> None:
        self.rpc.close()
        if self.db:
            self.db.close()

    def info(self) -> dict:
        meta = {}
        if self.db:
            try:
                meta = self.db.meta()
            except Exception:  # noqa: BLE001
                pass
        return {"requests": self.requests, "stations": self.db.count() if self.db else 0, "error": self.error, "meta": meta}


def main() -> None:
    run_module(lambda cfg, args: NavDbService(cfg), "Navigation database service")


if __name__ == "__main__":
    main()
