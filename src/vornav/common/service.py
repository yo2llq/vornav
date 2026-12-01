"""Base class for every VOR-Fix module (one process each).

A module subclasses :class:`Service`, lists the publishers/topics it listens
to, and implements ``on_message`` / ``on_tick``.  The base class provides the
bus sockets, a 1 Hz heartbeat (shown on the dashboard), clean shutdown on
SIGTERM/SIGINT and the systemd watchdog ping.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import sys
import threading
import time
from typing import Any, Iterable, Optional

import zmq

from .. import __version__
from .bus import Publisher, Subscriber
from .config import Config, load_config
from .messages import T_HEARTBEAT, Heartbeat


def sd_notify(message: str) -> None:
    """Minimal sd_notify(3): no-op when not started by systemd."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.sendall(message.encode())
    except OSError:
        pass


class Service:
    """Single-threaded event loop around one PUB and one SUB socket."""

    poll_ms = 50

    def __init__(
        self,
        name: str,
        cfg: Config,
        sources: Iterable[str] = (),
        topics: Iterable[str] = (),
        ctx: Optional[zmq.Context] = None,
        rcvhwm: int = 200,
        sndhwm: int = 200,
    ):
        self.name = name
        self.cfg = cfg
        self.log = logging.getLogger(name)
        self.ctx = ctx or zmq.Context()
        self._own_ctx = ctx is None
        self.pub = Publisher(self.ctx, cfg.general.run_dir, name, sndhwm=sndhwm)
        self.sub = Subscriber(self.ctx, cfg.general.run_dir, list(sources), list(topics), rcvhwm=rcvhwm)
        self._stop = False
        self._t0 = time.monotonic()
        self._next_hb = 0.0
        self.status = "ok"

    # ---- hooks for subclasses ------------------------------------------
    def on_start(self) -> None:
        pass

    def on_message(self, topic: str, msg: Any, blob: Optional[bytes]) -> None:
        pass

    def on_tick(self, now: float) -> None:
        pass

    def on_stop(self) -> None:
        pass

    def info(self) -> dict:
        """Module-specific state included in every heartbeat."""
        return {}

    # ---- helpers ---------------------------------------------------------
    def publish(self, topic: str, obj: Any, blob: Optional[bytes] = None) -> bool:
        return self.pub.send(topic, obj, blob)

    def stop(self) -> None:
        self._stop = True

    def _heartbeat(self, now: float) -> None:
        if time.monotonic() < self._next_hb:
            return
        self._next_hb = time.monotonic() + self.cfg.general.heartbeat_s
        try:
            info = self.info()
        except Exception:  # noqa: BLE001
            self.log.exception("info() failed")
            info = {}
        self.publish(
            T_HEARTBEAT,
            Heartbeat(
                name=self.name,
                t_utc=now,
                pid=os.getpid(),
                uptime_s=time.monotonic() - self._t0,
                status=self.status,
                version=__version__,
                info=info,
            ),
        )
        sd_notify("WATCHDOG=1")

    # ---- main loop -------------------------------------------------------
    def step(self, timeout_ms: Optional[int] = None) -> None:
        """One loop iteration (also used directly by the unit tests)."""
        timeout = self.poll_ms if timeout_ms is None else timeout_ms
        handled = 0
        while handled < 50:
            item = self.sub.recv(timeout if handled == 0 else 0)
            if item is None:
                break
            topic, msg, blob = item
            try:
                self.on_message(topic, msg, blob)
            except Exception:  # noqa: BLE001 - a bad message must not kill the module
                self.log.exception("error handling %s", topic)
            handled += 1
        now = time.time()
        try:
            self.on_tick(now)
        except Exception:  # noqa: BLE001
            self.log.exception("error in on_tick")
            self.status = "degraded"
        self._heartbeat(now)

    def run(self) -> None:
        # Signal handlers can only be installed from the main thread; a module
        # embedded in a thread (tests, tools) is stopped with stop() instead.
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, lambda *_: self.stop())
            signal.signal(signal.SIGINT, lambda *_: self.stop())
        self.log.info("starting (v%s)", __version__)
        try:
            self.on_start()
            sd_notify("READY=1")
            while not self._stop:
                self.step()
        finally:
            sd_notify("STOPPING=1")
            try:
                self.on_stop()
            finally:
                self.sub.close()
                self.pub.close()
                if self._own_ctx:
                    self.ctx.term()
            self.log.info("stopped")


def setup_logging(level: str = "INFO") -> None:
    # journald adds timestamps, so keep the format short
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(name)s: %(levelname)s: %(message)s",
        stream=sys.stderr,
    )


def parse_args(description: str, extra=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=description)
    p.add_argument("--config", help="path to vornav.toml")
    p.add_argument("--check", action="store_true", help="validate the config and exit")
    if extra:
        extra(p)
    return p.parse_args()


def run_module(factory, description: str, extra=None) -> None:
    """Common ``__main__`` for all modules: ``run_module(lambda cfg, args: Module(cfg), ...)``."""
    args = parse_args(description, extra)
    cfg = load_config(args.config)
    setup_logging(cfg.general.log_level)
    if args.check:
        print("config OK")
        return
    factory(cfg, args).run()
