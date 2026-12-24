"""On-demand Remote Play stream and controller manager for a PS5 entry."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
import logging
import time
from typing import Any

from ps5_remoteplay import (
    Credentials,
    DeviceStatus,
    PS5Error,
    get_device,
    wait_for_status,
    wake as rp_wake,
)

from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval
from datetime import timedelta

from .const import (
    BUTTON_ALIASES,
    CONF_CREDENTIALS,
    CONF_MACROS,
    CONF_STREAM_FPS,
    CONF_STREAM_IDLE_TIMEOUT,
    CONF_STREAM_RESOLUTION,
    DEFAULT_STREAM_FPS,
    DEFAULT_STREAM_IDLE_TIMEOUT,
    DEFAULT_STREAM_RESOLUTION,
    async_resolve_host,
)
from .stream_client import Controller, Session, ThrottledJpegReceiver

_LOGGER = logging.getLogger(__name__)

_IDLE_CHECK_INTERVAL = timedelta(seconds=10)
_FRAME_WAIT_TIMEOUT = 10.0
_COLD_START_SETTLE_SECONDS = 0.8

_CANONICAL_BUTTON_NAMES: dict[str, str] = {
    "UP": "dpad_up",
    "DOWN": "dpad_down",
    "LEFT": "dpad_left",
    "RIGHT": "dpad_right",
    "CROSS": "cross",
    "CIRCLE": "circle",
    "SQUARE": "square",
    "TRIANGLE": "triangle",
    "L1": "l1",
    "R1": "r1",
    "L2": "l2",
    "R2": "r2",
    "L3": "l3",
    "R3": "r3",
    "OPTIONS": "options",
    "SHARE": "share",
    "TOUCHPAD": "touchpad",
    "PS": "ps",
}


def normalize_button(name: str) -> str:
    """Resolve friendly button aliases to stream_client button names."""
    key = name.strip().lower()
    if key in BUTTON_ALIASES:
        return BUTTON_ALIASES[key]
    upper = name.strip().upper()
    if upper in Controller.buttons():
        return upper
    raise HomeAssistantError(f"Unknown PS5 controller button: {name}")


def canonical_button_name(name: str) -> str:
    """Return canonical lowercase button token for macro recording."""
    mapped = normalize_button(name)
    return _CANONICAL_BUTTON_NAMES.get(mapped, mapped.lower())


def _format_macro_tokens(tokens: list[str]) -> str:
    """Serialize recorded macro tokens into a parse_macro_script-compatible string."""
    parts: list[str] = []
    for tok in tokens:
        if tok.lower().startswith("text:") and "," in tok:
            if parts and not parts[-1].endswith("\n"):
                parts.append("\n")
            parts.append(tok + "\n")
        else:
            if parts and not parts[-1].endswith("\n"):
                parts.append(", ")
            parts.append(tok)
    return "".join(parts).strip()


def script_has_wake(script: str) -> bool:
    """Return True when the macro script contains a wake directive."""
    if not script.strip():
        return False
    try:
        return any(step.get("wake") is True for step in parse_macro_script(script))
    except HomeAssistantError:
        return False


def _looks_like_macro_token(token: str) -> bool:
    low = token.strip().lower()
    if not low:
        return False
    if low in ("submit", "enter", "wake") or low.startswith(("wait:", "text:")):
        return True
    btn = low.split("*", 1)[0].split(":", 1)[0].strip()
    return btn in BUTTON_ALIASES or btn.upper() in Controller.buttons()


def parse_macro_script(script: str) -> list[dict[str, Any]]:
    """Parse a human-readable macro script (newline or comma separated) into step dicts."""
    steps: list[dict[str, Any]] = []
    for raw_line in script.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("text:"):
            parts = line.split(",")
            split_idx = next(
                (i for i in range(1, len(parts)) if _looks_like_macro_token(parts[i])),
                None,
            )
            if split_idx is None:
                steps.append({"text": line[5:].lstrip()})
                continue
            steps.append({"text": ",".join(parts[:split_idx])[5:].lstrip()})
            line = ",".join(parts[split_idx:])
        for raw_token in line.split(","):
            token = raw_token.strip()
            if not token:
                continue
            low = token.lower()
            if low.startswith("text:"):
                steps.append({"text": token[5:].lstrip()})
                continue
            if low in ("submit", "enter"):
                steps.append({"submit": True})
                continue
            if low == "wake":
                steps.append({"wake": True})
                continue
            if low.startswith("wait:"):
                try:
                    ms = int(token.split(":", 1)[1].strip())
                except ValueError as err:
                    raise HomeAssistantError(f"Invalid wait step: {token}") from err
                steps.append({"wait_ms": max(0, ms)})
                continue

            repeat = 1
            hold_ms: int | None = None
            btn_part = token
            if "*" in btn_part:
                btn_part, rep_str = btn_part.rsplit("*", 1)
                try:
                    repeat = max(1, int(rep_str.strip()))
                except ValueError as err:
                    raise HomeAssistantError(f"Invalid repeat count in step: {token}") from err
            if ":" in btn_part:
                btn_part, hold_str = btn_part.rsplit(":", 1)
                try:
                    hold_ms = max(20, int(hold_str.strip()))
                except ValueError as err:
                    raise HomeAssistantError(f"Invalid hold duration in step: {token}") from err

            step: dict[str, Any] = {"button": btn_part.strip(), "repeat": repeat}
            if hold_ms is not None:
                step["hold_ms"] = hold_ms
            steps.append(step)
    return steps


class PS5StreamManager:
    """Manages an on-demand Takion Remote Play session for video and controller input."""

    def __init__(self, hass: HomeAssistant, entry: Any) -> None:
        self._hass = hass
        self._entry = entry
        self._lock = asyncio.Lock()
        self._session: Session | None = None
        self._controller: Controller | None = None
        self._receiver: ThrottledJpegReceiver | None = None

        self._latest_jpeg: bytes | None = None
        self._frame_seq = 0
        self._frame_event = asyncio.Event()
        self._last_activity = 0.0
        self._last_stopped_at = 0.0
        self._active_consumers = 0
        self._idle_unsub: Callable[[], None] | None = None
        self._state_listeners: list[Callable[[], None]] = []

        self._recording = False
        self._recorded_tokens: list[str] = []
        self._macro_script = ""
        self._macro_name = ""
        self._keyboard_submit = True
        self._macro_listeners: list[Callable[[], None]] = []

    @property
    def is_streaming(self) -> bool:
        """Return True while the Takion session is running or ready."""
        return self._session is not None and not self._session.is_stopped

    @property
    def seconds_since_stop(self) -> float | None:
        """Return seconds elapsed since last session stop, or None if never stopped."""
        if self._last_stopped_at <= 0.0:
            return None
        return max(0.0, time.monotonic() - self._last_stopped_at)

    @property
    def latest_jpeg(self) -> bytes | None:
        """Return the most recently decoded JPEG frame."""
        return self._latest_jpeg

    @property
    def frame_seq(self) -> int:
        """Return monotonic frame sequence number."""
        return self._frame_seq

    @property
    def frame_event(self) -> asyncio.Event:
        """Return event set on next frame arrival."""
        return self._frame_event

    @property
    def resolution(self) -> str:
        return self._entry.options.get(CONF_STREAM_RESOLUTION, DEFAULT_STREAM_RESOLUTION)

    @property
    def target_fps(self) -> float:
        return float(self._entry.options.get(CONF_STREAM_FPS, DEFAULT_STREAM_FPS))

    @property
    def idle_timeout(self) -> int:
        return int(self._entry.options.get(CONF_STREAM_IDLE_TIMEOUT, DEFAULT_STREAM_IDLE_TIMEOUT))

    def add_state_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Register callback notified when stream starts or stops."""
        self._state_listeners.append(listener)

        def _remove() -> None:
            with suppress(ValueError):
                self._state_listeners.remove(listener)

        return _remove

    def _notify_state_listeners(self) -> None:
        for listener in list(self._state_listeners):
            listener()

    def _touch(self) -> None:
        self._last_activity = time.monotonic()

    @callback
    def _on_jpeg_loop(self, jpeg_bytes: bytes) -> None:
        self._latest_jpeg = jpeg_bytes
        self._frame_seq += 1
        prev = self._frame_event
        self._frame_event = asyncio.Event()
        prev.set()

    def _on_jpeg_thread(self, jpeg_bytes: bytes) -> None:
        self._hass.loop.call_soon_threadsafe(self._on_jpeg_loop, jpeg_bytes)

    def _on_session_stop_thread(self) -> None:
        self._hass.loop.call_soon_threadsafe(self._handle_unexpected_stop)

    @callback
    def _handle_unexpected_stop(self) -> None:
        if self._session is None:
            return
        _LOGGER.debug("Remote Play stream stopped (error=%r)", self._session.error)
        if self._controller:
            self._controller.disconnect()
            self._controller = None
        self._session = None
        self._receiver = None
        self._last_stopped_at = time.monotonic()
        self._cancel_idle_watchdog()
        self._notify_state_listeners()

    def _ensure_idle_watchdog(self) -> None:
        if self._idle_unsub is None and self.idle_timeout > 0:
            self._idle_unsub = async_track_time_interval(
                self._hass, self._async_check_idle, _IDLE_CHECK_INTERVAL
            )

    def _cancel_idle_watchdog(self) -> None:
        if self._idle_unsub is not None:
            self._idle_unsub()
            self._idle_unsub = None

    async def _async_check_idle(self, _now: Any) -> None:
        if not self.is_streaming:
            self._cancel_idle_watchdog()
            return
        timeout = self.idle_timeout
        if timeout > 0 and self._active_consumers == 0:
            if time.monotonic() - self._last_activity >= timeout:
                _LOGGER.debug("Closing idle PS5 stream after %ss", timeout)
                await self.async_stop()

    async def async_handle_console_status(self, status: DeviceStatus) -> None:
        """Stop an active stream if the console is no longer awake."""
        if status != DeviceStatus.AWAKE and self.is_streaming:
            _LOGGER.debug("Console status is %s; stopping active stream", status)
            await self.async_stop()

    async def async_ensure_started(self) -> bool:
        """Start the Takion stream if not already active. Returns True if ready."""
        self._touch()
        async with self._lock:
            if self._session is not None and self._session.is_ready:
                return True
            if self._session is not None and not self._session.is_stopped:
                return await self._session.async_wait(timeout=8.0)

            creds = Credentials.from_dict(self._entry.data[CONF_CREDENTIALS])
            try:
                host = await async_resolve_host(self._hass, self._entry.data[CONF_HOST])
            except OSError as err:
                raise HomeAssistantError(f"Could not resolve PS5 host: {err}") from err
            receiver = ThrottledJpegReceiver(
                self._on_jpeg_thread, target_fps=self.target_fps
            )
            quality = "very_low" if self.resolution == "360p" else "low"

            for attempt in range(2):
                controller = Controller()
                session = Session(
                    host,
                    creds.regist_key,
                    creds.rp_key,
                    loop=self._hass.loop,
                    receiver=receiver,
                    resolution=self.resolution,
                    fps="low",
                    quality=quality,
                    codec="h264",
                )
                controller.connect(session)
                if session.events:
                    session.events.on("stop", self._on_session_stop_thread)

                started = await session.start(autostart=True)
                if started:
                    break

                err = session.error or "Failed to start Remote Play session"
                reason = (session.reason_code or "").lower()
                controller.disconnect()
                session.stop()
                if (
                    attempt == 0
                    and reason == "80108b10"
                    and self.seconds_since_stop is not None
                    and self.seconds_since_stop < 5.0
                ):
                    _LOGGER.debug("PS5 slot busy right after stop; retrying stream start in 2s")
                    await asyncio.sleep(2.0)
                    continue
                if reason == "80108b02":
                    self._entry.async_start_reauth(self._hass)
                raise HomeAssistantError(f"Could not start PS5 stream: {err}")

            ready = await session.async_wait(timeout=10.0)
            if not ready:
                err = session.error or "Timed out waiting for PS5 stream"
                controller.disconnect()
                session.stop()
                raise HomeAssistantError(f"PS5 stream did not become ready: {err}")

            controller.start()
            self._session = session
            self._controller = controller
            self._receiver = receiver
            self._touch()
            self._ensure_idle_watchdog()
            self._notify_state_listeners()
            await asyncio.sleep(_COLD_START_SETTLE_SECONDS)
            return True

    async def async_stop(self) -> bool:
        """Stop the active Takion stream if running. Returns True if a session was closed."""
        async with self._lock:
            self._cancel_idle_watchdog()
            if self._session is None:
                return False
            session = self._session
            controller = self._controller
            self._session = None
            self._controller = None
            self._receiver = None
            self._last_stopped_at = time.monotonic()
            if controller:
                controller.disconnect()
            session.stop()
            self._notify_state_listeners()
            return True

    async def async_standby(self) -> bool:
        """Put console in standby over the active ready session if one is open."""
        if self._session is not None and self._session.is_ready:
            self._session.standby()
            await asyncio.sleep(0.5)
            await self.async_stop()
            return True
        return False

    async def async_get_snapshot(self, timeout: float = _FRAME_WAIT_TIMEOUT) -> bytes | None:
        """Return a JPEG frame, starting the session on-demand if needed."""
        self._touch()
        await self.async_ensure_started()
        if self._latest_jpeg is not None:
            return self._latest_jpeg
        ev = self._frame_event
        with suppress(TimeoutError):
            await asyncio.wait_for(ev.wait(), timeout=timeout)
        return self._latest_jpeg

    def register_consumer(self) -> None:
        self._active_consumers += 1
        self._touch()

    def unregister_consumer(self) -> None:
        self._active_consumers = max(0, self._active_consumers - 1)
        self._touch()

    async def async_send_button(
        self,
        button: str,
        *,
        action: str = "tap",
        hold_ms: int = 100,
    ) -> None:
        """Send a single controller button action."""
        mapped = normalize_button(button)
        self._touch()
        await self.async_ensure_started()
        if self._controller is None:
            raise HomeAssistantError("PS5 controller is not connected")
        await self._controller.async_button(
            mapped, action=action, delay=max(0.02, hold_ms / 1000.0)
        )
        if self._recording and action == "tap":
            canon = canonical_button_name(button)
            token = f"{canon}:{hold_ms}" if hold_ms != 100 else canon
            self._record_token(token, merge_repeat=True)

    async def async_wake_if_needed(self, timeout: float = 30.0) -> None:
        """Wake the console from Rest Mode if not already awake."""
        creds = Credentials.from_dict(self._entry.data[CONF_CREDENTIALS])
        try:
            host = await async_resolve_host(self._hass, self._entry.data[CONF_HOST])
            device = await get_device(host, timeout=3.0)
            if device.status == DeviceStatus.AWAKE:
                return
            await rp_wake(host, creds)
            await wait_for_status(host, DeviceStatus.AWAKE, timeout=timeout)
        except (PS5Error, OSError, TimeoutError) as err:
            raise HomeAssistantError(f"Could not wake PS5 for macro: {err}") from err
        await asyncio.sleep(2.5)

    async def async_send_text(self, text: str, *, submit: bool = False) -> None:
        """Inject text into the active PS5 on-screen keyboard."""
        self._touch()
        await self.async_ensure_started()
        if self._session is None or not self._session.is_ready:
            raise HomeAssistantError("PS5 Remote Play session is not ready")
        self._session.send_text(text, submit=submit)
        if self._recording:
            self._record_token(f"text:{text}", merge_repeat=False)
            if submit:
                self._record_token("submit", merge_repeat=False)

    @property
    def is_recording(self) -> bool:
        """Return True while macro recording is active."""
        return self._recording

    @property
    def macro_script(self) -> str:
        """Return the current macro script text."""
        return self._macro_script

    @property
    def macro_name(self) -> str:
        """Return the pending name for saving the current macro."""
        return self._macro_name

    @property
    def keyboard_submit(self) -> bool:
        """Return whether device keyboard input automatically submits."""
        return self._keyboard_submit

    @property
    def macro_has_wake(self) -> bool:
        """Return True if the current macro script starts/contains wake."""
        return script_has_wake(self._macro_script)

    def add_macro_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Register callback notified when macro recording/script state changes."""
        self._macro_listeners.append(listener)

        def _remove() -> None:
            with suppress(ValueError):
                self._macro_listeners.remove(listener)

        return _remove

    def _notify_macro_listeners(self) -> None:
        for listener in list(self._macro_listeners):
            listener()

    def start_recording(self) -> None:
        """Start recording controller and keyboard actions into macro_script."""
        self._recording = True
        self._recorded_tokens = []
        self._macro_script = ""
        self._notify_macro_listeners()

    def stop_recording(self) -> None:
        """Stop recording while keeping the captured macro_script."""
        self._recording = False
        self._notify_macro_listeners()

    def set_macro_script(self, script: str) -> None:
        """Set and validate the current macro script from the device text entity."""
        cleaned = script.strip()
        if cleaned:
            parse_macro_script(cleaned)
        self._macro_script = cleaned
        self._recorded_tokens = []
        self._notify_macro_listeners()

    def set_macro_name(self, name: str) -> None:
        """Set the macro name used when pressing Save Macro."""
        self._macro_name = name.strip()
        self._notify_macro_listeners()

    def set_keyboard_submit(self, submit: bool) -> None:
        """Configure whether device Keyboard Text auto-submits."""
        self._keyboard_submit = bool(submit)
        self._notify_macro_listeners()

    def _record_token(
        self,
        token: str,
        *,
        merge_repeat: bool = False,
    ) -> None:
        if merge_repeat and self._recorded_tokens:
            last = self._recorded_tokens[-1]
            if last == token:
                self._recorded_tokens[-1] = f"{token}*2"
                self._macro_script = _format_macro_tokens(self._recorded_tokens)
                self._notify_macro_listeners()
                return
            if last.startswith(f"{token}*"):
                try:
                    count = int(last.rsplit("*", 1)[1])
                except ValueError:
                    count = 0
                if count > 0:
                    self._recorded_tokens[-1] = f"{token}*{count + 1}"
                    self._macro_script = _format_macro_tokens(self._recorded_tokens)
                    self._notify_macro_listeners()
                    return

        self._recorded_tokens.append(token)
        self._macro_script = _format_macro_tokens(self._recorded_tokens)
        self._notify_macro_listeners()

    async def async_run_current_macro(self) -> None:
        """Execute the current macro_script on the console."""
        script = self._macro_script.strip()
        if not script:
            raise HomeAssistantError("Macro script is empty; record or enter a script first")
        await self.async_send_sequence([script])

    async def async_save_current_macro(self) -> str:
        """Validate and save macro_script under macro_name into entry options."""
        name = self._macro_name.strip()
        script = self._macro_script.strip()
        if not name:
            raise HomeAssistantError("Enter a macro name before saving")
        if "=" in name:
            raise HomeAssistantError("Macro name cannot contain '='")
        if not script:
            raise HomeAssistantError("Macro script is empty; record or enter a script first")
        parse_macro_script(script)

        macros = dict(self._entry.options.get(CONF_MACROS, {}))
        macros[name] = script
        new_options = {**self._entry.options, CONF_MACROS: macros}
        self._hass.config_entries.async_update_entry(self._entry, options=new_options)
        return name

    async def async_send_sequence(
        self,
        steps: list[str | dict[str, Any]],
        *,
        default_hold_ms: int = 100,
        default_delay_ms: int = 250,
        wake: bool = False,
    ) -> None:
        """Execute a sequence/macro of button presses, waits, and text inputs."""
        expanded: list[dict[str, Any]] = []
        for step in steps:
            if isinstance(step, str):
                expanded.extend(parse_macro_script(step))
            else:
                expanded.append(step)

        should_wake = wake or any(step.get("wake") is True for step in expanded)
        sequence_steps = [
            step for step in expanded if not (len(step) == 1 and step.get("wake") is True)
        ]

        self._touch()
        if should_wake:
            await self.async_wake_if_needed()
        await self.async_ensure_started()
        if self._controller is None or self._session is None:
            raise HomeAssistantError("PS5 controller is not connected")

        for idx, step in enumerate(sequence_steps):
            delay_ms = int(step.get("delay_ms", default_delay_ms))

            if "wait_ms" in step:
                wait_ms = max(0, int(step["wait_ms"]))
                if wait_ms > 0:
                    await asyncio.sleep(wait_ms / 1000.0)
                continue

            if "text" in step:
                submit = bool(step.get("submit", False))
                self._session.send_text(str(step["text"]), submit=submit)
            elif step.get("submit") is True:
                self._session.close_keyboard(accept=True)
            else:
                btn = step["button"]
                action = step.get("action", "tap")
                hold_ms = int(step.get("hold_ms", default_hold_ms))
                repeat = max(1, int(step.get("repeat", 1)))
                mapped = normalize_button(btn)
                for rep in range(repeat):
                    await self._controller.async_button(
                        mapped, action=action, delay=max(0.02, hold_ms / 1000.0)
                    )
                    if rep < repeat - 1 and delay_ms > 0:
                        await asyncio.sleep(delay_ms / 1000.0)

            if idx < len(sequence_steps) - 1 and delay_ms > 0:
                await asyncio.sleep(delay_ms / 1000.0)
