"""Frontend static card and dedicated Lovelace dashboard registration."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from homeassistant.components import frontend
from homeassistant.components.http import StaticPathConfig
from homeassistant.components.lovelace import LOVELACE_DATA, MODE_YAML
from homeassistant.components.lovelace.dashboard import LovelaceConfig
from homeassistant.const import EVENT_COMPONENT_LOADED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.json import json_bytes, json_fragment
from homeassistant.util import slugify

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

_FRONTEND_DIR = Path(__file__).parent / "frontend"
STATIC_URL_BASE = "/ha_ps5_remotecontrol_static"
CARD_URL_BASE = f"{STATIC_URL_BASE}/ps5-remote-card.js"
CARD_VERSION = "0.1.16"
DASHBOARD_URL_PATH = "ps5-remote"
DASHBOARD_TITLE = "PS5 Remote"
DASHBOARD_ICON = "mdi:sony-playstation"


class PS5LovelaceConfig(LovelaceConfig):
    """Dynamic read-only Lovelace dashboard config for configured PS5 consoles."""

    @property
    def mode(self) -> str:
        """Return Lovelace dashboard mode."""
        return MODE_YAML

    async def async_get_info(self) -> dict[str, Any]:
        """Return summary metadata for this dashboard."""
        config = await self.async_load(False)
        return {
            "mode": self.mode,
            "views": len(config.get("views", [])),
        }

    async def async_load(self, force: bool) -> dict[str, Any]:
        """Build views dynamically from active PS5 config entries."""
        ent_reg = er.async_get(self.hass)
        views: list[dict[str, Any]] = []
        used_paths: set[str] = set()

        for entry in self.hass.config_entries.async_entries(DOMAIN):
            entries_for_cfg = er.async_entries_for_config_entry(ent_reg, entry.entry_id)
            device_id: str | None = None
            remote_entity: str | None = None
            camera_entity: str | None = None
            switch_entity: str | None = None

            for ent in entries_for_cfg:
                if device_id is None and ent.device_id:
                    device_id = ent.device_id
                if ent.domain == "remote" and ent.unique_id == f"{entry.unique_id}_remote":
                    remote_entity = ent.entity_id
                elif ent.domain == "camera" and ent.unique_id == f"{entry.unique_id}_screen":
                    camera_entity = ent.entity_id
                elif ent.domain == "switch" and ent.unique_id == entry.unique_id:
                    switch_entity = ent.entity_id

            card_cfg: dict[str, Any] = {
                "type": "custom:ps5-remote-card",
                "title": entry.title,
            }
            if device_id:
                card_cfg["device_id"] = device_id
            if remote_entity:
                card_cfg["remote_entity"] = remote_entity
            if camera_entity:
                card_cfg["camera_entity"] = camera_entity
            if switch_entity:
                card_cfg["switch_entity"] = switch_entity

            base_path = slugify(entry.title) or "ps5"
            view_path = base_path
            idx = 2
            while view_path in used_paths:
                view_path = f"{base_path}_{idx}"
                idx += 1
            used_paths.add(view_path)

            views.append(
                {
                    "title": entry.title,
                    "path": view_path,
                    "icon": DASHBOARD_ICON,
                    "type": "panel",
                    "cards": [card_cfg],
                }
            )

        if not views:
            views.append(
                {
                    "title": DASHBOARD_TITLE,
                    "path": "ps5",
                    "icon": DASHBOARD_ICON,
                    "cards": [
                        {
                            "type": "markdown",
                            "title": DASHBOARD_TITLE,
                            "content": "No PS5 console configured.",
                        }
                    ],
                }
            )

        return {
            "title": DASHBOARD_TITLE,
            "views": views,
        }

    async def async_json(self, force: bool) -> json_fragment:
        """Return serialized Lovelace JSON config."""
        config = await self.async_load(force)
        return json_fragment(json_bytes(config))

    def notify_updated(self) -> None:
        """Notify connected frontends that the dashboard config changed."""
        self._config_updated()


async def async_register_frontend(hass: HomeAssistant) -> None:
    """Register the static JS card and dedicated PS5 Remote Lovelace dashboard."""
    domain_data = hass.data.setdefault(DOMAIN, {})

    if not domain_data.get("frontend_registered"):
        http_comp = getattr(hass, "http", None)
        if http_comp is not None and _FRONTEND_DIR.is_dir():
            await http_comp.async_register_static_paths(
                [
                    StaticPathConfig(
                        STATIC_URL_BASE,
                        str(_FRONTEND_DIR),
                        cache_headers=False,
                    )
                ]
            )
            if "frontend" in hass.config.components:
                frontend.add_extra_js_url(hass, f"{CARD_URL_BASE}?v={CARD_VERSION}")
            domain_data["frontend_registered"] = True

    _ensure_dashboard_registered(hass)

    if not domain_data.get("lovelace_listener_registered") and LOVELACE_DATA not in hass.data:
        @callback
        def _on_component_loaded(event: Event) -> None:
            if event.data.get("component") == "lovelace":
                _ensure_dashboard_registered(hass)

        hass.bus.async_listen(EVENT_COMPONENT_LOADED, _on_component_loaded)
        domain_data["lovelace_listener_registered"] = True


@callback
def _ensure_dashboard_registered(hass: HomeAssistant) -> None:
    """Register the additional Lovelace dashboard & sidebar panel if Lovelace is loaded."""
    lovelace_data = hass.data.get(LOVELACE_DATA)
    if lovelace_data is None or "frontend" not in hass.config.components:
        return

    if DASHBOARD_URL_PATH in lovelace_data.dashboards:
        return

    dashboard_cfg = PS5LovelaceConfig(
        hass,
        DASHBOARD_URL_PATH,
        {
            "title": DASHBOARD_TITLE,
            "icon": DASHBOARD_ICON,
            "show_in_sidebar": True,
            "require_admin": False,
            "mode": MODE_YAML,
        },
    )
    lovelace_data.dashboards[DASHBOARD_URL_PATH] = dashboard_cfg

    try:
        frontend.async_register_built_in_panel(
            hass,
            "lovelace",
            sidebar_title=DASHBOARD_TITLE,
            sidebar_icon=DASHBOARD_ICON,
            frontend_url_path=DASHBOARD_URL_PATH,
            config={"mode": MODE_YAML},
            require_admin=False,
            update=False,
        )
    except ValueError:
        _LOGGER.debug("Sidebar panel %s already registered", DASHBOARD_URL_PATH)


@callback
def async_notify_dashboard_updated(hass: HomeAssistant) -> None:
    """Trigger a live refresh of the PS5 Remote dashboard when entries change."""
    _ensure_dashboard_registered(hass)
    lovelace_data = hass.data.get(LOVELACE_DATA)
    if lovelace_data is None:
        return
    cfg = lovelace_data.dashboards.get(DASHBOARD_URL_PATH)
    if isinstance(cfg, PS5LovelaceConfig):
        cfg.notify_updated()
