"""Text input entities for PS5 keyboard input and device-level macro editing."""

from __future__ import annotations

from ps5_remoteplay import DeviceStatus

from homeassistant.components.text import TextEntity, TextMode
from homeassistant.const import MAX_LENGTH_STATE_STATE
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import PS5ConfigEntry, PS5Coordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PS5ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        [
            PS5KeyboardText(coordinator),
            PS5MacroScriptText(coordinator),
            PS5MacroNameText(coordinator),
        ]
    )


class PS5KeyboardText(CoordinatorEntity[PS5Coordinator], TextEntity):
    """Send a UTF-8 string straight to the PS5 on-screen keyboard."""

    _attr_has_entity_name = True
    _attr_translation_key = "keyboard_text"
    _attr_icon = "mdi:keyboard-outline"
    _attr_mode = TextMode.TEXT
    _attr_native_min = 0
    _attr_native_max = MAX_LENGTH_STATE_STATE

    def __init__(self, coordinator: PS5Coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.unique_id}_keyboard_text"
        self._attr_device_info = coordinator.device_info
        self._attr_native_value = ""

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.status == DeviceStatus.AWAKE

    async def async_set_value(self, value: str) -> None:
        if self.coordinator.data.status != DeviceStatus.AWAKE:
            raise HomeAssistantError("The PS5 must be awake to send keyboard text")
        if value == "":
            self._attr_native_value = ""
            self.async_write_ha_state()
            return
        mgr = self.coordinator.stream_manager
        await mgr.async_send_text(value, submit=mgr.keyboard_submit)
        # Clear back to empty so subsequent text (or identical strings) can be entered immediately
        self._attr_native_value = ""
        self.async_write_ha_state()


class _PS5MacroTextBase(CoordinatorEntity[PS5Coordinator], TextEntity):
    """Base text entity synced with PS5StreamManager macro state."""

    _attr_has_entity_name = True
    _attr_mode = TextMode.TEXT
    _attr_native_min = 0

    def __init__(self, coordinator: PS5Coordinator) -> None:
        super().__init__(coordinator)
        self._attr_device_info = coordinator.device_info
        self._unsub_macro = None

    @property
    def available(self) -> bool:
        return True

    def _sync_from_manager(self) -> None:
        raise NotImplementedError

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._sync_from_manager()
        self._unsub_macro = self.coordinator.stream_manager.add_macro_listener(
            self._handle_macro_update
        )

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub_macro is not None:
            self._unsub_macro()
            self._unsub_macro = None
        await super().async_will_remove_from_hass()

    @callback
    def _handle_macro_update(self) -> None:
        self._sync_from_manager()
        self.async_write_ha_state()


class PS5MacroScriptText(_PS5MacroTextBase):
    """Displays and allows editing/entering a macro script directly on the device."""

    _attr_translation_key = "macro_script"
    _attr_icon = "mdi:script-text-outline"
    _attr_native_max = MAX_LENGTH_STATE_STATE

    def __init__(self, coordinator: PS5Coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.unique_id}_macro_script"
        self._sync_from_manager()

    def _truncated_display(self, script: str) -> str:
        if len(script) <= MAX_LENGTH_STATE_STATE:
            return script
        return script[: MAX_LENGTH_STATE_STATE - 3] + "..."

    def _sync_from_manager(self) -> None:
        full = self.coordinator.stream_manager.macro_script
        self._attr_native_value = self._truncated_display(full)
        self._attr_extra_state_attributes = {
            "full_script": full,
            "length": len(full),
        }

    async def async_set_value(self, value: str) -> None:
        full = self.coordinator.stream_manager.macro_script
        if len(full) > MAX_LENGTH_STATE_STATE and value == self._truncated_display(full):
            return
        self.coordinator.stream_manager.set_macro_script(value)


class PS5MacroNameText(_PS5MacroTextBase):
    """Name used when pressing Save Macro to create a preset button on the device."""

    _attr_translation_key = "macro_name"
    _attr_icon = "mdi:tag-text-outline"
    _attr_native_max = 64

    def __init__(self, coordinator: PS5Coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.unique_id}_macro_name"
        self._sync_from_manager()

    def _sync_from_manager(self) -> None:
        self._attr_native_value = self.coordinator.stream_manager.macro_name[:64]

    async def async_set_value(self, value: str) -> None:
        self.coordinator.stream_manager.set_macro_name(value)
