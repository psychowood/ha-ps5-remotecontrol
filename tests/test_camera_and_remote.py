from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ps5_remoteplay import DeviceStatus

from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from custom_components.ha_ps5_remotecontrol.const import DOMAIN

from .conftest import HOST, make_device, make_entry

COORDINATOR = "custom_components.ha_ps5_remotecontrol.coordinator.get_device"
SWITCH_ENTITY = "switch.ps5_497"
CAMERA_ENTITY = "camera.ps5_497_screen"
REMOTE_ENTITY = "remote.ps5_497_controller"
CROSS_BUTTON_ENTITY = "button.ps5_497_cross"


class FakeStreamSession:
    instances: list["FakeStreamSession"] = []

    def __init__(self, host, regist_key, rp_key, *, loop=None, receiver=None, **kwargs):
        self.host = host
        self.regist_key = regist_key
        self.rp_key = rp_key
        self.receiver = receiver
        self.kwargs = kwargs
        self.error = ""
        self.reason_code = None
        self.is_ready = False
        self.is_stopped = False
        self.events = MagicMock()
        self.sent_texts: list[tuple[str, bool]] = []
        self.closed_keyboards: list[bool] = []
        self.standby_called = False
        FakeStreamSession.instances.append(self)

    async def start(self, autostart=True) -> bool:
        return True

    async def async_wait(self, timeout=10.0) -> bool:
        self.is_ready = True
        if self.receiver is not None:
            self.receiver._on_jpeg(b"\xff\xd8\xff\xe0FAKEJPEG")
        return True

    def send_text(self, text: str, submit: bool = False) -> None:
        self.sent_texts.append((text, submit))

    def close_keyboard(self, accept: bool = True) -> None:
        self.closed_keyboards.append(accept)

    def standby(self) -> None:
        self.standby_called = True

    def stop(self) -> None:
        self.is_stopped = True
        self.is_ready = False


class FakeController:
    instances: list["FakeController"] = []

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, float]] = []
        self.connected = False
        self.started = False
        FakeController.instances.append(self)

    def connect(self, session) -> None:
        self.connected = True

    def start(self) -> None:
        self.started = True

    def disconnect(self) -> None:
        self.connected = False
        self.started = False

    async def async_button(self, name: str, action: str = "tap", delay: float = 0.1) -> None:
        self.calls.append((name, action, delay))


async def _setup(hass: HomeAssistant, status: DeviceStatus):
    FakeController.instances.clear()
    entry = make_entry()
    entry.add_to_hass(hass)
    get_device = AsyncMock(return_value=make_device(status))
    with (
        patch(COORDINATOR, get_device),
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.Session", FakeStreamSession),
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.Controller", FakeController),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry, get_device


async def test_camera_and_remote_on_demand_when_awake(hass: HomeAssistant) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    get_device = AsyncMock(return_value=make_device(DeviceStatus.AWAKE))

    with (
        patch(COORDINATOR, get_device),
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.Session", FakeStreamSession),
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.Controller", FakeController),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert hass.states.get(REMOTE_ENTITY).state == STATE_OFF
        assert hass.states.get(CROSS_BUTTON_ENTITY).state != STATE_UNAVAILABLE

        # Snapshot triggers on-demand stream start and returns JPEG
        cam = hass.data["entity_components"]["camera"].get_entity(CAMERA_ENTITY)
        img = await cam.async_camera_image()
        assert img == b"\xff\xd8\xff\xe0FAKEJPEG"
        await hass.async_block_till_done()
        assert hass.states.get(REMOTE_ENTITY).state == STATE_ON

        # Remote send_command and service calls reach controller
        await hass.services.async_call(
            "remote",
            "send_command",
            {ATTR_ENTITY_ID: REMOTE_ENTITY, "command": ["dpad_right", "cross"]},
            blocking=True,
        )
        await hass.services.async_call(
            DOMAIN,
            "send_button",
            {ATTR_ENTITY_ID: REMOTE_ENTITY, "button": "ps", "hold_ms": 150},
            blocking=True,
        )
        await hass.services.async_call(
            "button",
            "press",
            {ATTR_ENTITY_ID: CROSS_BUTTON_ENTITY},
            blocking=True,
        )
        await hass.services.async_call(
            "button",
            "press",
            {ATTR_ENTITY_ID: "button.ps5_497_ps_long_press"},
            blocking=True,
        )
        ctrl = FakeController.instances[-1]
        assert [c[0] for c in ctrl.calls] == ["RIGHT", "CROSS", "PS", "CROSS", "PS"]
        assert ctrl.calls[-1][2] == pytest.approx(1.0)

        # Switch turn_off sends STANDBY over active session and closes stream without opening a second session
        sess = FakeStreamSession.instances[-1]
        with patch("custom_components.ha_ps5_remotecontrol.switch.standby", AsyncMock(return_value=True)) as standby:
            await hass.services.async_call(
                "switch", "turn_off", {ATTR_ENTITY_ID: SWITCH_ENTITY}, blocking=True
            )
        assert sess.standby_called is True
        standby.assert_not_awaited()
        assert not entry.runtime_data.stream_manager.is_streaming


async def test_camera_and_remote_reject_when_standby(hass: HomeAssistant) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    get_device = AsyncMock(return_value=make_device(DeviceStatus.STANDBY))

    with (
        patch(COORDINATOR, get_device),
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.Session", FakeStreamSession),
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.Controller", FakeController),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert hass.states.get(CROSS_BUTTON_ENTITY).state == STATE_UNAVAILABLE
        cam = hass.data["entity_components"]["camera"].get_entity(CAMERA_ENTITY)
        assert await cam.async_camera_image() is None

        with pytest.raises(HomeAssistantError, match="awake"):
            await hass.services.async_call(
                "remote",
                "send_command",
                {ATTR_ENTITY_ID: REMOTE_ENTITY, "command": ["cross"]},
                blocking=True,
            )


async def test_send_text_and_run_macro_with_wake(hass: HomeAssistant) -> None:
    FakeStreamSession.instances.clear()
    FakeController.instances.clear()
    entry = make_entry()
    entry.add_to_hass(hass)
    get_device = AsyncMock(return_value=make_device(DeviceStatus.STANDBY))

    with (
        patch(COORDINATOR, get_device),
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.Session", FakeStreamSession),
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.Controller", FakeController),
        patch(
            "custom_components.ha_ps5_remotecontrol.stream_manager.get_device",
            AsyncMock(return_value=make_device(DeviceStatus.STANDBY)),
        ),
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.rp_wake", AsyncMock()) as wake_mock,
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.wait_for_status", AsyncMock()),
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.asyncio.sleep", AsyncMock()),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        await hass.services.async_call(
            DOMAIN,
            "run_macro",
            {
                ATTR_ENTITY_ID: REMOTE_ENTITY,
                "wake": True,
                "delay_ms": 0,
                "script": "dpad_right*2, cross, wait:10, text:http://ps5.local, submit",
            },
            blocking=True,
        )
        wake_mock.assert_awaited_once()
        ctrl = FakeController.instances[-1]
        assert [c[0] for c in ctrl.calls] == ["RIGHT", "RIGHT", "CROSS"]
        sess = FakeStreamSession.instances[-1]
        assert sess.sent_texts == [("http://ps5.local", False)]
        assert sess.closed_keyboards == [True]

        get_device.return_value = make_device(DeviceStatus.AWAKE)
        await entry.runtime_data.async_refresh()

        await hass.services.async_call(
            DOMAIN,
            "send_text",
            {ATTR_ENTITY_ID: REMOTE_ENTITY, "text": "direct", "submit": True},
            blocking=True,
        )
        assert sess.sent_texts[-1] == ("direct", True)


async def test_record_macro_mix_buttons_keyboard_save_and_run(hass: HomeAssistant) -> None:
    FakeStreamSession.instances.clear()
    FakeController.instances.clear()
    entry = make_entry()
    entry.add_to_hass(hass)
    get_device = AsyncMock(return_value=make_device(DeviceStatus.AWAKE))

    with (
        patch(COORDINATOR, get_device),
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.Session", FakeStreamSession),
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.Controller", FakeController),
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.asyncio.sleep", AsyncMock()) as sleep_mock,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        # Enable Record Macro switch
        await hass.services.async_call(
            "switch",
            "turn_on",
            {ATTR_ENTITY_ID: "switch.ps5_497_record_macro"},
            blocking=True,
        )
        assert hass.states.get("switch.ps5_497_record_macro").state == STATE_ON

        # Press buttons including PS (Long Press) and Keyboard Text
        await hass.services.async_call(
            "button",
            "press",
            {ATTR_ENTITY_ID: "button.ps5_497_d_pad_right"},
            blocking=True,
        )
        await hass.services.async_call(
            "button",
            "press",
            {ATTR_ENTITY_ID: "button.ps5_497_d_pad_right"},
            blocking=True,
        )
        await hass.services.async_call(
            "button",
            "press",
            {ATTR_ENTITY_ID: "button.ps5_497_ps_long_press"},
            blocking=True,
        )
        await hass.services.async_call(
            "text",
            "set_value",
            {ATTR_ENTITY_ID: "text.ps5_497_keyboard_text", "value": "http://ps5.local"},
            blocking=True,
        )
        await hass.async_block_till_done()

        # Keyboard text clears itself back to empty after sending
        assert hass.states.get("text.ps5_497_keyboard_text").state == ""
        sess = FakeStreamSession.instances[-1]
        assert sess.sent_texts[-1] == ("http://ps5.local", True)

        # Recorded script blends repeated buttons, hold_ms, and keyboard text+submit (no wait steps)
        recorded = hass.states.get("text.ps5_497_macro_script").state
        assert recorded == "dpad_right*2, ps:1000, text:http://ps5.local, submit"

        # Turn off Record Macro; script remains intact
        await hass.services.async_call(
            "switch",
            "turn_off",
            {ATTR_ENTITY_ID: "switch.ps5_497_record_macro"},
            blocking=True,
        )
        assert hass.states.get("text.ps5_497_macro_script").state == recorded

        # Name and Save Macro -> reloads entry and creates button.ps5_497_macro_auto_jb
        await hass.services.async_call(
            "text",
            "set_value",
            {ATTR_ENTITY_ID: "text.ps5_497_macro_name", "value": "Auto JB"},
            blocking=True,
        )
        await hass.services.async_call(
            "button",
            "press",
            {ATTR_ENTITY_ID: "button.ps5_497_save_macro"},
            blocking=True,
        )
        await hass.async_block_till_done()

        saved_btn = hass.states.get("button.ps5_497_macro_auto_jb")
        assert saved_btn is not None
        assert saved_btn.attributes["script"] == recorded

        # Replay saved macro button (reload stopped old session; press creates a fresh one)
        await hass.services.async_call(
            "button",
            "press",
            {ATTR_ENTITY_ID: "button.ps5_497_macro_auto_jb"},
            blocking=True,
        )
        ctrl = FakeController.instances[-1]
        sess = FakeStreamSession.instances[-1]
        assert [c[0] for c in ctrl.calls] == ["RIGHT", "RIGHT", "PS"]
        assert ctrl.calls[2][2] == pytest.approx(1.0)
        assert sess.sent_texts == [("http://ps5.local", False)]
        assert sess.closed_keyboards == [True]
        assert any(call.args == (0.25,) for call in sleep_mock.await_args_list)

        # Deleting the macro from options removes the button cleanly on reload
        hass.config_entries.async_update_entry(entry, options={"macros": {}})
        await hass.async_block_till_done()
        assert hass.states.get("button.ps5_497_macro_auto_jb") is None


async def test_l1_to_r3_buttons_and_lovelace_dashboard_config(hass: HomeAssistant) -> None:
    from custom_components.ha_ps5_remotecontrol.lovelace_panel import PS5LovelaceConfig

    FakeStreamSession.instances.clear()
    FakeController.instances.clear()
    entry = make_entry()
    entry.add_to_hass(hass)
    get_device = AsyncMock(return_value=make_device(DeviceStatus.AWAKE))

    with (
        patch(COORDINATOR, get_device),
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.Session", FakeStreamSession),
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.Controller", FakeController),
        patch("custom_components.ha_ps5_remotecontrol.stream_manager.asyncio.sleep", AsyncMock()),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        for suffix, expected in (
            ("l1", "L1"),
            ("l2", "L2"),
            ("l3", "L3"),
            ("r1", "R1"),
            ("r2", "R2"),
            ("r3", "R3"),
            ("share", "SHARE"),
            ("touchpad", "TOUCHPAD"),
        ):
            eid = f"button.ps5_497_{suffix}"
            assert hass.states.get(eid) is not None
            await hass.services.async_call(
                "button", "press", {ATTR_ENTITY_ID: eid}, blocking=True
            )
            assert FakeController.instances[-1].calls[-1][0] == expected

        cfg = PS5LovelaceConfig(hass, "ps5-remote", {"title": "PS5 Remote"})
        loaded = await cfg.async_load(False)
        assert loaded["title"] == "PS5 Remote"
        assert len(loaded["views"]) == 1
        view = loaded["views"][0]
        assert view["type"] == "panel"
        card = view["cards"][0]
        assert card["type"] == "custom:ps5-remote-card"
        assert card["remote_entity"] == REMOTE_ENTITY
        assert card["camera_entity"] == CAMERA_ENTITY
        assert card["switch_entity"] == SWITCH_ENTITY
