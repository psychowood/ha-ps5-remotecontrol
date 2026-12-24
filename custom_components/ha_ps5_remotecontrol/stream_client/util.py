"""Utility helpers for the Remote Play stream client."""

from __future__ import annotations

import logging
import select
import time
from binascii import hexlify

_LOGGER = logging.getLogger(__name__)


def strxor(a: bytes, b: bytes) -> bytes:
    """XOR two equal-length byte strings."""
    if len(a) != len(b):
        raise ValueError(f"strxor inputs must have equal length ({len(a)} != {len(b)})")
    if not a:
        return b""
    return (int.from_bytes(a, "big") ^ int.from_bytes(b, "big")).to_bytes(len(a), "big")


def format_regist_key(regist_key: str) -> str:
    """Format RegistKey hex string into numeric user-credential."""
    first = bytes.fromhex(regist_key).decode()
    if len(first) % 2 != 0:
        first = "0" + first
    return str(int.from_bytes(bytes.fromhex(first), "big"))


def log_bytes(name: str, data: bytes) -> None:
    """Log byte payloads at debug level."""
    if _LOGGER.isEnabledFor(logging.DEBUG):
        _LOGGER.debug("Length: %s, %s: %s", len(data), name, hexlify(data))


def from_b(_bytes: bytes, order: str = "big") -> int:
    """Return int from bytes."""
    return int.from_bytes(_bytes, order)


def to_b(_int: int, length: int = 2, order: str = "big") -> bytes:
    """Return bytes from int."""
    return int.to_bytes(_int, length, order)


def listener(name: str, sock, handle, stop_event) -> None:
    """Blocking socket listener loop for background receiver threads."""
    _LOGGER.debug("Thread Started: %s", name)
    stop_event.clear()
    while not stop_event.is_set():
        available, _, _ = select.select([sock], [], [], 0.01)
        if sock in available:
            data = sock.recv(4096)
            if len(data) > 0:
                handle(data)
            else:
                stop_event.set()
        time.sleep(0.001)

    sock.close()
    _LOGGER.info("%s Stopped", name)
