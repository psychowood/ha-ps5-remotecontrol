"""Quick joypad and macro button entities for PS5 Remote Play."""

from __future__ import annotations

from ps5_remoteplay import DeviceStatus

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .const import CONF_MACROS, QUICK_BUTTONS
from .coordinator import PS5ConfigEntry, PS5Coordinator
from .stream_manager import script_has_wake


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PS5ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[ButtonEntity] = [
        PS5ControllerButton(coordinator, entity_key, command, label, icon, hold_ms)
        for entity_key, command, label, icon, hold_ms in QUICK_BUTTONS
    ]
    entities.extend(
        [
            PS5RunMacroButton(coordinator),
            PS5SaveMacroButton(coordinator),
        ]
    )

    saved_macros: dict[str, str] = dict(entry.options.get(CONF_MACROS, {}))
    coordinator.loaded_macros = dict(saved_macros)

    macro_prefix = f"{entry.unique_id}_macro_"
    seen_slugs: set[str] = set()
    active_macro_uids: set[str] = set()

    for name, script in saved_macros.items():
        base_slug = slugify(name) or "macro"
        slug = base_slug
        idx = 2
        while slug in seen_slugs:
            slug = f"{base_slug}_{idx}"
            idx += 1
        seen_slugs.add(slug)
        uid = f"{macro_prefix}{slug}"
        active_macro_uids.add(uid)
        entities.append(PS5SavedMacroButton(coordinator, uid, name, str(script)))

    ent_reg = er.async_get(hass)
    for ent_entry in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        if (
            ent_entry.domain == "button"
            and ent_entry.unique_id.startswith(macro_prefix)
            and ent_entry.unique_id not in active_macro_uids
        ):
            ent_reg.async_remove(ent_entry.entity_id)

    async_add_entities(entities)


class PS5ControllerButton(CoordinatorEntity[PS5Coordinator], ButtonEntity):
    """Single press button mapped to a PS5 controller button."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: PS5Coordinator,
        entity_key: str,
        command: str,
        label: str,
        icon: str,
        hold_ms: int,
    ) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._command = command
        self._hold_ms = hold_ms
        self._attr_translation_key = f"btn_{entity_key}"
        self._attr_icon = icon
        self._attr_unique_id = f"{entry.unique_id}_btn_{entity_key}"
        self._attr_device_info = coordinator.device_info

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.status == DeviceStatus.AWAKE

    async def async_press(self) -> None:
        if self.coordinator.data.status != DeviceStatus.AWAKE:
            raise HomeAssistantError("The PS5 must be awake to press controller buttons")
        await self.coordinator.stream_manager.async_send_button(
            self._command, hold_ms=self._hold_ms
        )


class PS5RunMacroButton(CoordinatorEntity[PS5Coordinator], ButtonEntity):
    """Execute the current Macro Script entered or recorded on the device."""

    _attr_has_entity_name = True
    _attr_translation_key = "run_macro"
    _attr_icon = "mdi:play-circle-outline"

    def __init__(self, coordinator: PS5Coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.unique_id}_btn_run_macro"
        self._attr_device_info = coordinator.device_info
        self._unsub_macro = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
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
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return super().available and (
            self.coordinator.stream_manager.macro_has_wake
            or self.coordinator.data.status == DeviceStatus.AWAKE
        )

    async def async_press(self) -> None:
        mgr = self.coordinator.stream_manager
        if not mgr.macro_has_wake and self.coordinator.data.status != DeviceStatus.AWAKE:
            raise HomeAssistantError(
                "The PS5 must be awake to run this macro (or start the script with 'wake')"
            )
        await mgr.async_run_current_macro()


class PS5SaveMacroButton(CoordinatorEntity[PS5Coordinator], ButtonEntity):
    """Save Macro Script under Macro Name as a persistent device button."""

    _attr_has_entity_name = True
    _attr_translation_key = "save_macro"
    _attr_icon = "mdi:content-save-outline"

    def __init__(self, coordinator: PS5Coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.unique_id}_btn_save_macro"
        self._attr_device_info = coordinator.device_info

    @property
    def available(self) -> bool:
        return True

    async def async_press(self) -> None:
        await self.coordinator.stream_manager.async_save_current_macro()


class PS5SavedMacroButton(CoordinatorEntity[PS5Coordinator], ButtonEntity):
    """One-tap button executing a user-saved macro script."""

    _attr_has_entity_name = True
    _attr_translation_key = "saved_macro"
    _attr_icon = "mdi:script-text-play-outline"

    def __init__(
        self,
        coordinator: PS5Coordinator,
        unique_id: str,
        macro_name: str,
        script: str,
    ) -> None:
        super().__init__(coordinator)
        self._script = script
        self._has_wake = script_has_wake(script)
        self._attr_unique_id = unique_id
        self._attr_translation_placeholders = {"name": macro_name}
        self._attr_device_info = coordinator.device_info
        self._attr_extra_state_attributes = {"script": script}

    @property
    def available(self) -> bool:
        return super().available and (
            self._has_wake or self.coordinator.data.status == DeviceStatus.AWAKE
        )

    async def async_press(self) -> None:
        if not self._has_wake and self.coordinator.data.status != DeviceStatus.AWAKE:
            raise HomeAssistantError(
                "The PS5 must be awake to run this macro (or start the script with 'wake')"
            )
        await self.coordinator.stream_manager.async_send_sequence([self._script])
