from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from ps5_remoteplay import DeviceNotFound, DeviceStatus, OAuthError, PS5Error, RemotePlayHttpError

from homeassistant import config_entries
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.ha_ps5_remotecontrol.config_flow import CONF_REGIST_KEY, CONF_RP_KEY
from custom_components.ha_ps5_remotecontrol.const import (
    CONF_ACCOUNT_ID,
    CONF_CREDENTIALS,
    CONF_PASSCODE,
    CONF_STREAM_FPS,
    CONF_STREAM_IDLE_TIMEOUT,
    CONF_STREAM_RESOLUTION,
    DOMAIN,
)

from .conftest import CREDENTIALS, DEVICE_ID, HOST, make_device, make_entry

FLOW = "custom_components.ha_ps5_remotecontrol.config_flow"


@pytest.fixture(autouse=True)
def mock_network_and_setup():
    with (
        patch(f"{FLOW}.async_get_clientsession"),
        patch("custom_components.ha_ps5_remotecontrol.async_setup_entry", AsyncMock(return_value=True)),
    ):
        yield
REDIRECT = "https://remoteplay.dl.playstation.net/remoteplay/redirect?code=abc"


async def _start(hass: HomeAssistant):
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})


async def test_full_flow(hass: HomeAssistant) -> None:
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"

    with (
        patch(f"{FLOW}.get_device", AsyncMock(return_value=make_device())),
        patch(f"{FLOW}.account_id_from_redirect", AsyncMock(return_value="AAAAAAAAAEI=")) as oauth,
        patch(f"{FLOW}.register", AsyncMock(return_value=CREDENTIALS)) as register,
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: f" {HOST} "})
        assert result["step_id"] == "auth"
        assert "oauth/authorize" in result["description_placeholders"]["login_url"]
        assert result["description_placeholders"]["redirect_prefix"] == (
            "https://remoteplay.dl.playstation.net/remoteplay/redirect?code="
        )

        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"redirect_url": REDIRECT})
        assert result["step_id"] == "link"
        assert oauth.await_args.args[0] == REDIRECT

        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"pin": "12345678"})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "PS5-497"
    assert result["result"].unique_id == DEVICE_ID
    assert result["data"] == {CONF_HOST: HOST, CONF_CREDENTIALS: CREDENTIALS.to_dict()}
    register.assert_awaited_once_with(HOST, "AAAAAAAAAEI=", "12345678")


async def test_user_step_errors(hass: HomeAssistant) -> None:
    result = await _start(hass)
    with patch(f"{FLOW}.get_device", AsyncMock(side_effect=DeviceNotFound("nope"))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST})
    assert result["errors"] == {"base": "cannot_connect"}

    with patch(f"{FLOW}.get_device", AsyncMock(return_value=make_device(DeviceStatus.STANDBY))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST})
    assert result["errors"] == {"base": "not_awake"}


async def test_auth_and_link_errors(hass: HomeAssistant) -> None:
    result = await _start(hass)
    with patch(f"{FLOW}.get_device", AsyncMock(return_value=make_device())):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST})

    for error, expected in ((OAuthError("bad"), "invalid_redirect"), (aiohttp.ClientError(), "psn_unreachable")):
        with patch(f"{FLOW}.account_id_from_redirect", AsyncMock(side_effect=error)):
            result = await hass.config_entries.flow.async_configure(result["flow_id"], {"redirect_url": REDIRECT})
        assert result["step_id"] == "auth" and result["errors"] == {"base": expected}

    with patch(f"{FLOW}.account_id_from_redirect", AsyncMock(return_value="AAAAAAAAAEI=")):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"redirect_url": REDIRECT})

    cases = (
        (RemotePlayHttpError(403, "80108B09"), {"pin": "invalid_pin"}),
        (ValueError("PIN must be numeric"), {"pin": "invalid_pin"}),
        (RemotePlayHttpError(403, "80108b10"), {"base": "registration_failed"}),
        (PS5Error("no answer"), {"base": "link_not_open"}),
        (OSError("unreachable"), {"base": "cannot_connect"}),
    )
    for error, expected in cases:
        with patch(f"{FLOW}.register", AsyncMock(side_effect=error)):
            result = await hass.config_entries.flow.async_configure(result["flow_id"], {"pin": "1234"})
        assert result["step_id"] == "link" and result["errors"] == expected

    with patch(f"{FLOW}.register", AsyncMock(return_value=CREDENTIALS)):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"pin": "12345678"})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_already_configured_updates_host(hass: HomeAssistant) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    result = await _start(hass)
    with patch(f"{FLOW}.get_device", AsyncMock(return_value=make_device())):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: "10.12.12.99"})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "10.12.12.99"


async def test_reauth(hass: HomeAssistant) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    new_credentials = CREDENTIALS.to_dict() | {"user-credential": "42"}

    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    with patch(f"{FLOW}.get_device", AsyncMock(return_value=make_device(DeviceStatus.STANDBY))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["errors"] == {"base": "not_awake"}

    with (
        patch(f"{FLOW}.get_device", AsyncMock(return_value=make_device())),
        patch(f"{FLOW}.account_id_from_redirect", AsyncMock(return_value="AAAAAAAAAEI=")),
        patch(f"{FLOW}.register", AsyncMock(return_value=type(CREDENTIALS).from_dict(new_credentials))),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"redirect_url": REDIRECT})
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"pin": "12345678"})

    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    assert entry.data[CONF_CREDENTIALS]["user-credential"] == "42"


async def test_options_passcode(hass: HomeAssistant) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_PASSCODE: "12a4"})
    assert result["errors"] == {CONF_PASSCODE: "invalid_passcode"}

    result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_PASSCODE: "1234"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_PASSCODE: "1234"}


async def test_offline_account_id_hex_and_base64(hass: HomeAssistant) -> None:
    result = await _start(hass)
    with patch(f"{FLOW}.get_device", AsyncMock(return_value=make_device())):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST})

    # Missing both redirect_url and account_id
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "auth" and result["errors"] == {"base": "missing_auth"}

    # Invalid account_id
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ACCOUNT_ID: "not-valid"}
    )
    assert result["step_id"] == "auth" and result["errors"] == {CONF_ACCOUNT_ID: "invalid_account_id"}

    # Valid 16-char Hex (0x0000000000000042 -> little-endian 8 bytes -> "QgAAAAAAAAA=")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ACCOUNT_ID: "0x0000000000000042"}
    )
    assert result["step_id"] == "link"

    with patch(f"{FLOW}.register", AsyncMock(return_value=CREDENTIALS)) as register:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"pin": "12345678"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    register.assert_awaited_once_with(HOST, "QgAAAAAAAAA=", "12345678")


async def test_options_stream_settings(hass: HomeAssistant) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_PASSCODE: "",
            CONF_STREAM_RESOLUTION: "360p",
            CONF_STREAM_FPS: 0.5,
            CONF_STREAM_IDLE_TIMEOUT: 60,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_PASSCODE: "",
        CONF_STREAM_RESOLUTION: "360p",
        CONF_STREAM_FPS: 0.5,
        CONF_STREAM_IDLE_TIMEOUT: 60,
    }


async def test_options_macros_validation_and_save(hass: HomeAssistant) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)

    # Invalid line without '=' fails validation
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_PASSCODE: "", "macros_text": "bad macro line"},
    )
    assert result["errors"] == {"macros_text": "invalid_macros"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_PASSCODE: "",
            "macros_text": "Auto JB = wake, dpad_right*2, cross\nBrowser URL = text:http://ps5.local, submit",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["macros"] == {
        "Auto JB": "wake, dpad_right*2, cross",
        "Browser URL": "text:http://ps5.local, submit",
    }


async def test_import_chiaki_keys_skips_link_step(hass: HomeAssistant) -> None:
    import base64

    result = await _start(hass)
    with patch(f"{FLOW}.get_device", AsyncMock(return_value=make_device())):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST})

    # Missing rp_key shows field error
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_REGIST_KEY: "3132333435363738"}
    )
    assert result["step_id"] == "auth" and result["errors"] == {CONF_RP_KEY: "invalid_rp_key"}

    chiaki_regist_b64 = base64.b64encode(b"12345678" + b"\x00" * 8).decode()
    chiaki_rp_b64 = base64.b64encode(bytes.fromhex("ab" * 16)).decode()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_REGIST_KEY: chiaki_regist_b64, CONF_RP_KEY: chiaki_rp_b64},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "PS5-497"
    creds = result["data"][CONF_CREDENTIALS]
    assert creds["registration"] == {"PS5-RegistKey": "3132333435363738", "RP-Key": "ab" * 16}
    assert creds["user-credential"] == "305419896"


async def test_hostname_resolution_for_user_step(hass: HomeAssistant) -> None:
    result = await _start(hass)
    fake_addrinfo = [(2, 2, 17, "", ("192.0.2.10", 0))]
    with (
        patch.object(hass.loop, "getaddrinfo", AsyncMock(return_value=fake_addrinfo)),
        patch(f"{FLOW}.get_device", AsyncMock(return_value=make_device())) as gd,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "ps5.example.local"}
        )
    gd.assert_awaited_once_with("192.0.2.10")
    assert result["step_id"] == "auth"


def test_translations_complete_and_english_default() -> None:
    import json
    from pathlib import Path

    base = Path("custom_components/ha_ps5_remotecontrol")
    strings = json.loads((base / "strings.json").read_text())
    en = json.loads((base / "translations" / "en.json").read_text())
    it = json.loads((base / "translations" / "it.json").read_text())
    assert en == strings

    def collect_keys(obj: dict, prefix: str = "") -> set[str]:
        keys: set[str] = set()
        for k, v in obj.items():
            full = f"{prefix}.{k}" if prefix else k
            if isinstance(v, dict):
                keys |= collect_keys(v, full)
            else:
                keys.add(full)
        return keys

    assert collect_keys(strings) == collect_keys(it)
