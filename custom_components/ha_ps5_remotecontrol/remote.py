"""Remote entity and controller services for PS5 Remote Play."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any

import voluptuous as vol
from ps5_remoteplay import DeviceStatus

from homeassistant.components.remote import (
    ATTR_DELAY_SECS,
    ATTR_HOLD_SECS,
    ATTR_NUM_REPEATS,
    RemoteEntity,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, entity_platform
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import PS5ConfigEntry, PS5Coordinator
from .stream_manager import parse_macro_script

SERVICE_SEND_BUTTON = "send_button"
SERVICE_SEND_SEQUENCE = "send_sequence"
SERVICE_SEND_TEXT = "send_text"
SERVICE_RUN_MACRO = "run_macro"
SERVICE_START_STREAM = "start_stream"
SERVICE_STOP_STREAM = "stop_stream"

_STEP_SCHEMA = vol.Any(
    cv.string,
    vol.Schema(
        {
            vol.Required("button"): cv.string,
            vol.Optional("action", default="tap"): vol.In(["tap", "press", "release"]),
            vol.Optional("hold_ms", default=100): vol.All(vol.Coerce(int), vol.Range(min=20, max=5000)),
            vol.Optional("delay_ms", default=250): vol.All(vol.Coerce(int), vol.Range(min=0, max=30000)),
            vol.Optional("repeat", default=1): vol.All(vol.Coerce(int), vol.Range(min=1, max=50)),
        }
    ),
    vol.Schema(
        {
            vol.Required("wait_ms"): vol.All(vol.Coerce(int), vol.Range(min=0, max=60000)),
        }
    ),
    vol.Schema(
        {
            vol.Required("text"): cv.string,
            vol.Optional("submit", default=False): cv.boolean,
            vol.Optional("delay_ms", default=250): vol.All(vol.Coerce(int), vol.Range(min=0, max=30000)),
        }
    ),
    vol.Schema(
        {
            vol.Required("submit"): cv.boolean,
            vol.Optional("delay_ms", default=250): vol.All(vol.Coerce(int), vol.Range(min=0, max=30000)),
        }
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PS5ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([PS5Remote(entry.runtime_data)])

    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_SEND_BUTTON,
        {
            vol.Required("button"): cv.string,
            vol.Optional("action", default="tap"): vol.In(["tap", "press", "release"]),
            vol.Optional("hold_ms", default=100): vol.All(vol.Coerce(int), vol.Range(min=20, max=5000)),
        },
        "async_service_send_button",
    )
    platform.async_register_entity_service(
        SERVICE_SEND_SEQUENCE,
        {
            vol.Required("steps"): vol.All(cv.ensure_list, [_STEP_SCHEMA]),
            vol.Optional("hold_ms", default=100): vol.All(vol.Coerce(int), vol.Range(min=20, max=5000)),
            vol.Optional("delay_ms", default=250): vol.All(vol.Coerce(int), vol.Range(min=0, max=30000)),
            vol.Optional("wake", default=False): cv.boolean,
        },
        "async_service_send_sequence",
    )
    platform.async_register_entity_service(
        SERVICE_SEND_TEXT,
        {
            vol.Required("text"): cv.string,
            vol.Optional("submit", default=False): cv.boolean,
        },
        "async_service_send_text",
    )
    platform.async_register_entity_service(
        SERVICE_RUN_MACRO,
        {
            vol.Optional("script"): cv.string,
            vol.Optional("steps"): vol.All(cv.ensure_list, [_STEP_SCHEMA]),
            vol.Optional("hold_ms", default=100): vol.All(vol.Coerce(int), vol.Range(min=20, max=5000)),
            vol.Optional("delay_ms", default=250): vol.All(vol.Coerce(int), vol.Range(min=0, max=30000)),
            vol.Optional("wake", default=False): cv.boolean,
        },
        "async_service_run_macro",
    )
    platform.async_register_entity_service(SERVICE_START_STREAM, {}, "async_turn_on")
    platform.async_register_entity_service(SERVICE_STOP_STREAM, {}, "async_turn_off")


class PS5Remote(CoordinatorEntity[PS5Coordinator], RemoteEntity):
    """Remote Play controller entity (on = active streaming/input session)."""

    _attr_has_entity_name = True
    _attr_translation_key = "controller"
    _attr_icon = "mdi:sony-playstation"

    def __init__(self, coordinator: PS5Coordinator) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.unique_id}_remote"
        self._attr_device_info = coordinator.device_info
        self._unsub_stream = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._unsub_stream = self.coordinator.stream_manager.add_state_listener(
            self._handle_stream_state_change
        )

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub_stream is not None:
            self._unsub_stream()
            self._unsub_stream = None
        await super().async_will_remove_from_hass()

    @callback
    def _handle_stream_state_change(self) -> None:
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        return self.coordinator.stream_manager.is_streaming

    def _require_awake(self) -> None:
        if self.coordinator.data.status != DeviceStatus.AWAKE:
            raise HomeAssistantError("The PS5 must be awake to control it via Remote Play")

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._require_awake()
        await self.coordinator.stream_manager.async_ensure_started()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.stream_manager.async_stop()

    async def async_send_command(self, command: Iterable[str], **kwargs: Any) -> None:
        self._require_awake()
        repeats = max(1, int(kwargs.get(ATTR_NUM_REPEATS, 1)))
        delay_ms = max(0, int(float(kwargs.get(ATTR_DELAY_SECS, 0.25)) * 1000))
        hold_ms = max(20, int(float(kwargs.get(ATTR_HOLD_SECS, 0.1)) * 1000))
        commands = list(command)
        if not commands:
            return
        for rep in range(repeats):
            await self.coordinator.stream_manager.async_send_sequence(
                commands, default_hold_ms=hold_ms, default_delay_ms=delay_ms
            )
            if rep < repeats - 1 and delay_ms > 0:
                await asyncio.sleep(delay_ms / 1000.0)

    async def async_service_send_button(
        self, button: str, action: str = "tap", hold_ms: int = 100
    ) -> None:
        self._require_awake()
        await self.coordinator.stream_manager.async_send_button(
            button, action=action, hold_ms=hold_ms
        )

    async def async_service_send_text(
        self, text: str, submit: bool = False
    ) -> None:
        self._require_awake()
        await self.coordinator.stream_manager.async_send_text(text, submit=submit)

    async def async_service_send_sequence(
        self,
        steps: list[str | dict[str, Any]],
        hold_ms: int = 100,
        delay_ms: int = 250,
        wake: bool = False,
    ) -> None:
        has_wake = wake or any(
            isinstance(s, str) and any(p.get("wake") is True for p in parse_macro_script(s))
            for s in steps
        )
        if not has_wake:
            self._require_awake()
        await self.coordinator.stream_manager.async_send_sequence(
            steps, default_hold_ms=hold_ms, default_delay_ms=delay_ms, wake=wake
        )

    async def async_service_run_macro(
        self,
        script: str | None = None,
        steps: list[str | dict[str, Any]] | None = None,
        hold_ms: int = 100,
        delay_ms: int = 250,
        wake: bool = False,
    ) -> None:
        parsed: list[str | dict[str, Any]] = []
        if script:
            parsed.extend(parse_macro_script(script))
        if steps:
            parsed.extend(steps)
        if not parsed:
            raise HomeAssistantError("Provide either 'script' or 'steps' for run_macro")
        has_wake = wake or any(
            isinstance(s, dict) and s.get("wake") is True
            for s in parsed
        )
        if not has_wake:
            self._require_awake()
        await self.coordinator.stream_manager.async_send_sequence(
            parsed, default_hold_ms=hold_ms, default_delay_ms=delay_ms, wake=wake
        )
