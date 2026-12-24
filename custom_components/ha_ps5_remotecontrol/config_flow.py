import base64
import binascii
import logging
from typing import Any

import aiohttp
import voluptuous as vol
from ps5_remoteplay import (
    Credentials,
    DeviceStatus,
    OAuthError,
    PS5Error,
    RemotePlayHttpError,
    account_id_from_redirect,
    get_device,
    login_url,
    register,
)
from ps5_remoteplay.const import OAUTH_REDIRECT_URI
from ps5_remoteplay.wake import user_credential_from_regist_key

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_ACCOUNT_ID,
    CONF_CREDENTIALS,
    CONF_MACROS,
    CONF_PASSCODE,
    CONF_STREAM_FPS,
    CONF_STREAM_IDLE_TIMEOUT,
    CONF_STREAM_RESOLUTION,
    DEFAULT_STREAM_FPS,
    DEFAULT_STREAM_IDLE_TIMEOUT,
    DEFAULT_STREAM_RESOLUTION,
    DOMAIN,
    STREAM_RESOLUTIONS,
    async_resolve_host,
)
from .stream_manager import parse_macro_script

_LOGGER = logging.getLogger(__name__)

CONF_REDIRECT_URL = "redirect_url"
CONF_PIN = "pin"
CONF_REGIST_KEY = "regist_key"
CONF_RP_KEY = "rp_key"

# RP-Application-Reason the console sends for a wrong Link Device PIN
_INVALID_PIN_REASON = "80108b09"


def _is_hex(value: str) -> bool:
    return all(c in "0123456789abcdefABCDEF" for c in value)


def parse_regist_key(raw: str) -> str:
    """Parse a Chiaki Base64 or Hex PS5-RegistKey into 16-char Hex (8 bytes)."""
    value = raw.strip()
    if len(value) in (16, 32) and _is_hex(value):
        return bytes.fromhex(value)[:8].hex()
    try:
        decoded = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as err:
        raise ValueError("Invalid regist_key") from err
    if len(decoded) not in (8, 16):
        raise ValueError("Decoded regist_key must be 8 or 16 bytes")
    return decoded[:8].hex()


def parse_rp_key(raw: str) -> str:
    """Parse a Chiaki Base64 or 32-char Hex RP-Key into 32-char Hex (16 bytes)."""
    value = raw.strip()
    if len(value) == 32 and _is_hex(value):
        return value.lower()
    try:
        decoded = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as err:
        raise ValueError("Invalid rp_key") from err
    if len(decoded) != 16:
        raise ValueError("Decoded rp_key must be 16 bytes")
    return decoded.hex()


def parse_account_id(raw: str) -> str:
    """Parse a Base64 or 16-char Hex (OffAct) PSN Account ID into Base64."""
    value = raw.strip()
    hex_candidate = value[2:] if value.lower().startswith("0x") else value
    if len(hex_candidate) == 16 and all(c in "0123456789abcdefABCDEF" for c in hex_candidate):
        little_endian = bytes.fromhex(hex_candidate)[::-1]
        return base64.b64encode(little_endian).decode("ascii")
    try:
        decoded = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as err:
        raise ValueError("Invalid Base64 or Hex Account ID") from err
    if len(decoded) != 8:
        raise ValueError("Decoded Account ID must be 8 bytes")
    return value


class PS5ConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._host: str | None = None
        self._name: str | None = None
        self._account_id: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> "PS5OptionsFlow":
        return PS5OptionsFlow()

    async def _awake_device(self, host: str, errors: dict[str, str]):
        try:
            resolved_host = await async_resolve_host(self.hass, host)
            device = await get_device(resolved_host)
        except (PS5Error, OSError):
            errors["base"] = "cannot_connect"
            return None
        if device.status != DeviceStatus.AWAKE:
            errors["base"] = "not_awake"
            return None
        return device

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            if device := await self._awake_device(host, errors):
                await self.async_set_unique_id(device.id)
                self._abort_if_unique_id_configured(updates={CONF_HOST: host})
                self._host, self._name = host, device.name
                return await self.async_step_auth()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_HOST): str}),
            errors=errors,
        )

    def _finish_with_credentials(self, credentials: Credentials) -> ConfigFlowResult:
        data = {CONF_HOST: self._host, CONF_CREDENTIALS: credentials.to_dict()}
        if self.source == SOURCE_REAUTH:
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data_updates=data
            )
        return self.async_create_entry(title=self._name, data=data)

    async def async_step_auth(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            manual_id = (user_input.get(CONF_ACCOUNT_ID) or "").strip()
            redirect_url = (user_input.get(CONF_REDIRECT_URL) or "").strip()
            raw_regist_key = (user_input.get(CONF_REGIST_KEY) or "").strip()
            raw_rp_key = (user_input.get(CONF_RP_KEY) or "").strip()

            if raw_regist_key or raw_rp_key:
                regist_hex: str | None = None
                rp_key_hex: str | None = None
                if not raw_regist_key:
                    errors[CONF_REGIST_KEY] = "invalid_regist_key"
                else:
                    try:
                        regist_hex = parse_regist_key(raw_regist_key)
                    except ValueError:
                        errors[CONF_REGIST_KEY] = "invalid_regist_key"

                if not raw_rp_key:
                    errors[CONF_RP_KEY] = "invalid_rp_key"
                else:
                    try:
                        rp_key_hex = parse_rp_key(raw_rp_key)
                    except ValueError:
                        errors[CONF_RP_KEY] = "invalid_rp_key"

                parsed_account_id = ""
                if manual_id:
                    try:
                        parsed_account_id = parse_account_id(manual_id)
                    except ValueError:
                        errors[CONF_ACCOUNT_ID] = "invalid_account_id"

                if not errors and regist_hex and rp_key_hex:
                    credentials = Credentials(
                        account_id=parsed_account_id,
                        user_credential=user_credential_from_regist_key(regist_hex),
                        registration={
                            "PS5-RegistKey": regist_hex,
                            "RP-Key": rp_key_hex,
                        },
                    )
                    return self._finish_with_credentials(credentials)
            elif manual_id:
                try:
                    self._account_id = parse_account_id(manual_id)
                except ValueError:
                    errors[CONF_ACCOUNT_ID] = "invalid_account_id"
                else:
                    return await self.async_step_link()
            elif redirect_url:
                try:
                    self._account_id = await account_id_from_redirect(
                        redirect_url, async_get_clientsession(self.hass)
                    )
                except OAuthError as err:
                    _LOGGER.debug("PSN sign-in failed: %s", err)
                    errors["base"] = "invalid_redirect"
                except aiohttp.ClientError:
                    errors["base"] = "psn_unreachable"
                else:
                    return await self.async_step_link()
            else:
                errors["base"] = "missing_auth"

        return self.async_show_form(
            step_id="auth",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_REDIRECT_URL): str,
                    vol.Optional(CONF_ACCOUNT_ID): str,
                    vol.Optional(CONF_REGIST_KEY): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                    vol.Optional(CONF_RP_KEY): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                }
            ),
            description_placeholders={
                "login_url": login_url(),
                "redirect_prefix": f"{OAUTH_REDIRECT_URI}?code=",
            },
            errors=errors,
        )

    async def async_step_link(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                resolved_host = await async_resolve_host(self.hass, self._host)
                credentials = await register(resolved_host, self._account_id, user_input[CONF_PIN])
            except ValueError:
                errors[CONF_PIN] = "invalid_pin"
            except RemotePlayHttpError as err:
                _LOGGER.debug("Registration rejected: %s", err)
                if (err.reason_code or "").lower() == _INVALID_PIN_REASON:
                    errors[CONF_PIN] = "invalid_pin"
                else:
                    errors["base"] = "registration_failed"
            except PS5Error as err:
                _LOGGER.debug("Registration failed: %s", err)
                errors["base"] = "link_not_open"
            except OSError:
                errors["base"] = "cannot_connect"
            else:
                return self._finish_with_credentials(credentials)

        return self.async_show_form(
            step_id="link",
            data_schema=vol.Schema({vol.Required(CONF_PIN): str}),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        self._host, self._name = entry.data[CONF_HOST], entry.title
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None and await self._awake_device(self._host, errors):
            return await self.async_step_auth()

        return self.async_show_form(
            step_id="reauth_confirm",
            description_placeholders={"name": self._name},
            errors=errors,
        )


def _format_macros_text(macros: dict[str, str]) -> str:
    return "\n".join(
        f"{name} = {str(script).replace(chr(10), ', ')}" for name, script in macros.items()
    )


def _parse_macros_text(raw: str) -> dict[str, str]:
    macros: dict[str, str] = {}
    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError("Missing '='")
        name, script = line.split("=", 1)
        name = name.strip()
        script = script.strip()
        if not name or not script:
            raise ValueError("Empty macro name or script")
        parse_macro_script(script)
        macros[name] = script
    return macros


class PS5OptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        existing_macros: dict[str, str] = dict(self.config_entry.options.get(CONF_MACROS, {}))
        initial_macros_text = _format_macros_text(existing_macros)

        if user_input is not None:
            passcode = user_input.get(CONF_PASSCODE, "").strip()
            if passcode and not (len(passcode) == 4 and passcode.isdigit()):
                errors[CONF_PASSCODE] = "invalid_passcode"

            parsed_macros = existing_macros
            if "macros_text" in user_input:
                raw_macros_text = user_input["macros_text"]
                if raw_macros_text.strip() != initial_macros_text.strip():
                    try:
                        parsed_macros = _parse_macros_text(raw_macros_text)
                    except (ValueError, HomeAssistantError):
                        errors["macros_text"] = "invalid_macros"

            if not errors:
                options: dict[str, Any] = {
                    CONF_PASSCODE: passcode,
                }
                if parsed_macros or CONF_MACROS in self.config_entry.options:
                    options[CONF_MACROS] = parsed_macros
                if CONF_STREAM_RESOLUTION in user_input:
                    options[CONF_STREAM_RESOLUTION] = user_input[CONF_STREAM_RESOLUTION]
                if CONF_STREAM_FPS in user_input:
                    fps_val = float(user_input[CONF_STREAM_FPS])
                    options[CONF_STREAM_FPS] = int(fps_val) if fps_val.is_integer() else fps_val
                if CONF_STREAM_IDLE_TIMEOUT in user_input:
                    options[CONF_STREAM_IDLE_TIMEOUT] = int(user_input[CONF_STREAM_IDLE_TIMEOUT])
                return self.async_create_entry(data=options)

        schema = vol.Schema(
            {
                vol.Optional(CONF_PASSCODE): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Optional(CONF_STREAM_RESOLUTION): SelectSelector(
                    SelectSelectorConfig(
                        options=list(STREAM_RESOLUTIONS),
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(CONF_STREAM_FPS): NumberSelector(
                    NumberSelectorConfig(min=0.5, max=10, step=0.5, mode=NumberSelectorMode.BOX)
                ),
                vol.Optional(CONF_STREAM_IDLE_TIMEOUT): NumberSelector(
                    NumberSelectorConfig(min=0, max=3600, step=10, mode=NumberSelectorMode.BOX)
                ),
                vol.Optional("macros_text"): TextSelector(
                    TextSelectorConfig(multiline=True)
                ),
            }
        )
        suggested = {
            CONF_STREAM_RESOLUTION: DEFAULT_STREAM_RESOLUTION,
            CONF_STREAM_FPS: DEFAULT_STREAM_FPS,
            CONF_STREAM_IDLE_TIMEOUT: DEFAULT_STREAM_IDLE_TIMEOUT,
            "macros_text": initial_macros_text,
            **self.config_entry.options,
        }
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )
