import logging
from datetime import datetime

from ps5_remoteplay import DeviceInfo as PS5Device
from ps5_remoteplay import PS5Error, get_device

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_MACROS,
    DOMAIN,
    SCAN_INTERVAL,
    STATUS_TIMEOUT,
    UNAVAILABLE_AFTER,
    async_resolve_host,
)
from .stream_manager import PS5StreamManager

_LOGGER = logging.getLogger(__name__)

type PS5ConfigEntry = ConfigEntry[PS5Coordinator]


class PS5Coordinator(DataUpdateCoordinator[PS5Device]):
    config_entry: PS5ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: PS5ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
        )
        self._raw_host: str = entry.data[CONF_HOST]
        self.host: str = self._raw_host
        self._last_answer: datetime | None = None
        self.stream_manager = PS5StreamManager(hass, entry)
        self.loaded_macros: dict[str, str] = dict(entry.options.get(CONF_MACROS, {}))

    async def _async_update_data(self) -> PS5Device:
        try:
            self.host = await async_resolve_host(self.hass, self._raw_host)
            device = await get_device(self.host, timeout=STATUS_TIMEOUT)
        except (PS5Error, OSError) as err:
            if (
                self.data is not None
                and self._last_answer is not None
                and dt_util.utcnow() - self._last_answer < UNAVAILABLE_AFTER
            ):
                _LOGGER.debug("PS5 at %s did not answer (%s); keeping last known state", self.host, err)
                return self.data
            await self.stream_manager.async_stop()
            raise UpdateFailed(f"PS5 at {self.host} did not respond: {err}") from err
        self._last_answer = dt_util.utcnow()
        await self.stream_manager.async_handle_console_status(device.status)
        return device

    @property
    def device_info(self) -> DeviceInfo:
        """Return shared DeviceInfo for all entities belonging to this PS5."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.config_entry.unique_id)},
            name=self.data.name,
            manufacturer="Sony Interactive Entertainment",
            model="PlayStation 5",
            sw_version=self.data.system_version,
        )
