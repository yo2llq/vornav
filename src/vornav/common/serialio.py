"""A serial port that reconnects by itself (USB adapters get unplugged in flight)."""

from __future__ import annotations

import logging
import time
from typing import Optional

import serial

log = logging.getLogger("serial")


class Port:
    def __init__(self, device: str, baud: int, retry_s: float = 2.0):
        self.device = device
        self.baud = baud
        self.retry_s = retry_s
        self.ser: Optional[serial.Serial] = None
        self.error = ""
        self._next_try = 0.0

    @property
    def is_open(self) -> bool:
        return self.ser is not None

    def ensure_open(self) -> bool:
        if self.ser is not None:
            return True
        now = time.monotonic()
        if now < self._next_try:
            return False
        self._next_try = now + self.retry_s
        try:
            # exclusive=False: the same port may be opened by two modules (TX in one, RX in the other)
            self.ser = serial.Serial(self.device, self.baud, bytesize=8, parity="N", stopbits=1,
                                     timeout=0, write_timeout=0.5, exclusive=False)
            self.error = ""
            log.info("opened %s @ %d", self.device, self.baud)
            return True
        except (serial.SerialException, OSError, ValueError) as exc:
            if str(exc) != self.error:
                log.warning("cannot open %s: %s", self.device, exc)
            self.error = str(exc)
            self.ser = None
            return False

    def close(self) -> None:
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:  # noqa: BLE001
                pass
        self.ser = None

    def _fail(self, exc: Exception) -> None:
        self.error = str(exc)
        log.warning("%s: %s", self.device, exc)
        self.close()

    def write(self, data: bytes) -> bool:
        if not self.ensure_open():
            return False
        try:
            self.ser.write(data)
            return True
        except (serial.SerialException, OSError) as exc:
            self._fail(exc)
            return False

    def read(self) -> bytes:
        if not self.ensure_open():
            return b""
        try:
            n = self.ser.in_waiting
            return self.ser.read(n) if n else b""
        except (serial.SerialException, OSError) as exc:
            self._fail(exc)
            return b""
