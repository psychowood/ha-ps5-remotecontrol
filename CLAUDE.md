# ha-ps5-remotecontrol

Home Assistant custom integration (HACS compatible). Domain `ha_ps5_remotecontrol`, GitHub `psychowood/ha-ps5-remotecontrol`, license `AGPL-3.0-only`.
Originally forked from [ha-ps5-remoteplay](https://github.com/iharosi/ha-ps5-remoteplay) (`@iharosi`).

## Architecture & Protocol Split

- **`ps5-remoteplay`** (pinned in `manifest.json` and `requirements-test.txt`): handles device discovery/polling (`get_device`), PSN OAuth + PIN linking, wake-from-rest-mode, and standby.
- **`custom_components/ha_ps5_remotecontrol/stream_client/`**: pure-Python Takion/Remote Play session, encryption, protobuf/packet handling, controller feedback events, OSK text injection, and video decoding (`av` + `pillow`, inspired by `chiaki`/`chiaki-ng`/`playactor`).

## Testing & Validation

```sh
source .venv/bin/activate
pytest -q          # uses pytest-homeassistant-custom-component
node --check custom_components/ha_ps5_remotecontrol/frontend/ps5-remote-card.js
```

- Keep the `ps5-remoteplay` pin in `requirements-test.txt` equal to the one in `manifest.json`.
- GitHub Actions (`.github/workflows/validate.yml`, `permissions: {}`) runs HACS and `hassfest` validation.

## Layout (`custom_components/ha_ps5_remotecontrol/`)

- `__init__.py`: integration setup, platform forwarding (`switch`, `camera`, `remote`, `button`, `text`), and frontend registration.
- `const.py`: domain, config/option keys, button aliases (`BUTTON_ALIASES`), quick button definitions (`QUICK_BUTTONS`), timing constants, and `async_resolve_host` IPv4 resolution.
- `coordinator.py`: `PS5Coordinator` polling status and sharing `DeviceInfo` + `PS5StreamManager` + macro presets.
- `config_flow.py`, `strings.json`, `translations/en.json`, `translations/it.json`: setup flow (PSN OAuth / Offline Account ID / Chiaki key import) and options flow (`passcode`, `stream_resolution`, `stream_fps`, `stream_idle_timeout`, `macros`).
- `stream_manager.py`: manages on-demand Takion streaming lifecycle, JPEG frame rendering, controller button steps, keyboard text, and macro recording/execution.
- `switch.py`: console power switch (`on`/`off`/`unavailable`), `Record Macro`, and `Keyboard Auto-Submit`.
- `camera.py`: on-demand MJPEG/JPEG camera (`PS5ScreenCamera`).
- `remote.py`, `services.yaml`: `remote` entity and services (`send_button`, `send_text`, `send_sequence`, `run_macro`, `start_stream`, `stop_stream`).
- `button.py`, `text.py`: quick controller buttons, macro preset buttons, `Macro Script`, `Macro Name`, and `Keyboard Text` entities.
- `lovelace_panel.py`, `frontend/ps5-remote-card.js`: static JS card (`custom:ps5-remote-card`) and auto-generated `/ps5-remote` Lovelace dashboard.
- `brand/`: outline-controller icons (`icon.png`, `icon@2x.png`, `dark_icon.png`, `dark_icon@2x.png`) carried from upstream.

## Behaviour Constants (`const.py`)

- Status poll every 3 s (`SCAN_INTERVAL`, `STATUS_TIMEOUT = 3.0`).
- Unavailable after 30 s of silence (`UNAVAILABLE_AFTER`).
- Optimistic pending power state up to 60 s (`PENDING_STATE_SECONDS`).
- Default stream settings: `540p`, `3` FPS, `120` s idle timeout (`0` keeps connected).
- Default entity icon: `mdi:sony-playstation`.

## Version Bump Checklist

- Bump `version` in `custom_components/ha_ps5_remotecontrol/manifest.json`.
- When modifying `frontend/ps5-remote-card.js`, also bump `CARD_VERSION` in `custom_components/ha_ps5_remotecontrol/lovelace_panel.py` so Home Assistant busts browser/app JS cache (`?v=...`).
