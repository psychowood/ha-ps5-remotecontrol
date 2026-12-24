"""Remote Play Takion Session without external requests/pyee/netifaces dependencies."""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import struct
import time
from base64 import b64decode, b64encode
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from enum import IntEnum, auto
from functools import partial
from struct import pack_into
from typing import Union

from .const import (
    DEFAULT_SESSION_TIMEOUT,
    FPS,
    OS_TYPE,
    RP_CRYPT_SIZE,
    RP_PORT,
    RP_VERSION_PS4,
    RP_VERSION_PS5,
    TYPE_PS4,
    TYPE_PS5,
    USER_AGENT,
    Quality,
    Resolution,
    StreamType,
)
from .crypt import SessionCipher
from .errors import RemotePlayError, RPErrorHandler
from .keys import (
    SESSION_KEY_0_PS4,
    SESSION_KEY_0_PS5,
    SESSION_KEY_1_PS4,
    SESSION_KEY_1_PS5,
)
from .receiver import AVReceiver
from .stream import RPStream
from .util import log_bytes

_LOGGER = logging.getLogger(__name__)

RP_INIT_URL = "/sie/{}/rp/sess/init"
RP_SESSION_URL = "/sie/{}/rp/sess/ctrl"

DID_PREFIX = b"\x00\x18\x00\x00\x00\x07\x00\x40\x00\x80"
CTRL_CONNECT_DELAY = 0.2
_KEYBOARD_ENABLE_SIGNATURE = bytes.fromhex("00000001000005ae0000000000000000")

RP_ERROR = RPErrorHandler()

HOST_TYPES = {
    TYPE_PS4: {
        "keys": (SESSION_KEY_0_PS4, SESSION_KEY_1_PS4),
        "version": RP_VERSION_PS4,
    },
    TYPE_PS5: {
        "keys": (SESSION_KEY_0_PS5, SESSION_KEY_1_PS5),
        "version": RP_VERSION_PS5,
    },
}


class _SimpleEvents:
    """Minimal thread-safe-friendly event emitter replacing pyee."""

    def __init__(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._loop = loop
        self._handlers: dict[str, list[Callable]] = defaultdict(list)

    def on(self, event: str, handler: Callable) -> None:
        self._handlers[event].append(handler)

    def emit(self, event: str, *args) -> None:
        for handler in list(self._handlers.get(event, ())):
            try:
                handler(*args)
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Error in session event handler for %s", event)

    def remove_all_listeners(self) -> None:
        self._handlers.clear()


def _get_headers(host_type: str, host: str, regist_key: str) -> dict[str, str]:
    return {
        "Host": f"{host}:{RP_PORT}",
        "User-Agent": USER_AGENT,
        "Connection": "close",
        "Content-Length": "0",
        "RP-Registkey": regist_key,
        "Rp-Version": HOST_TYPES[host_type]["version"],
    }


def _get_session_headers(
    host_type: str,
    host: str,
    auth: str,
    did: str,
    os_type: str,
    bitrate: str,
    stream_type: str,
) -> dict[str, str]:
    headers = {
        "Host": f"{host}:{RP_PORT}",
        "User-Agent": USER_AGENT,
        "Connection": "keep-alive",
        "Content-Length": "0",
        "RP-Auth": auth,
        "RP-Version": HOST_TYPES[host_type]["version"],
        "RP-Did": did,
        "RP-ControllerType": "3",
        "RP-ClientType": "11",
        "RP-OSType": os_type,
        "RP-ConPath": "1",
        "RP-StartBitrate": bitrate,
    }
    if host_type == TYPE_PS5:
        headers["RP-StreamingType"] = stream_type
    return headers


def _get_stream_type(stream_type: StreamType) -> bytes:
    value = int(stream_type)
    return bytes(
        [
            value & 255,
            (value >> 8) & 255,
            (value >> 16) & 255,
            (value >> 24) & 255,
        ]
    )


def _get_rp_nonce(host_type: str, nonce: bytes) -> bytes:
    session_key = HOST_TYPES[host_type]["keys"][0]
    rp_nonce = bytearray(RP_CRYPT_SIZE)
    key = session_key[((nonce[0] >> 3) * 112) :]
    for index in range(RP_CRYPT_SIZE):
        shift = nonce[index] - 45 - index if host_type == TYPE_PS5 else nonce[index] + 54 + index
        shift ^= key[index]
        rp_nonce[index] = shift % 256
    return bytes(rp_nonce)


def _get_aes_key(host_type: str, nonce: bytes, rp_key: bytes) -> bytes:
    aes_key = bytearray(16)
    session_key = HOST_TYPES[host_type]["keys"][1]
    key = session_key[((nonce[7] >> 3) * 112) :]
    for index in range(RP_CRYPT_SIZE):
        if host_type == TYPE_PS5:
            shift = rp_key[index] + 24 + index
            shift ^= nonce[index]
            shift ^= key[index]
        else:
            shift = (key[index] ^ rp_key[index]) + 33 + index
            shift ^= nonce[index]
        aes_key[index] = shift % 256
    return bytes(aes_key)


def _gen_did() -> bytes:
    return b"".join([DID_PREFIX, os.urandom(16), bytes(6)])


def _http_get_raw(
    host: str, port: int, path: str, headers: dict[str, str], keep_open: bool, timeout: float = 3.0
) -> tuple[int, dict[str, str], socket.socket | None]:
    """Perform a minimal HTTP/1.1 GET and optionally return the connected raw socket."""
    sock = socket.create_connection((host, port), timeout=timeout)
    try:
        lines = [f"GET {path} HTTP/1.1"]
        for key, value in headers.items():
            lines.append(f"{key}: {value}")
        raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
        sock.sendall(raw_req)

        # Peek so we consume only up to the end of HTTP headers (\r\n\r\n)
        buf = bytearray()
        while True:
            chunk = sock.recv(4096, socket.MSG_PEEK)
            if not chunk:
                break
            buf = bytearray(chunk)
            sep = buf.find(b"\r\n\r\n")
            if sep != -1:
                sock.recv(sep + 4)
                header_bytes = bytes(buf[:sep])
                break
            # Fallback if headers exceed single peek window
            consumed = sock.recv(len(chunk))
            buf.extend(consumed)
            if len(buf) > 16384:
                raise RemotePlayError("HTTP response headers too large")
        else:
            raise RemotePlayError("Unexpected EOF reading HTTP headers")

        header_lines = header_bytes.decode("latin-1").split("\r\n")
        status_parts = header_lines[0].split(" ", 2)
        status_code = int(status_parts[1])
        resp_headers: dict[str, str] = {}
        for line in header_lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                resp_headers[k.strip()] = v.strip()

        if keep_open and status_code == 200:
            return status_code, resp_headers, sock
        sock.close()
        return status_code, resp_headers, None
    except Exception:
        sock.close()
        raise


class Session:
    """Async Remote Play Takion Session."""

    HEADER_LENGTH = 8

    class State(IntEnum):
        INIT = auto()
        RUNNING = auto()
        READY = auto()
        STOP = auto()

    class MessageType(IntEnum):
        LOGIN_PIN_REQUEST = 0x04
        LOGIN_PIN_RESPONSE = 0x8004
        LOGIN = 0x05
        SESSION_ID = 0x33
        HEARTBEAT_REQUEST = 0xFE
        HEARTBEAT_RESPONSE = 0x1FE
        STANDBY = 0x50
        KEYBOARD_ENABLE = 0x0D
        KEYBOARD_ENABLE_TOGGLE = 0x20
        KEYBOARD_OPEN = 0x21
        KEYBOARD_CLOSE_REMOTE = 0x22
        KEYBOARD_TEXT_CHANGE_REQ = 0x23
        KEYBOARD_TEXT_CHANGE_RES = 0x24
        KEYBOARD_CLOSE_REQ = 0x25

    class ServerType(IntEnum):
        UNKNOWN = -1
        PS4 = 0
        PS4_PRO = 1
        PS5 = 2

    class _Protocol(asyncio.Protocol):
        def __init__(self, session: Session) -> None:
            self._transport = None
            self._session = session

        def connection_made(self, transport: asyncio.BaseTransport) -> None:
            _LOGGER.debug("Control channel connected")
            self._transport = transport

        def connection_lost(self, exc: Exception | None) -> None:
            error = ""
            if not self._session.is_stopped and not self._session.error:
                error = str(exc) if exc else "Session disconnected unexpectedly"
                self._session.error = error
            _LOGGER.debug("Session Connection Lost; error: %s", error)
            self._session.stop()

        def data_received(self, data: bytes) -> None:
            self._session._handle(data)

        def close(self) -> None:
            if self._transport is None:
                return
            try:
                sock = self._transport.get_extra_info("socket")
                if sock is not None:
                    try:
                        # Send TCP RST on close so the console releases the pairing slot immediately
                        sock.setsockopt(
                            socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                        )
                    except OSError:
                        pass
                self._transport.abort()
            except Exception as error:  # pylint: disable=broad-except
                _LOGGER.warning("Session Transport did not close cleanly: %s", error)

        @property
        def transport(self) -> asyncio.BaseTransport:
            return self._transport

    def __init__(
        self,
        host: str,
        regist_key: str,
        rp_key: Union[str, bytes],
        *,
        host_type: str = TYPE_PS5,
        loop: asyncio.AbstractEventLoop | None = None,
        receiver: AVReceiver | None = None,
        resolution: Union[Resolution, str, int] = "540p",
        fps: Union[FPS, str, int] = "low",
        quality: Union[Quality, str, int] = "low",
        codec: str = "h264",
        hdr: bool = False,
    ) -> None:
        self.error = ""
        self.reason_code: str | None = None
        self.disconnect_reason = ""
        self._host = host
        self._type = host_type.upper()
        self._regist_key = regist_key
        self._rp_key = bytes.fromhex(rp_key) if isinstance(rp_key, str) else rp_key
        self._session_id = b""
        self._server_type = Session.ServerType.UNKNOWN
        self._sock: socket.socket | None = None
        self._rx_buf = bytearray()
        self._keyboard_counter = 0
        self._keyboard_open = False
        self._keyboard_enabled = False
        self._hb_last = 0.0
        self._cipher: SessionCipher | None = None
        self._state = Session.State.INIT
        self._stream: RPStream | None = None
        self._receiver: AVReceiver | None = None
        self._events: _SimpleEvents | None = _SimpleEvents(loop)
        self._loop = loop
        self._protocol: Session._Protocol | None = None
        self._tasks: list[asyncio.Task] = []
        self._thread_executor: ThreadPoolExecutor | None = ThreadPoolExecutor(max_workers=4)

        self._ready_event: asyncio.Event | None = None
        self._stop_event: asyncio.Event | None = None

        self._quality = Quality.parse(quality)
        self._fps = FPS.parse(fps)
        self._resolution = Resolution.parse(resolution)

        codec = (codec or "h264").lower()
        self._codec = codec

        stream_type = codec.split("_")[0]
        if hdr and not codec.startswith("h264"):
            stream_type = f"{stream_type}_hdr"
        self._stream_type = StreamType.parse(stream_type)

        if self._codec.split("_")[0].upper() not in self._stream_type.name:
            raise ValueError(
                f"Codec: {self._codec} does not match stream type: {self._stream_type.name}"
            )
        self.set_receiver(receiver)

    def __del__(self) -> None:
        if getattr(self, "_state", Session.State.STOP) != Session.State.STOP:
            self.stop()

    def _set_lowest_stream(self) -> None:
        self._quality = Quality.VERY_LOW
        self._resolution = Resolution.RESOLUTION_360P
        self._fps = FPS.LOW

    def _parse_init(self, status_code: int, resp_headers: dict[str, str]) -> bytes | None:
        if status_code != 200:
            reason_hex = resp_headers.get("RP-Application-Reason") or resp_headers.get(
                "rp-application-reason"
            )
            if reason_hex:
                self.reason_code = reason_hex.lower()
                reason_int = int.from_bytes(bytes.fromhex(reason_hex), "big")
                self.error = RP_ERROR(reason_int)
            else:
                self.error = f"Init failed with HTTP {status_code}"
            _LOGGER.error("Failed to Init Session: %s", self.error)
            return None
        nonce = resp_headers.get("RP-Nonce") or resp_headers.get("rp-nonce")
        return b64decode(nonce.encode()) if nonce is not None else None

    def _get_session_headers(self, nonce: bytes) -> dict[str, str]:
        stream_type = _get_stream_type(self.stream_type)
        rp_nonce = _get_rp_nonce(self.type, nonce)
        aes_key = _get_aes_key(self.type, nonce, self._rp_key)
        self._cipher = SessionCipher(self.type, aes_key, rp_nonce, counter=0)

        regist_key = b"".join([bytes.fromhex(self._regist_key), bytes(8)])
        auth = b64encode(self._cipher.encrypt(regist_key)).decode()
        did = b64encode(self._cipher.encrypt(_gen_did())).decode()
        os_type = b64encode(
            self._cipher.encrypt(OS_TYPE.encode().ljust(10, b"\x00"))
        ).decode()
        bitrate = b64encode(self._cipher.encrypt(bytes(4))).decode()
        stream_type_enc = b64encode(self._cipher.encrypt(stream_type)).decode()
        return _get_session_headers(
            self.type, self.host, auth, did, os_type, bitrate, stream_type_enc
        )

    def _authenticate(self, nonce: bytes) -> bool:
        headers = self._get_session_headers(nonce)
        path = RP_SESSION_URL.format(self.type.lower())
        try:
            status_code, resp_headers, sock = _http_get_raw(
                self.host, RP_PORT, path, headers, keep_open=True, timeout=3.0
            )
        except OSError as err:
            self.error = f"Control connection failed: {err}"
            return False

        server_type = resp_headers.get("RP-Server-Type") or resp_headers.get(
            "rp-server-type"
        )
        if status_code != 200 or server_type is None or sock is None:
            reason_hex = resp_headers.get("RP-Application-Reason") or resp_headers.get(
                "rp-application-reason"
            )
            if reason_hex:
                self.reason_code = reason_hex.lower()
                self.error = RP_ERROR(int.from_bytes(bytes.fromhex(reason_hex), "big"))
            else:
                self.error = f"Session auth failed with HTTP {status_code}"
            return False

        _server_type = int.from_bytes(
            self._cipher.decrypt(b64decode(server_type)), "little"
        )
        try:
            self._server_type = Session.ServerType(_server_type)
        except ValueError:
            _LOGGER.warning("Unknown Server Type: %s", _server_type)

        sock.setblocking(False)
        self._sock = sock
        return True

    def _connect(self) -> bool:
        headers = _get_headers(self.type, self.host, self._regist_key)
        path = RP_INIT_URL.format(self.type.lower())
        try:
            status_code, resp_headers, _ = _http_get_raw(
                self.host, RP_PORT, path, headers, keep_open=False, timeout=3.0
            )
        except OSError as err:
            self.error = f"Init connection failed: {err}"
            return False

        nonce = self._parse_init(status_code, resp_headers)
        if nonce is None:
            return False
        # PS5 rejects ctrl connection if opened immediately after init teardown
        time.sleep(CTRL_CONNECT_DELAY)
        return self._authenticate(nonce)

    def _handle(self, data: bytes) -> None:
        def invalid_session_id(session_id: bytes) -> bytes:
            new_id = [chr(char).encode() for char in bytearray(session_id)]
            return b"".join(new_id)

        self._rx_buf.extend(data)
        while len(self._rx_buf) >= Session.HEADER_LENGTH:
            payload_size, msg_type_num = struct.unpack_from("!IH", self._rx_buf, 0)
            total_len = Session.HEADER_LENGTH + payload_size
            if len(self._rx_buf) < total_len:
                break
            payload = bytes(self._rx_buf[Session.HEADER_LENGTH : total_len])
            del self._rx_buf[:total_len]

            if payload:
                payload = self._cipher.decrypt(payload)
            try:
                msg_type = Session.MessageType(msg_type_num)
            except ValueError:
                continue

            if msg_type == Session.MessageType.HEARTBEAT_REQUEST:
                self._hb_last = time.time()
                self._send_hb_response()
            elif msg_type == Session.MessageType.HEARTBEAT_RESPONSE:
                self._hb_last = time.time()
            elif msg_type == Session.MessageType.KEYBOARD_OPEN:
                self._keyboard_open = True
                self._keyboard_counter = 0
                _LOGGER.debug("PS5 on-screen keyboard opened")
            elif msg_type == Session.MessageType.KEYBOARD_CLOSE_REMOTE:
                self._keyboard_open = False
                self._keyboard_counter = 0
                _LOGGER.debug("PS5 on-screen keyboard closed")
            elif msg_type == Session.MessageType.SESSION_ID:
                if self.session_id:
                    continue
                session_id = payload[2:]
                log_bytes("Session ID", session_id)
                try:
                    session_id.decode()
                except UnicodeDecodeError:
                    session_id = invalid_session_id(session_id)
                finally:
                    self._session_id = session_id
                self._enable_keyboard()
                if self._ready_event is not None:
                    self._ready_event.set()

        if time.time() - self._hb_last > 5:
            self._send_hb_request()

    def _build_msg(self, msg_type: int, payload: bytes = b"") -> bytes:
        payload_size = len(payload)
        enc_payload = self._cipher.encrypt(payload) if payload_size else b""
        buf = bytearray(Session.HEADER_LENGTH + payload_size)
        pack_into(f"!IHxx{payload_size}s", buf, 0, payload_size, msg_type, enc_payload)
        return bytes(buf)

    def _enable_keyboard(self) -> None:
        if self._keyboard_enabled or not self._cipher:
            return
        self._keyboard_enabled = True
        self._send(self._build_msg(Session.MessageType.KEYBOARD_ENABLE, _KEYBOARD_ENABLE_SIGNATURE))
        self._send(self._build_msg(Session.MessageType.KEYBOARD_ENABLE_TOGGLE, b"\x01"))

    def send_text(self, text: str, submit: bool = False) -> None:
        """Set text in the active PS5 on-screen keyboard and optionally accept/submit."""
        if not self.is_ready:
            raise RemotePlayError("Session is not ready")
        if not self._keyboard_enabled:
            self._enable_keyboard()
        text_bytes = text.encode("utf-8")
        self._keyboard_counter += 1
        payload = (
            struct.pack(
                "!II24xI",
                self._keyboard_counter,
                len(text_bytes),
                len(text_bytes),
            )
            + text_bytes
        )
        self._send(self._build_msg(Session.MessageType.KEYBOARD_TEXT_CHANGE_REQ, payload))
        if submit:
            self.close_keyboard(accept=True)

    def close_keyboard(self, accept: bool = True) -> None:
        """Accept or cancel the active PS5 on-screen keyboard."""
        if not self.is_ready:
            raise RemotePlayError("Session is not ready")
        payload = b"\x00\x00\x00\x00" if accept else b"\x00\x00\x00\x01"
        self._send(self._build_msg(Session.MessageType.KEYBOARD_CLOSE_REQ, payload))
        self._keyboard_open = False
        self._keyboard_counter = 0

    def standby(self) -> None:
        """Send Standby (0x50) command over the active control channel."""
        if not self.is_ready:
            raise RemotePlayError("Session is not ready")
        self._send(self._build_msg(Session.MessageType.STANDBY))

    def _send_hb_response(self) -> None:
        self._send(self._build_msg(Session.MessageType.HEARTBEAT_RESPONSE))

    def _send_hb_request(self) -> None:
        self._send(self._build_msg(Session.MessageType.HEARTBEAT_REQUEST))

    def _encrypt(self, data: bytes, counter: int | None = None) -> bytes:
        if not self._cipher:
            raise RemotePlayError("Session cipher not created")
        return self._cipher.encrypt(data, counter=counter)

    def _send(self, data: bytes) -> None:
        if self._protocol and self._protocol.transport:
            self._protocol.transport.write(data)

    def _cb_stop_test(self) -> None:
        if self._stream is None:
            return
        mtu = self._stream.mtu
        rtt = self._stream.rtt
        _LOGGER.debug("Using MTU: %s; RTT: %.2fms", mtu, rtt * 1000)
        self._stream = None
        self._start_stream(test=False, mtu=mtu, rtt=rtt)

    def _start_stream(self, test: bool = True, mtu: int | None = None, rtt: float | None = None) -> None:
        if not self.session_id:
            _LOGGER.error("Session ID not received")
            return
        stop_event = self._stop_event if not test else asyncio.Event()
        cb_stop = self._cb_stop_test if test else None
        self._stream = RPStream(
            self, stop_event, is_test=test, cb_stop=cb_stop, mtu=mtu, rtt=rtt
        )
        if not test and self.receiver:
            self._stream.add_receiver(self.receiver)
        self.loop.create_task(self._stream.async_connect())
        if test:
            self.loop.create_task(self._wait_for_test(stop_event))

    async def _wait_for_test(self, stop_event: asyncio.Event) -> None:
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=3.0)
        except TimeoutError:
            _LOGGER.warning("Network Test timed out. Using Default MTU and RTT")
            if self._stream:
                self._stream.stop()

    def _init_av_handler(self) -> None:
        if self._stream is not None:
            self._tasks.append(self.loop.create_task(self._run_io(self._stream.run_av)))

    def _sync_run_io(self, func, *args, **kwargs) -> None:
        if self._loop and not self.is_stopped:
            asyncio.ensure_future(self._run_io(func, *args, **kwargs))

    async def _run_io(self, func, *args, **kwargs):
        if not self._thread_executor:
            return None
        return await self.loop.run_in_executor(
            self._thread_executor, partial(func, *args, **kwargs)
        )

    async def start(self, autostart: bool = True) -> bool:
        """Connect to the console and optionally start Takion streaming."""
        self._ready_event = asyncio.Event()
        self._stop_event = asyncio.Event()

        if not self._receiver:
            self._set_lowest_stream()

        if self._events:
            self._events.on("av_ready", self._init_av_handler)

        if not self._loop:
            self._loop = asyncio.get_running_loop()

        if not await self._run_io(self._connect):
            if not self.error:
                self.error = "Auth Failed."
            return False

        self._state = Session.State.RUNNING
        _, self._protocol = await self.loop.connect_accepted_socket(
            lambda: Session._Protocol(self), self._sock
        )
        try:
            await asyncio.wait_for(self._ready_event.wait(), timeout=5.0)
        except TimeoutError:
            self.error = "Timed out waiting for session ID"
            self.stop()
            return False

        if autostart:
            self._start_stream()
        return True

    def stop(self) -> None:
        """Stop Session and clean up sockets/executors."""
        if self._state == Session.State.STOP:
            return
        self._state = Session.State.STOP
        if self._stop_event:
            self._stop_event.set()
        if self._stream:
            self._stream.stop()
        for task in self._tasks:
            task.cancel()
        if self._protocol:
            self._protocol.close()
        if self._receiver:
            self._receiver.close()
        if self._thread_executor:
            self._thread_executor.shutdown(wait=False)
        if self._events:
            self._events.emit("stop")
            self._events.remove_all_listeners()

        self._tasks = []
        self._stream = None
        self._thread_executor = None
        self._protocol = None
        self._events = None

    def set_receiver(self, receiver: AVReceiver | None) -> None:
        if receiver is None:
            return
        if not isinstance(receiver, AVReceiver):
            raise ValueError("Receiver must be a subclass of AVReceiver")
        old_receiver = self._receiver
        self._receiver = receiver
        if old_receiver:
            old_receiver.close()

    def _set_ready(self) -> None:
        if self._state != Session.State.STOP:
            self._state = Session.State.READY

    async def async_wait(self, timeout: Union[float, int] = DEFAULT_SESSION_TIMEOUT) -> bool:
        """Wait for session to reach READY state."""
        start = time.time()
        while time.time() - start < timeout and not self.is_ready:
            if self.is_stopped:
                return False
            await asyncio.sleep(0.01)
        return self.is_ready

    @property
    def host(self) -> str:
        return self._host

    @property
    def type(self) -> str:
        return self._type

    @property
    def state(self) -> State:
        if self._stop_event is not None and self._stop_event.is_set():
            return Session.State.STOP
        return self._state

    @property
    def is_ready(self) -> bool:
        return self.state == Session.State.READY

    @property
    def is_running(self) -> bool:
        return self.state in (Session.State.READY, Session.State.RUNNING)

    @property
    def is_stopped(self) -> bool:
        return self.state == Session.State.STOP

    @property
    def session_id(self) -> bytes:
        return self._session_id

    @property
    def stream(self) -> RPStream | None:
        return self._stream

    @property
    def stop_event(self) -> asyncio.Event | None:
        return self._stop_event

    @property
    def resolution(self) -> Resolution:
        if (
            self.server_type == Session.ServerType.PS4
            and self._resolution == Resolution.RESOLUTION_1080P
        ):
            return Resolution.RESOLUTION_720P
        return self._resolution

    @property
    def quality(self) -> Quality:
        return self._quality

    @property
    def fps(self) -> FPS:
        return self._fps

    @property
    def codec(self) -> str:
        return self._codec

    @property
    def hdr(self) -> bool:
        return self.stream_type == StreamType.HEVC_HDR

    @property
    def stream_type(self) -> StreamType:
        if self.type == TYPE_PS4:
            return StreamType.H264
        return self._stream_type

    @property
    def server_type(self) -> ServerType:
        return self._server_type

    @property
    def receiver(self) -> AVReceiver | None:
        return self._receiver

    @property
    def events(self) -> _SimpleEvents | None:
        return self._events

    @property
    def loop(self) -> asyncio.AbstractEventLoop | None:
        return self._loop
