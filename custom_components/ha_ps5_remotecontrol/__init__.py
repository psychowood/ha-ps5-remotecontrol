import logging

import ps5_remoteplay

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import CONF_MACROS, DOMAIN
from .coordinator import PS5ConfigEntry, PS5Coordinator
from .lovelace_panel import async_notify_dashboard_updated, async_register_frontend

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = [
    Platform.SWITCH,
    Platform.CAMERA,
    Platform.REMOTE,
    Platform.BUTTON,
    Platform.TEXT,
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the custom Lovelace card and PS5 Remote dashboard."""
    await async_register_frontend(hass)
    return True


async def _async_options_updated(hass: HomeAssistant, entry: PS5ConfigEntry) -> None:
    """Apply updated options: reload entry if saved macros changed, else reset stream."""
    runtime_data = getattr(entry, "runtime_data", None)
    if runtime_data is not None:
        current_macros = dict(entry.options.get(CONF_MACROS, {}))
        if current_macros != runtime_data.loaded_macros:
            await hass.config_entries.async_reload(entry.entry_id)
            return
        await runtime_data.stream_manager.async_stop()


async def async_setup_entry(hass: HomeAssistant, entry: PS5ConfigEntry) -> bool:
    _LOGGER.debug(
        "Using ps5-remoteplay %s from %s",
        getattr(ps5_remoteplay, "__version__", "unknown"),
        ps5_remoteplay.__file__,
    )
    await async_register_frontend(hass)
    coordinator = PS5Coordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    async_notify_dashboard_updated(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: PS5ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    runtime_data = getattr(entry, "runtime_data", None)
    if unload_ok and runtime_data is not None:
        await runtime_data.stream_manager.async_stop()
    if unload_ok:
        async_notify_dashboard_updated(hass)
    return unload_ok
