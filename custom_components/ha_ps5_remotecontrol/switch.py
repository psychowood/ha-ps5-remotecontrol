import asyncio
from datetime import datetime, timedelta
from typing import Any

from ps5_remoteplay import (
    Credentials,
    DeviceStatus,
    PasscodeMismatch,
    PasscodeRequired,
    PS5Error,
    RemotePlayHttpError,
    standby,
    wake,
)

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import CONF_CREDENTIALS, CONF_PASSCODE, DOMAIN, PENDING_STATE_SECONDS
from .coordinator import PS5ConfigEntry, PS5Coordinator

PARALLEL_UPDATES = 1

# Other refusals, like 80108b10 (already in use), don't mean the pairing is invalid
_REASON_INVALID_ACCOUNT = "80108b02"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PS5ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        [
            PS5PowerSwitch(coordinator),
            PS5RecordMacroSwitch(coordinator),
            PS5KeyboardSubmitSwitch(coordinator),
        ]
    )


class PS5PowerSwitch(CoordinatorEntity[PS5Coordinator], SwitchEntity):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_device_class = SwitchDeviceClass.SWITCH
    _attr_icon = "mdi:sony-playstation"

    def __init__(self, coordinator: PS5Coordinator) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = entry.unique_id
        self._attr_device_info = coordinator.device_info
        self._pending_state: bool | None = None
        self._pending_until: datetime | None = None

    @property
    def _console_on(self) -> bool:
        return self.coordinator.data.status == DeviceStatus.AWAKE

    @property
    def is_on(self) -> bool:
        if self._pending_state is not None:
            return self._pending_state
        return self._console_on

    @callback
    def _handle_coordinator_update(self) -> None:
        if self._pending_state is not None and (
            self._pending_state == self._console_on or dt_util.utcnow() > self._pending_until
        ):
            self._pending_state = None
        super()._handle_coordinator_update()

    def _set_pending(self, state: bool) -> None:
        # The console needs 10-30s to report a new status; don't flip the switch back meanwhile.
        self._pending_state = state
        self._pending_until = dt_util.utcnow() + timedelta(seconds=PENDING_STATE_SECONDS)
        self.async_write_ha_state()

    @property
    def _credentials(self) -> Credentials:
        return Credentials.from_dict(self.coordinator.config_entry.data[CONF_CREDENTIALS])

    async def async_turn_on(self, **kwargs: Any) -> None:
        try:
            await wake(self.coordinator.host, self._credentials)
        except (PS5Error, OSError) as err:
            raise HomeAssistantError(f"Could not wake the PS5: {err}") from err
        self._set_pending(True)
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        entry = self.coordinator.config_entry
        mgr = self.coordinator.stream_manager
        if await mgr.async_standby():
            self._set_pending(False)
            await self.coordinator.async_request_refresh()
            return

        if await mgr.async_stop():
            await asyncio.sleep(1.5)

        for attempt in range(6):
            try:
                await standby(
                    self.coordinator.host,
                    self._credentials,
                    passcode=entry.options.get(CONF_PASSCODE) or None,
                )
                break
            except PasscodeRequired as err:
                raise HomeAssistantError(
                    "The PS5 asked for a passcode; set it in the integration's options"
                ) from err
            except PasscodeMismatch as err:
                raise HomeAssistantError(
                    "The PS5 rejected the passcode set in the integration's options"
                ) from err
            except RemotePlayHttpError as err:
                reason = (err.reason_code or "").lower()
                recent_stop = (
                    mgr.seconds_since_stop is not None and mgr.seconds_since_stop < 8.0
                )
                if reason == "80108b10" and recent_stop and attempt < 5:
                    await asyncio.sleep(1.0)
                    continue
                if reason == _REASON_INVALID_ACCOUNT:
                    entry.async_start_reauth(self.hass)
                raise HomeAssistantError(f"Could not put the PS5 into standby: {err}") from err
            except (PS5Error, OSError) as err:
                raise HomeAssistantError(f"Could not put the PS5 into standby: {err}") from err
        self._set_pending(False)
        await self.coordinator.async_request_refresh()


class _PS5MacroSwitchBase(CoordinatorEntity[PS5Coordinator], SwitchEntity):
    """Base switch bound to stream_manager macro state."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: PS5Coordinator) -> None:
        super().__init__(coordinator)
        self._attr_device_info = coordinator.device_info
        self._unsub_macro = None

    @property
    def available(self) -> bool:
        return True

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


class PS5RecordMacroSwitch(_PS5MacroSwitchBase):
    """Toggle macro recording for controller buttons and device keyboard inputs."""

    _attr_translation_key = "record_macro"

    def __init__(self, coordinator: PS5Coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.unique_id}_record_macro"

    @property
    def is_on(self) -> bool:
        return self.coordinator.stream_manager.is_recording

    @property
    def icon(self) -> str:
        return "mdi:record-rec" if self.is_on else "mdi:record-circle-outline"

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.coordinator.stream_manager.start_recording()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.coordinator.stream_manager.stop_recording()


class PS5KeyboardSubmitSwitch(_PS5MacroSwitchBase):
    """Toggle whether Keyboard Text auto-submits the PS5 on-screen keyboard."""

    _attr_translation_key = "keyboard_auto_submit"
    _attr_icon = "mdi:keyboard-return"

    def __init__(self, coordinator: PS5Coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.unique_id}_keyboard_submit"

    @property
    def is_on(self) -> bool:
        return self.coordinator.stream_manager.keyboard_submit

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.coordinator.stream_manager.set_keyboard_submit(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.coordinator.stream_manager.set_keyboard_submit(False)
