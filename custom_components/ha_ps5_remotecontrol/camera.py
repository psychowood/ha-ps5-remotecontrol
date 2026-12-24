"""Camera entity streaming the PS5 Remote Play screen on demand."""

from __future__ import annotations

import asyncio
from contextlib import suppress
import logging

from aiohttp import web
from ps5_remoteplay import DeviceStatus

from homeassistant.components.camera import Camera
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import PS5ConfigEntry, PS5Coordinator

_LOGGER = logging.getLogger(__name__)

_BOUNDARY = "frame"
_MJPEG_WAIT_TIMEOUT = 15.0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PS5ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([PS5ScreenCamera(entry.runtime_data)])


class PS5ScreenCamera(CoordinatorEntity[PS5Coordinator], Camera):
    """Low-FPS on-demand camera view of the PS5 screen."""

    _attr_has_entity_name = True
    _attr_translation_key = "screen"
    _attr_icon = "mdi:monitor-screenshot"

    def __init__(self, coordinator: PS5Coordinator) -> None:
        CoordinatorEntity.__init__(self, coordinator)
        Camera.__init__(self)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.unique_id}_screen"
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
        return self.coordinator.data.status == DeviceStatus.AWAKE

    @property
    def is_streaming(self) -> bool:
        return self.coordinator.stream_manager.is_streaming

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        if self.coordinator.data.status != DeviceStatus.AWAKE:
            return None
        try:
            return await self.coordinator.stream_manager.async_get_snapshot()
        except HomeAssistantError as err:
            _LOGGER.debug("Snapshot unavailable: %s", err)
            return None

    async def handle_async_mjpeg_stream(
        self, request: web.Request
    ) -> web.StreamResponse | None:
        if self.coordinator.data.status != DeviceStatus.AWAKE:
            return None

        manager = self.coordinator.stream_manager
        manager.register_consumer()
        try:
            await manager.async_ensure_started()
        except HomeAssistantError as err:
            manager.unregister_consumer()
            _LOGGER.warning("Could not start MJPEG stream: %s", err)
            return None

        response = web.StreamResponse(
            status=200,
            reason="OK",
            headers={
                "Content-Type": f"multipart/x-mixed-replace; boundary={_BOUNDARY}",
                "Cache-Control": "no-cache, private",
                "Pragma": "no-cache",
            },
        )
        await response.prepare(request)

        last_seq = -1
        try:
            while manager.is_streaming:
                seq = manager.frame_seq
                jpeg = manager.latest_jpeg
                if jpeg is not None and seq != last_seq:
                    last_seq = seq
                    header = (
                        f"--{_BOUNDARY}\r\n"
                        "Content-Type: image/jpeg\r\n"
                        f"Content-Length: {len(jpeg)}\r\n\r\n"
                    ).encode("ascii")
                    await response.write(header + jpeg + b"\r\n")

                ev = manager.frame_event
                with suppress(TimeoutError):
                    await asyncio.wait_for(ev.wait(), timeout=_MJPEG_WAIT_TIMEOUT)
        except (asyncio.CancelledError, ConnectionResetError):
            pass
        finally:
            manager.unregister_consumer()

        return response
