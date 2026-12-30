# PS5 Remote Control for Home Assistant

Control and automate a PlayStation 5 on your local network from Home Assistant: power state, on-demand low-FPS screen streaming, DualSense/controller inputs, on-screen keyboard text injection, macro recording/presets, and a dedicated responsive Lovelace dashboard.

This repository builds on [ha-ps5-remoteplay](https://github.com/iharosi/ha-ps5-remoteplay) with pure-Python Takion streaming, remote controller & keyboard input, macro automation, and a built-in Lovelace card.

## Features

- **Power Switch (`switch`)**:
  - `on`: Awake
  - `off`: Rest mode (standby)
  - `unavailable`: Unplugged or unreachable on the network
  - Turns on the console from rest mode and puts it cleanly into standby (including while a Remote Play stream is active).
- **On-Demand Screen Camera (`camera`)**:
  - Low-FPS (`0.5–10` FPS) JPEG/MJPEG stream at configurable resolution (`360p`, `540p`, `720p`) and idle timeout (`0` = keep connected).
  - Pure Python (`av` + `pillow`), starts only on demand.
- **Remote & Quick Controller Buttons (`remote` & `button`)**:
  - Exposes quick button entities for `PS`, `PS (Long Press)`, `Cross`, `Circle`, `Square`, `Triangle`, `D-Pad`, `Options`, `Share`, `Touchpad`, `L1`, `R1`, `L2`, `R2`, `L3`, and `R3`.
  - Services on `remote`: `send_button`, `send_text`, `send_sequence`, `run_macro`, `start_stream`, and `stop_stream`.
- **Direct On-Screen Keyboard Input (`text` & `switch`)**:
  - Inject UTF-8 strings directly when a PS5 keyboard/input field is open (`Keyboard Text`, `Keyboard Auto-Submit`, and `ha_ps5_remotecontrol.send_text`).
- **Macro Recorder & Saved Presets**:
  - Toggle `Record Macro` to capture controller presses (merging consecutive repeats like `dpad_right*2` and preserving long holds like `ps:1000`) mixed with `Keyboard Text` inputs using a standard `250 ms` step delay.
  - Edit or type sequences in `Macro Script` (supporting `wait:<ms>`, `wake`, `text:...`, `submit`), test with `Run Macro`, and save with `Macro Name` + `Save Macro` to generate persistent `button.<console>_macro_<name>` preset buttons (also editable in **Configure** options).
- **Built-in Lovelace Card & Sidebar Dashboard**:
  - Automatically registers `custom:ps5-remote-card` and adds a **PS5 Remote** (`/ps5-remote`) dashboard in the sidebar (you can also add `type: custom:ps5-remote-card` with `entity: remote.<console>_controller` to any dashboard).
  - Responsive layout: screen on the left and DualSense controller buttons (`PS`, `PS 1s`, `Share`, `Touchpad`, `Options`, `L1`–`R3`, D-Pad, face buttons), keyboard, and macros on the right on desktop; stacked vertically on mobile screens.
  - Includes an explicit **Stream** toggle so video streaming never starts automatically when opening the view.
- **Multilingual**: English default with full Italian (`it`) translation for entities, config/options flow, services, and the Lovelace card.

## Demo

- [Watch Macro Execution Demo (MP4)](assets/macro_execution_demo.mp4) — mobile Lovelace card view waking the PS5 from Rest Mode, starting the on-demand stream, and running a saved macro preset.

## Requirements

- Home Assistant 2026.7 or newer, on the same network (subnet) as the PS5
- On the PS5: **Settings > System > Remote Play > Enable Remote Play** turned on
- For waking from rest mode: **Settings > System > Power Saving > Features Available in Rest Mode > Stay Connected to the Internet** and **Enable Turning On PS5 from Network** turned on
- A fixed IP address or resolvable local hostname for the PS5
- If running Home Assistant in Docker, the container needs `network_mode: host`

## Installation (HACS)

1. In HACS, open the **⋮** menu > **Custom repositories**
2. Add `https://github.com/psychowood/ha-ps5-remotecontrol` with type **Integration**
3. Search for **ha-ps5-remotecontrol** in HACS, download it, and restart Home Assistant

## Setup & Options

Turn the PS5 on fully (not rest mode), then in Home Assistant go to **Settings > Devices & services > Add integration > PS5 Remote Control**:

1. Enter the PS5 IP address (or hostname).
2. Choose an authentication method:
   - **New pairing**: sign in to PlayStation Network via the provided link and paste the redirect URL (or provide an Offline Account ID in Base64 / 16-char Hex), then enter the 8-digit PIN from **Settings > System > Remote Play > Link Device**.
   - **Import existing keys**: paste `rp_regist_key` and `rp_key` (from `chiaki-settings.json` in Base64 or Hex) to skip PSN sign-in and PIN linking.

Under **Configure** (Options), you can set:
- Optional 4-digit console passcode (if required for standby)
- Stream resolution (`360p` / `540p` / `720p`), camera FPS (`0.5`–`10`), and idle stream timeout (seconds)
- Saved macros (`Name = script`, one per line)

## Limitations & Scope

- **Designed for automation, not remote gaming**: Analog sticks and progressive trigger axes are intentionally not mapped, as the goal is UI navigation, text input, and launching workflows (such as starting a jailbreak/autoloader after boot so downstream remote tools like PS5LM / payload managers can run).
- **Waking from full shutdown or crash**: Network wake (`ps5-remoteplay`) and HDMI-CEC only work when the PS5 is in **Rest Mode**. If the console is completely powered off or frozen after a crash, pair Home Assistant with a physical button pusher (such as a **SwitchBot Bot** on the Power button, which also supports long-press force shutdown) or an ESP32/Bluetooth MAC-spoofing wake mod (e.g. `pywakepsx-on-bt`) for cold boots after normal shutdowns.
- **PS4 untested**: Targets PS5 only; while parts of the protocol might work on PS4, it has not been tested.

## Acknowledgements & License

Special thanks to [@iharosi](https://github.com/iharosi) for creating the original [ha-ps5-remoteplay](https://github.com/iharosi/ha-ps5-remoteplay) integration and the [ps5-remoteplay](https://github.com/iharosi/ps5-remoteplay) library on which this project is built.

AGPL-3.0-only. Protocol implementation based on [ps5-remoteplay](https://github.com/iharosi/ps5-remoteplay), [playactor](https://github.com/dhleong/playactor), [chiaki](https://git.sr.ht/~thestr4ng3r/chiaki), and [chiaki-ng](https://github.com/streetpea/chiaki-ng).
