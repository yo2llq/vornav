"""`python -m vornav.webui`: read-only status dashboard (Starlette + uvicorn).

The dashboard only listens to the bus; it can never change what the other modules do."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from typing import Any, Optional

from ..common.config import Config
from ..common.messages import (T_AUX_STATE, T_CAP_STATUS, T_DECL_CAL, T_FIX, T_HEARTBEAT, T_NMEA_STATUS, T_RADIAL, T_REJECT,
                               T_SPECTRUM, T_TIME_STATUS, T_TUNE_PLAN, T_VOR_SET)
from ..common.service import Service, run_module
from .state import State

STATIC = os.path.join(os.path.dirname(__file__), "static")
TOPICS = [T_HEARTBEAT, T_CAP_STATUS, T_SPECTRUM, T_RADIAL, T_REJECT, T_TUNE_PLAN, T_VOR_SET, T_FIX,
          T_NMEA_STATUS, T_AUX_STATE, T_TIME_STATUS, T_DECL_CAL]


def make_app(state: State, push_hz: float = 2.0):
    from starlette.applications import Starlette
    from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
    from starlette.routing import Mount, Route
    from starlette.staticfiles import StaticFiles

    async def index(request):
        return FileResponse(os.path.join(STATIC, "index.html"), headers={"Cache-Control": "no-cache"})

    async def api_state(request):
        return JSONResponse(state.snapshot(), headers={"Cache-Control": "no-store"})

    async def api_spectrum(request):
        return JSONResponse(state.spectrum(), headers={"Cache-Control": "no-store"})

    async def decl_csv(request):
        from ..solver.calibration import overrides_csv

        msg = state.decl_msg
        if msg is None:
            return PlainTextResponse("no in-flight calibration data yet (needs the G3X GPS)\n", status_code=404)
        name = time.strftime("inflight-declinations-%Y%m%d-%H%M.csv", time.gmtime(msg.t_utc))
        return PlainTextResponse(overrides_csv(msg), media_type="text/csv",
                                 headers={"Content-Disposition": f'attachment; filename="{name}"'})

    async def healthz(request):
        return PlainTextResponse("ok")

    async def stream(request):
        async def gen():
            period = 1.0 / max(push_hz, 0.2)
            while True:
                if await request.is_disconnected():
                    return
                yield f"data: {json.dumps(state.snapshot())}\n\n"
                await asyncio.sleep(period)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    return Starlette(routes=[
        Route("/", index),
        Route("/healthz", healthz),
        Route("/api/state", api_state),
        Route("/api/spectrum", api_spectrum),
        Route("/api/declinations.csv", decl_csv),
        Route("/api/stream", stream),
        Mount("/static", StaticFiles(directory=STATIC), name="static"),
    ])


class WebService(Service):
    def __init__(self, cfg: Config, ctx=None, serve: bool = True):
        srcs = [n for n in cfg.publisher_names()]
        super().__init__("webui", cfg, sources=srcs, topics=TOPICS, ctx=ctx, rcvhwm=500)
        self.state = State(cfg)
        self.serve = serve
        self.server = None
        self.thread: Optional[threading.Thread] = None
        self.error = ""

    def on_start(self) -> None:
        if not self.serve:
            return
        import uvicorn

        app = make_app(self.state, self.cfg.web.push_hz)
        conf = uvicorn.Config(app, host=self.cfg.web.host, port=self.cfg.web.port, log_level="warning",
                              access_log=False, lifespan="off")
        self.server = uvicorn.Server(conf)
        self.server.install_signal_handlers = lambda: None  # we own the signals
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        try:
            self.server.run()
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)
            self.status = "error"
            self.log.error("web server stopped: %s", exc)

    def on_message(self, topic: str, msg: Any, blob: Optional[bytes]) -> None:
        self.state.update(topic, msg)

    def on_stop(self) -> None:
        if self.server is not None:
            self.server.should_exit = True
            if self.thread:
                self.thread.join(3)

    def info(self) -> dict:
        return {"port": self.cfg.web.port, "error": self.error}


def main() -> None:
    run_module(lambda cfg, args: WebService(cfg), "status dashboard")


if __name__ == "__main__":
    main()
