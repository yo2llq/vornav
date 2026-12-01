"""Brokerless ZeroMQ message bus.

Every module owns exactly one PUB socket, bound at ``<run_dir>/<name>.pub``.
Subscribers connect to the publishers they care about and filter by topic
prefix.  Nothing sits in the middle: if a module crashes, only its own
messages stop, and ZeroMQ reconnects subscribers automatically when it comes
back.  Request/reply (the navigation database) uses a separate REP socket.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Iterable, Optional

import zmq

from .messages import pack, unpack

log = logging.getLogger(__name__)


def ipc_path(run_dir: str, name: str, suffix: str = "pub") -> str:
    return os.path.join(run_dir, f"{name}.{suffix}")


class Publisher:
    def __init__(self, ctx: zmq.Context, run_dir: str, name: str, sndhwm: int = 200):
        os.makedirs(run_dir, exist_ok=True)
        self.path = ipc_path(run_dir, name)
        if os.path.exists(self.path):
            os.unlink(self.path)  # stale socket file from a previous run
        self.sock = ctx.socket(zmq.PUB)
        self.sock.setsockopt(zmq.SNDHWM, sndhwm)
        self.sock.setsockopt(zmq.LINGER, 0)
        self.sock.bind("ipc://" + self.path)
        self.dropped = 0

    def send(self, topic: str, obj: Any, blob: Optional[bytes] = None) -> bool:
        frames: list = [topic.encode(), pack(obj)]
        if blob is not None:
            frames.append(blob)
        try:
            self.sock.send_multipart(frames, flags=zmq.NOBLOCK, copy=blob is None)
            return True
        except zmq.Again:
            self.dropped += 1
            return False

    def close(self) -> None:
        try:
            self.sock.close(0)
        finally:
            if os.path.exists(self.path):
                try:
                    os.unlink(self.path)
                except OSError:
                    pass


class Subscriber:
    def __init__(
        self,
        ctx: zmq.Context,
        run_dir: str,
        sources: Iterable[str],
        topics: Iterable[str],
        rcvhwm: int = 200,
    ):
        self.sock = ctx.socket(zmq.SUB)
        self.sock.setsockopt(zmq.RCVHWM, rcvhwm)
        self.sock.setsockopt(zmq.LINGER, 0)
        for src in sources:
            self.sock.connect("ipc://" + ipc_path(run_dir, src))
        for topic in topics:
            self.sock.setsockopt(zmq.SUBSCRIBE, topic.encode())

    def recv(self, timeout_ms: int = 0):
        """Return (topic, message, blob) or None when nothing arrived."""
        if self.sock.poll(timeout_ms) == 0:
            return None
        frames = self.sock.recv_multipart()
        topic = frames[0].decode()
        try:
            obj = unpack(topic, frames[1])
        except Exception:  # noqa: BLE001 - never let one bad frame kill a module
            log.exception("undecodable message on %s", topic)
            return None
        blob = frames[2] if len(frames) > 2 else None
        return topic, obj, blob

    def close(self) -> None:
        self.sock.close(0)


class RpcServer:
    """REP socket speaking msgpack dicts (used by the navigation database)."""

    def __init__(self, ctx: zmq.Context, run_dir: str, name: str):
        import msgpack

        self._mp = msgpack
        os.makedirs(run_dir, exist_ok=True)
        self.path = ipc_path(run_dir, name, "rep")
        if os.path.exists(self.path):
            os.unlink(self.path)
        self.sock = ctx.socket(zmq.REP)
        self.sock.setsockopt(zmq.LINGER, 0)
        self.sock.bind("ipc://" + self.path)

    def poll_request(self, timeout_ms: int = 0) -> Optional[dict]:
        if self.sock.poll(timeout_ms) == 0:
            return None
        raw = self.sock.recv()
        try:
            req = self._mp.unpackb(raw, raw=False)
            return req if isinstance(req, dict) else {"op": "?"}
        except Exception:  # noqa: BLE001
            return {"op": "?"}

    def reply(self, data: Any) -> None:
        self.sock.send(self._mp.packb(data, use_bin_type=True))

    def close(self) -> None:
        self.sock.close(0)
        if os.path.exists(self.path):
            try:
                os.unlink(self.path)
            except OSError:
                pass


class RpcClient:
    """REQ client with a timeout and automatic socket re-creation
    (the "lazy pirate" pattern), so a restarted server never wedges a client."""

    def __init__(self, ctx: zmq.Context, run_dir: str, name: str, timeout_ms: int = 1500):
        import msgpack

        self._mp = msgpack
        self.ctx = ctx
        self.endpoint = "ipc://" + ipc_path(run_dir, name, "rep")
        self.timeout_ms = timeout_ms
        self.sock: Optional[zmq.Socket] = None
        self._connect()

    def _connect(self) -> None:
        if self.sock is not None:
            self.sock.close(0)
        self.sock = self.ctx.socket(zmq.REQ)
        self.sock.setsockopt(zmq.LINGER, 0)
        self.sock.connect(self.endpoint)

    def call(self, request: dict) -> Optional[Any]:
        """Return the reply, or None on timeout (the caller decides what to do)."""
        assert self.sock is not None
        try:
            self.sock.send(self._mp.packb(request, use_bin_type=True))
            if self.sock.poll(self.timeout_ms) == 0:
                self._connect()
                return None
            return self._mp.unpackb(self.sock.recv(), raw=False)
        except zmq.ZMQError:
            self._connect()
            return None

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close(0)
            self.sock = None
