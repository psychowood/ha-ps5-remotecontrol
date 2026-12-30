const PS5_CARD_STRINGS = {
  en: {
    power_label: "Power",
    power_title: "Power on / Standby PS5",
    stream_label: "Stream",
    stream_title: "Start or stop streaming session",
    status_offline: "Offline",
    status_streaming: "Streaming",
    status_awake: "Awake",
    status_standby: "Standby",
    ph_offline: "PS5 unreachable",
    ph_offline_btn: "Unavailable",
    ph_standby: "PS5 is in Rest Mode",
    ph_standby_btn: "Wake PS5",
    ph_stopped: "Stream stopped — enable Stream toggle when needed",
    ph_stopped_btn: "Start Stream",
    controller: "Controller",
    keyboard: "PS5 Keyboard",
    auto_submit: "Auto-Submit",
    kbd_placeholder: "Type into open PS5 keyboard...",
    send: "Send",
    macro: "Macros",
    record: "Record",
    macro_script_placeholder: "e.g. dpad_right*2, cross, wait:1000",
    run: "Run",
    macro_name_placeholder: "Macro name to save",
    save: "Save",
    err_cmd: "PS5 command failed",
    err_save_fields: "Enter both a macro script and a macro name",
    err_save: "Failed to save macro",
  },
  it: {
    power_label: "Power",
    power_title: "Accendi / Standby PS5",
    stream_label: "Stream",
    stream_title: "Avvia o ferma sessione streaming",
    status_offline: "Offline",
    status_streaming: "Streaming",
    status_awake: "Accesa",
    status_standby: "Standby",
    ph_offline: "PS5 non raggiungibile",
    ph_offline_btn: "Non disponibile",
    ph_standby: "PS5 in Rest Mode",
    ph_standby_btn: "Accendi PS5",
    ph_stopped: "Streaming fermo — attivalo dal toggle quando vuoi",
    ph_stopped_btn: "Avvia Stream",
    controller: "Controller",
    keyboard: "Tastiera PS5",
    auto_submit: "Auto-Submit",
    kbd_placeholder: "Scrivi nella tastiera PS5 aperta...",
    send: "Invia",
    macro: "Macro",
    record: "Registra",
    macro_script_placeholder: "es. dpad_right*2, cross, wait:1000",
    run: "Esegui",
    macro_name_placeholder: "Nome macro da salvare",
    save: "Salva",
    err_cmd: "Errore comando PS5",
    err_save_fields: "Inserisci sia lo script sia il nome macro",
    err_save: "Errore salvataggio macro",
  },
};

class PS5RemoteCard extends HTMLElement {
  static getStubConfig(hass) {
    const states = (hass && hass.states) || {};
    const remote = Object.keys(states).find(
      (id) => id.startsWith("remote.") && id.endsWith("_controller")
    );
    return remote ? { entity: remote } : {};
  }

  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
    this._hass = null;
    this._domReady = false;
    this._currentStreamSrc = "";
    this._resizeObserver = null;
    this._savedMacrosKey = "";
    this._renderedLang = "";
  }

  _lang() {
    const raw =
      (this._hass && (this._hass.locale?.language || this._hass.language)) ||
      "en";
    const base = String(raw).toLowerCase().split(/[-_]/)[0];
    return PS5_CARD_STRINGS[base] ? base : "en";
  }

  _t(key) {
    const dict = PS5_CARD_STRINGS[this._lang()] || PS5_CARD_STRINGS.en;
    return dict[key] ?? PS5_CARD_STRINGS.en[key] ?? key;
  }

  setConfig(config) {
    this._config = { ...(config || {}) };
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._domReady) {
      this._buildDom();
    }
    this._render();
  }

  connectedCallback() {
    if (!this._domReady) {
      this._buildDom();
    }
    if (!this._resizeObserver && typeof ResizeObserver !== "undefined") {
      this._resizeObserver = new ResizeObserver((entries) => {
        for (const entry of entries) {
          const narrow = entry.contentRect.width < 760;
          const shell = this.shadowRoot && this.shadowRoot.querySelector(".ps5-shell");
          if (shell) {
            shell.classList.toggle("is-narrow", narrow);
          }
        }
      });
      this._resizeObserver.observe(this);
    }
    this._render();
  }

  disconnectedCallback() {
    if (this._resizeObserver) {
      this._resizeObserver.disconnect();
      this._resizeObserver = null;
    }
    const img = this.shadowRoot && this.shadowRoot.querySelector(".screen-img");
    if (img) {
      img.removeAttribute("src");
    }
    this._currentStreamSrc = "";
  }

  getCardSize() {
    return 7;
  }

  getGridOptions() {
    return {
      columns: 12,
      min_columns: 6,
      rows: 8,
      min_rows: 5,
    };
  }

  _resolveEntities() {
    const hass = this._hass;
    if (!hass || !hass.states) {
      return {};
    }
    const states = hass.states;
    const reg = hass.entities || {};
    const cfg = this._config || {};

    let deviceId = cfg.device_id || null;
    const seed = cfg.remote_entity || cfg.camera_entity || cfg.switch_entity || cfg.entity;
    if (!deviceId && seed && reg[seed] && reg[seed].device_id) {
      deviceId = reg[seed].device_id;
    }

    let deviceEntities = [];
    if (deviceId) {
      deviceEntities = Object.keys(reg).filter((eid) => reg[eid]?.device_id === deviceId);
    } else {
      // Fallback: discover entities belonging to ha_ps5_remotecontrol integration
      deviceEntities = Object.keys(reg).filter(
        (eid) => reg[eid]?.platform === "ha_ps5_remotecontrol"
      );
      if (deviceEntities.length === 0) {
        deviceEntities = Object.keys(states).filter(
          (eid) =>
            eid.endsWith("_controller") ||
            eid.endsWith("_screen") ||
            eid.endsWith("_record_macro") ||
            eid.endsWith("_keyboard_text") ||
            eid.endsWith("_macro_script")
        );
      }
    }

    const pick = (explicit, predicate) => {
      if (explicit && states[explicit]) return explicit;
      const fromReg = deviceEntities.find((eid) => states[eid] && predicate(eid, reg[eid]));
      if (fromReg) return fromReg;
      return Object.keys(states).find((eid) => predicate(eid, reg[eid]));
    };

    const remoteEntity = pick(
      cfg.remote_entity,
      (eid) => eid.startsWith("remote.") && eid.endsWith("_controller")
    );
    const cameraEntity = pick(
      cfg.camera_entity,
      (eid) => eid.startsWith("camera.") && eid.endsWith("_screen")
    );
    const recordSwitch = pick(
      cfg.record_switch,
      (eid) => eid.startsWith("switch.") && eid.endsWith("_record_macro")
    );
    const submitSwitch = pick(
      cfg.submit_switch,
      (eid) => eid.startsWith("switch.") && eid.endsWith("_keyboard_auto_submit")
    );
    const powerSwitch = pick(
      cfg.switch_entity,
      (eid) =>
        eid.startsWith("switch.") &&
        eid !== recordSwitch &&
        eid !== submitSwitch &&
        (deviceId ? deviceEntities.includes(eid) : eid.includes("ps"))
    );
    const keyboardText = pick(
      cfg.keyboard_text,
      (eid) => eid.startsWith("text.") && eid.endsWith("_keyboard_text")
    );
    const macroScript = pick(
      cfg.macro_script,
      (eid) => eid.startsWith("text.") && eid.endsWith("_macro_script")
    );
    const macroName = pick(
      cfg.macro_name,
      (eid) => eid.startsWith("text.") && eid.endsWith("_macro_name")
    );
    const runMacroBtn = pick(
      cfg.run_macro_button,
      (eid) => eid.startsWith("button.") && eid.endsWith("_run_macro")
    );
    const saveMacroBtn = pick(
      cfg.save_macro_button,
      (eid) => eid.startsWith("button.") && eid.endsWith("_save_macro")
    );

    const savedMacros = deviceEntities
      .filter(
        (eid) =>
          eid.startsWith("button.") &&
          eid.includes("_macro_") &&
          eid !== runMacroBtn &&
          eid !== saveMacroBtn &&
          states[eid]
      )
      .sort();

    return {
      powerSwitch,
      cameraEntity,
      remoteEntity,
      recordSwitch,
      submitSwitch,
      keyboardText,
      macroScript,
      macroName,
      runMacroBtn,
      saveMacroBtn,
      savedMacros,
    };
  }

  _callService(domain, service, data) {
    if (!this._hass) return;
    this._hass.callService(domain, service, data).catch((err) => {
      this._showToast(err?.message || this._t("err_cmd"));
    });
  }

  _sendButton(button, holdMs = 100) {
    const ents = this._resolveEntities();
    if (!ents.remoteEntity) return;
    this._callService("ha_ps5_remotecontrol", "send_button", {
      entity_id: ents.remoteEntity,
      button,
      action: "tap",
      hold_ms: holdMs,
    });
  }

  _showToast(msg) {
    const el = this.shadowRoot && this.shadowRoot.querySelector(".toast");
    if (!el) return;
    el.textContent = msg;
    el.classList.add("visible");
    clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(() => el.classList.remove("visible"), 3500);
  }

  _buildDom() {
    this._domReady = true;
    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          box-sizing: border-box;
        }
        ha-card {
          overflow: hidden;
          background: var(--ha-card-background, var(--card-background-color, #1c1e24));
          color: var(--primary-text-color, #f1f5f9);
          border-radius: var(--ha-card-border-radius, 12px);
        }
        .ps5-shell {
          display: grid;
          grid-template-columns: minmax(0, 1.55fr) minmax(300px, 380px);
          gap: 16px;
          padding: 16px;
          align-items: start;
        }
        .ps5-shell.is-narrow {
          grid-template-columns: 1fr;
          padding: 12px;
          gap: 14px;
        }
        @media (max-width: 760px) {
          .ps5-shell {
            grid-template-columns: 1fr;
            padding: 12px;
            gap: 14px;
          }
        }
        .screen-col {
          display: flex;
          flex-direction: column;
          gap: 12px;
          min-width: 0;
        }
        .header-bar {
          display: flex;
          flex-wrap: wrap;
          align-items: center;
          justify-content: space-between;
          gap: 10px;
        }
        .title-group {
          display: flex;
          align-items: center;
          gap: 10px;
          min-width: 0;
        }
        .title-group ha-icon {
          color: #4ea1ff;
        }
        .console-title {
          font-size: 1.1rem;
          font-weight: 600;
          white-space: nowrap;
          overflow: hidden;
          text-overflow: ellipsis;
        }
        .status-badge {
          font-size: 0.75rem;
          font-weight: 600;
          padding: 2px 9px;
          border-radius: 999px;
          background: rgba(148, 163, 184, 0.18);
          color: var(--secondary-text-color, #94a3b8);
        }
        .status-badge.awake {
          background: rgba(34, 197, 94, 0.18);
          color: #4ade80;
        }
        .status-badge.streaming {
          background: rgba(59, 130, 246, 0.22);
          color: #60a5fa;
        }
        .toggles-group {
          display: flex;
          flex-wrap: wrap;
          align-items: center;
          gap: 14px;
        }
        .toggle-item {
          display: inline-flex;
          align-items: center;
          gap: 8px;
          font-size: 0.85rem;
          font-weight: 500;
          cursor: pointer;
          user-select: none;
        }
        .switch-pill {
          position: relative;
          width: 42px;
          height: 24px;
          border-radius: 999px;
          border: none;
          background: rgba(148, 163, 184, 0.35);
          cursor: pointer;
          transition: background 0.18s ease;
          padding: 0;
        }
        .switch-pill::after {
          content: "";
          position: absolute;
          top: 3px;
          left: 3px;
          width: 18px;
          height: 18px;
          border-radius: 50%;
          background: #ffffff;
          transition: transform 0.18s ease;
        }
        .switch-pill.on {
          background: var(--primary-color, #3b82f6);
        }
        .switch-pill.on.rec {
          background: #ef4444;
        }
        .switch-pill.on::after {
          transform: translateX(18px);
        }
        .switch-pill:disabled {
          opacity: 0.45;
          cursor: not-allowed;
        }
        .screen-frame {
          position: relative;
          width: 100%;
          aspect-ratio: 16 / 9;
          background: radial-gradient(circle at 50% 35%, #192234 0%, #0b0e14 85%);
          border-radius: 10px;
          overflow: hidden;
          border: 1px solid rgba(148, 163, 184, 0.16);
          display: flex;
          align-items: center;
          justify-content: center;
        }
        .screen-img {
          width: 100%;
          height: 100%;
          object-fit: contain;
          display: none;
          background: #000;
        }
        .screen-img.active {
          display: block;
        }
        .screen-placeholder {
          display: flex;
          flex-direction: column;
          align-items: center;
          justify-content: center;
          text-align: center;
          gap: 12px;
          padding: 20px;
          color: var(--secondary-text-color, #94a3b8);
        }
        .screen-placeholder.hidden {
          display: none;
        }
        .screen-placeholder ha-icon {
          --mdc-icon-size: 46px;
          opacity: 0.7;
          color: #60a5fa;
        }
        .placeholder-btn {
          border: none;
          border-radius: 8px;
          padding: 9px 18px;
          font-size: 0.9rem;
          font-weight: 600;
          cursor: pointer;
          background: var(--primary-color, #3b82f6);
          color: #fff;
          display: inline-flex;
          align-items: center;
          gap: 8px;
        }
        .placeholder-btn:disabled {
          opacity: 0.45;
          cursor: not-allowed;
        }
        .controls-col {
          display: flex;
          flex-direction: column;
          gap: 12px;
          min-width: 0;
        }
        .panel-box {
          background: rgba(148, 163, 184, 0.08);
          border: 1px solid rgba(148, 163, 184, 0.14);
          border-radius: 10px;
          padding: 12px;
          display: flex;
          flex-direction: column;
          gap: 10px;
        }
        .section-label {
          font-size: 0.72rem;
          text-transform: uppercase;
          letter-spacing: 0.06em;
          color: var(--secondary-text-color, #94a3b8);
          font-weight: 600;
          display: flex;
          align-items: center;
          justify-content: space-between;
        }
        .ctrl-btn {
          border: 1px solid rgba(148, 163, 184, 0.22);
          background: rgba(255, 255, 255, 0.06);
          color: var(--primary-text-color, #f1f5f9);
          border-radius: 8px;
          font-weight: 600;
          cursor: pointer;
          transition: transform 0.08s ease, background 0.15s ease;
          display: inline-flex;
          align-items: center;
          justify-content: center;
          gap: 4px;
          user-select: none;
          -webkit-tap-highlight-color: transparent;
        }
        .ctrl-btn:hover:not(:disabled) {
          background: rgba(255, 255, 255, 0.14);
        }
        .ctrl-btn:active:not(:disabled) {
          transform: scale(0.95);
        }
        .ctrl-btn:disabled {
          opacity: 0.38;
          cursor: not-allowed;
        }
        .ctrl-btn.primary {
          background: var(--primary-color, #3b82f6);
          border-color: transparent;
          color: #fff;
        }
        .system-row {
          display: grid;
          grid-template-columns: repeat(5, minmax(0, 1fr));
          gap: 6px;
        }
        .system-row .ctrl-btn {
          flex-direction: column;
          gap: 2px;
          padding: 6px 3px 5px;
          font-size: 0.66rem;
          line-height: 1.1;
        }
        .sys-ha-icon {
          --mdc-icon-size: 16px;
          width: 16px;
          height: 16px;
          display: inline-flex;
          align-items: center;
          justify-content: center;
          pointer-events: none;
        }
        .sys-svg {
          width: 16px;
          height: 16px;
          display: block;
          pointer-events: none;
        }
        .sys-label {
          letter-spacing: 0.01em;
          pointer-events: none;
        }
        .dpad-icon {
          width: 15px;
          height: 15px;
          fill: currentColor;
          display: block;
          pointer-events: none;
        }
        .face-icon {
          width: 18px;
          height: 18px;
          fill: none;
          stroke: currentColor;
          stroke-width: 2.2;
          stroke-linecap: round;
          stroke-linejoin: round;
          display: block;
          pointer-events: none;
        }
        .shoulder-row {
          display: grid;
          grid-template-columns: repeat(6, minmax(0, 1fr));
          gap: 5px;
        }
        .shoulder-row .ctrl-btn {
          padding: 6px 2px;
          font-size: 0.76rem;
        }
        .pads-row {
          display: grid;
          grid-template-columns: 1fr 1fr;
          gap: 12px;
          align-items: center;
          justify-items: center;
          padding: 4px 0;
        }
        .pad-grid {
          display: grid;
          grid-template-columns: repeat(3, 44px);
          grid-template-rows: repeat(3, 44px);
          gap: 5px;
          align-items: center;
          justify-items: center;
        }
        .pad-grid .ctrl-btn {
          width: 44px;
          height: 44px;
          border-radius: 10px;
          font-size: 1rem;
        }
        .face-btn {
          border-radius: 50% !important;
          font-size: 1.05rem !important;
        }
        .face-triangle { color: #39d98a !important; }
        .face-square { color: #e066d0 !important; }
        .face-circle { color: #ff6b6b !important; }
        .face-cross { color: #60a5fa !important; }
        .dpad-center {
          width: 14px;
          height: 14px;
          border-radius: 50%;
          background: rgba(148, 163, 184, 0.25);
        }
        .input-row {
          display: flex;
          gap: 6px;
          align-items: center;
        }
        .text-input {
          flex: 1;
          min-width: 0;
          padding: 8px 10px;
          border-radius: 8px;
          border: 1px solid rgba(148, 163, 184, 0.28);
          background: rgba(0, 0, 0, 0.22);
          color: var(--primary-text-color, #f1f5f9);
          font-size: 0.85rem;
          outline: none;
        }
        .text-input:focus {
          border-color: var(--primary-color, #3b82f6);
        }
        .mini-btn {
          padding: 8px 11px;
          font-size: 0.8rem;
          white-space: nowrap;
        }
        .macro-chips {
          display: flex;
          flex-wrap: wrap;
          gap: 6px;
        }
        .macro-chip {
          padding: 6px 10px;
          font-size: 0.78rem;
          border-radius: 999px;
        }
        .toast {
          font-size: 0.8rem;
          color: #fca5a5;
          min-height: 0;
          display: none;
        }
        .toast.visible {
          display: block;
        }
      </style>

      <ha-card>
        <div class="ps5-shell">
          <div class="screen-col">
            <div class="header-bar">
              <div class="title-group">
                <ha-icon icon="mdi:sony-playstation"></ha-icon>
                <span class="console-title">PS5 Remote</span>
                <span class="status-badge">...</span>
              </div>
              <div class="toggles-group">
                <label class="toggle-item power-toggle-label" title="Power on / Standby PS5">
                  <span class="power-label">Power</span>
                  <button class="switch-pill power-switch" type="button" aria-label="Power"></button>
                </label>
                <label class="toggle-item stream-toggle-label" title="Start or stop streaming session">
                  <span class="stream-label">Stream</span>
                  <button class="switch-pill stream-switch" type="button" aria-label="Stream"></button>
                </label>
              </div>
            </div>

            <div class="screen-frame">
              <img class="screen-img" alt="PS5 Screen" />
              <div class="screen-placeholder">
                <ha-icon icon="mdi:television-off"></ha-icon>
                <div class="placeholder-text">Stream stopped</div>
                <button class="placeholder-btn" type="button">Start Stream</button>
              </div>
            </div>
            <div class="toast"></div>
          </div>

          <div class="controls-col">
            <div class="panel-box">
              <div class="section-label"><span class="ctrl-section-label">Controller</span></div>
              <div class="system-row">
                <button class="ctrl-btn" type="button" data-btn="ps" data-hold="100" title="PS" aria-label="PS">
                  <ha-icon class="sys-ha-icon" icon="mdi:sony-playstation"></ha-icon>
                  <span class="sys-label">PS</span>
                </button>
                <button class="ctrl-btn" type="button" data-btn="ps" data-hold="1000" title="PS (1s)" aria-label="PS 1s">
                  <ha-icon class="sys-ha-icon" icon="mdi:sony-playstation"></ha-icon>
                  <span class="sys-label">PS 1s</span>
                </button>
                <button class="ctrl-btn" type="button" data-btn="share" title="Share / Create" aria-label="Share">
                  <svg class="sys-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" aria-hidden="true">
                    <line x1="12" y1="17" x2="12" y2="6.5" />
                    <line x1="8" y1="17.5" x2="5" y2="9.5" />
                    <line x1="16" y1="17.5" x2="19" y2="9.5" />
                  </svg>
                  <span class="sys-label">Share</span>
                </button>
                <button class="ctrl-btn" type="button" data-btn="touchpad" title="Touchpad" aria-label="Touchpad">
                  <svg class="sys-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                    <rect x="3.5" y="6.5" width="17" height="11" rx="2.5" />
                  </svg>
                  <span class="sys-label">Pad</span>
                </button>
                <button class="ctrl-btn" type="button" data-btn="options" title="Options" aria-label="Options">
                  <svg class="sys-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" aria-hidden="true">
                    <line x1="5" y1="7.5" x2="19" y2="7.5" />
                    <line x1="5" y1="12" x2="19" y2="12" />
                    <line x1="5" y1="16.5" x2="19" y2="16.5" />
                  </svg>
                  <span class="sys-label">Opt</span>
                </button>
              </div>
              <div class="shoulder-row">
                <button class="ctrl-btn" type="button" data-btn="l1">L1</button>
                <button class="ctrl-btn" type="button" data-btn="l2">L2</button>
                <button class="ctrl-btn" type="button" data-btn="l3">L3</button>
                <button class="ctrl-btn" type="button" data-btn="r3">R3</button>
                <button class="ctrl-btn" type="button" data-btn="r2">R2</button>
                <button class="ctrl-btn" type="button" data-btn="r1">R1</button>
              </div>
              <div class="pads-row">
                <div class="pad-grid" aria-label="D-Pad">
                  <span></span>
                  <button class="ctrl-btn" type="button" data-btn="dpad_up" aria-label="D-Pad Up">
                    <svg class="dpad-icon" viewBox="0 0 24 24" aria-hidden="true"><polygon points="12,5.5 18.5,16.5 5.5,16.5" /></svg>
                  </button>
                  <span></span>
                  <button class="ctrl-btn" type="button" data-btn="dpad_left" aria-label="D-Pad Left">
                    <svg class="dpad-icon" viewBox="0 0 24 24" aria-hidden="true"><polygon points="5.5,12 16.5,5.5 16.5,18.5" /></svg>
                  </button>
                  <span class="dpad-center"></span>
                  <button class="ctrl-btn" type="button" data-btn="dpad_right" aria-label="D-Pad Right">
                    <svg class="dpad-icon" viewBox="0 0 24 24" aria-hidden="true"><polygon points="18.5,12 7.5,5.5 7.5,18.5" /></svg>
                  </button>
                  <span></span>
                  <button class="ctrl-btn" type="button" data-btn="dpad_down" aria-label="D-Pad Down">
                    <svg class="dpad-icon" viewBox="0 0 24 24" aria-hidden="true"><polygon points="12,18.5 18.5,7.5 5.5,7.5" /></svg>
                  </button>
                  <span></span>
                </div>
                <div class="pad-grid" aria-label="Face Buttons">
                  <span></span>
                  <button class="ctrl-btn face-btn face-triangle" type="button" data-btn="triangle" aria-label="Triangle">
                    <svg class="face-icon" viewBox="0 0 24 24" aria-hidden="true"><polygon points="12,5.5 18.8,17.5 5.2,17.5" /></svg>
                  </button>
                  <span></span>
                  <button class="ctrl-btn face-btn face-square" type="button" data-btn="square" aria-label="Square">
                    <svg class="face-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="1.4" /></svg>
                  </button>
                  <span></span>
                  <button class="ctrl-btn face-btn face-circle" type="button" data-btn="circle" aria-label="Circle">
                    <svg class="face-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="6.3" /></svg>
                  </button>
                  <span></span>
                  <button class="ctrl-btn face-btn face-cross" type="button" data-btn="cross" aria-label="Cross">
                    <svg class="face-icon" viewBox="0 0 24 24" aria-hidden="true"><line x1="6.5" y1="6.5" x2="17.5" y2="17.5" /><line x1="17.5" y1="6.5" x2="6.5" y2="17.5" /></svg>
                  </button>
                  <span></span>
                </div>
              </div>
            </div>

            <div class="panel-box">
              <div class="section-label">
                <span class="kbd-section-label">PS5 Keyboard</span>
                <label class="toggle-item" style="font-size: 0.72rem; text-transform: none;">
                  <span class="auto-submit-label">Auto-Submit</span>
                  <button class="switch-pill submit-switch" type="button" aria-label="Auto Submit"></button>
                </label>
              </div>
              <div class="input-row">
                <input class="text-input kbd-input" type="text" placeholder="Type into open PS5 keyboard..." />
                <button class="ctrl-btn primary mini-btn kbd-send-btn" type="button">Send</button>
              </div>
            </div>

            <div class="panel-box">
              <div class="section-label">
                <span class="macro-section-label">Macros</span>
                <label class="toggle-item" style="font-size: 0.72rem; text-transform: none;">
                  <span class="record-label">Record</span>
                  <button class="switch-pill rec rec-switch" type="button" aria-label="Record Macro"></button>
                </label>
              </div>
              <div class="input-row">
                <input class="text-input macro-script-input" type="text" placeholder="e.g. dpad_right*2, cross, wait:1000" />
                <button class="ctrl-btn primary mini-btn macro-run-btn" type="button">Run</button>
              </div>
              <div class="input-row">
                <input class="text-input macro-name-input" type="text" placeholder="Macro name to save" />
                <button class="ctrl-btn mini-btn macro-save-btn" type="button">Save</button>
              </div>
              <div class="macro-chips"></div>
            </div>
          </div>
        </div>
      </ha-card>
    `;

    const root = this.shadowRoot;
    root.querySelectorAll("[data-btn]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const name = btn.getAttribute("data-btn");
        const hold = parseInt(btn.getAttribute("data-hold") || "100", 10);
        this._sendButton(name, hold);
      });
    });

    root.querySelector(".power-switch").addEventListener("click", () => {
      const ents = this._resolveEntities();
      if (!ents.powerSwitch) return;
      const isOn = this._hass?.states[ents.powerSwitch]?.state === "on";
      this._callService("switch", isOn ? "turn_off" : "turn_on", {
        entity_id: ents.powerSwitch,
      });
    });

    const toggleStream = () => {
      const ents = this._resolveEntities();
      if (!ents.remoteEntity) return;
      const isOn = this._hass?.states[ents.remoteEntity]?.state === "on";
      this._callService("remote", isOn ? "turn_off" : "turn_on", {
        entity_id: ents.remoteEntity,
      });
    };
    root.querySelector(".stream-switch").addEventListener("click", toggleStream);
    root.querySelector(".placeholder-btn").addEventListener("click", () => {
      const ents = this._resolveEntities();
      const awake = ents.powerSwitch && this._hass?.states[ents.powerSwitch]?.state === "on";
      if (!awake && ents.powerSwitch) {
        this._callService("switch", "turn_on", { entity_id: ents.powerSwitch });
      } else {
        toggleStream();
      }
    });

    root.querySelector(".submit-switch").addEventListener("click", () => {
      const ents = this._resolveEntities();
      if (!ents.submitSwitch) return;
      const isOn = this._hass?.states[ents.submitSwitch]?.state === "on";
      this._callService("switch", isOn ? "turn_off" : "turn_on", {
        entity_id: ents.submitSwitch,
      });
    });

    root.querySelector(".rec-switch").addEventListener("click", () => {
      const ents = this._resolveEntities();
      if (!ents.recordSwitch) return;
      const isOn = this._hass?.states[ents.recordSwitch]?.state === "on";
      this._callService("switch", isOn ? "turn_off" : "turn_on", {
        entity_id: ents.recordSwitch,
      });
    });

    const kbdInput = root.querySelector(".kbd-input");
    const sendKbd = () => {
      const ents = this._resolveEntities();
      const val = kbdInput.value;
      if (!val || !ents.keyboardText) return;
      this._callService("text", "set_value", {
        entity_id: ents.keyboardText,
        value: val,
      });
      kbdInput.value = "";
    };
    root.querySelector(".kbd-send-btn").addEventListener("click", sendKbd);
    kbdInput.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        sendKbd();
      }
    });

    const scriptInput = root.querySelector(".macro-script-input");
    const commitScript = () => {
      const ents = this._resolveEntities();
      if (!ents.macroScript) return;
      this._callService("text", "set_value", {
        entity_id: ents.macroScript,
        value: scriptInput.value,
      });
    };
    scriptInput.addEventListener("change", commitScript);

    root.querySelector(".macro-run-btn").addEventListener("click", () => {
      const ents = this._resolveEntities();
      const currentVal = scriptInput.value.trim();
      if (currentVal && ents.remoteEntity) {
        this._callService("ha_ps5_remotecontrol", "run_macro", {
          entity_id: ents.remoteEntity,
          script: currentVal,
        });
      } else if (ents.runMacroBtn) {
        this._callService("button", "press", { entity_id: ents.runMacroBtn });
      }
    });

    const nameInput = root.querySelector(".macro-name-input");
    root.querySelector(".macro-save-btn").addEventListener("click", async () => {
      const ents = this._resolveEntities();
      if (!ents.macroName || !ents.macroScript || !ents.saveMacroBtn || !this._hass) return;
      const nameVal = nameInput.value.trim();
      const scriptVal = scriptInput.value.trim();
      if (!nameVal || !scriptVal) {
        this._showToast(this._t("err_save_fields"));
        return;
      }
      try {
        await this._hass.callService("text", "set_value", {
          entity_id: ents.macroName,
          value: nameVal,
        });
        await this._hass.callService("text", "set_value", {
          entity_id: ents.macroScript,
          value: scriptVal,
        });
        await this._hass.callService("button", "press", {
          entity_id: ents.saveMacroBtn,
        });
      } catch (err) {
        this._showToast(err?.message || this._t("err_save"));
      }
    });
  }

  _render() {
    if (!this._domReady || !this._hass) return;
    const root = this.shadowRoot;
    const ents = this._resolveEntities();
    const states = this._hass.states || {};

    const powerState = ents.powerSwitch ? states[ents.powerSwitch] : null;
    const remoteState = ents.remoteEntity ? states[ents.remoteEntity] : null;
    const cameraState = ents.cameraEntity ? states[ents.cameraEntity] : null;
    const recState = ents.recordSwitch ? states[ents.recordSwitch] : null;
    const submitState = ents.submitSwitch ? states[ents.submitSwitch] : null;
    const scriptState = ents.macroScript ? states[ents.macroScript] : null;
    const nameState = ents.macroName ? states[ents.macroName] : null;

    const isAvailable = Boolean(powerState && powerState.state !== "unavailable");
    const isAwake = Boolean(powerState && powerState.state === "on");
    const isStreaming = Boolean(isAwake && remoteState && remoteState.state === "on");

    const titleEl = root.querySelector(".console-title");
    titleEl.textContent =
      this._config.title ||
      (powerState && powerState.attributes?.friendly_name) ||
      "PS5 Remote";

    const lang = this._lang();
    if (this._renderedLang !== lang) {
      this._renderedLang = lang;
      root.querySelector(".power-toggle-label").title = this._t("power_title");
      root.querySelector(".power-label").textContent = this._t("power_label");
      root.querySelector(".stream-toggle-label").title = this._t("stream_title");
      root.querySelector(".stream-label").textContent = this._t("stream_label");
      root.querySelector(".ctrl-section-label").textContent = this._t("controller");
      root.querySelector(".kbd-section-label").textContent = this._t("keyboard");
      root.querySelector(".auto-submit-label").textContent = this._t("auto_submit");
      root.querySelector(".kbd-input").placeholder = this._t("kbd_placeholder");
      root.querySelector(".kbd-send-btn").textContent = this._t("send");
      root.querySelector(".macro-section-label").textContent = this._t("macro");
      root.querySelector(".record-label").textContent = this._t("record");
      root.querySelector(".macro-script-input").placeholder = this._t("macro_script_placeholder");
      root.querySelector(".macro-run-btn").textContent = this._t("run");
      root.querySelector(".macro-name-input").placeholder = this._t("macro_name_placeholder");
      root.querySelector(".macro-save-btn").textContent = this._t("save");
    }

    const badge = root.querySelector(".status-badge");
    badge.className = "status-badge";
    if (!isAvailable) {
      badge.textContent = this._t("status_offline");
    } else if (isStreaming) {
      badge.textContent = this._t("status_streaming");
      badge.classList.add("streaming");
    } else if (isAwake) {
      badge.textContent = this._t("status_awake");
      badge.classList.add("awake");
    } else {
      badge.textContent = this._t("status_standby");
    }

    const powerSwitchEl = root.querySelector(".power-switch");
    powerSwitchEl.classList.toggle("on", isAwake);
    powerSwitchEl.disabled = !isAvailable;

    const streamSwitchEl = root.querySelector(".stream-switch");
    streamSwitchEl.classList.toggle("on", isStreaming);
    streamSwitchEl.disabled = !isAwake || !ents.remoteEntity;

    // Never request camera_proxy_stream automatically when stream toggle is OFF
    const img = root.querySelector(".screen-img");
    const placeholder = root.querySelector(".screen-placeholder");
    const phText = root.querySelector(".placeholder-text");
    const phBtn = root.querySelector(".placeholder-btn");

    if (isStreaming && ents.cameraEntity && cameraState) {
      const token = cameraState.attributes?.access_token;
      const nextSrc = token
        ? `/api/camera_proxy_stream/${ents.cameraEntity}?token=${encodeURIComponent(token)}`
        : `/api/camera_proxy_stream/${ents.cameraEntity}`;
      if (this._currentStreamSrc !== nextSrc) {
        this._currentStreamSrc = nextSrc;
        img.src = nextSrc;
      }
      img.classList.add("active");
      placeholder.classList.add("hidden");
    } else {
      if (this._currentStreamSrc) {
        this._currentStreamSrc = "";
        img.removeAttribute("src");
      }
      img.classList.remove("active");
      placeholder.classList.remove("hidden");
      if (!isAvailable) {
        phText.textContent = this._t("ph_offline");
        phBtn.textContent = this._t("ph_offline_btn");
        phBtn.disabled = true;
      } else if (!isAwake) {
        phText.textContent = this._t("ph_standby");
        phBtn.textContent = this._t("ph_standby_btn");
        phBtn.disabled = !ents.powerSwitch;
      } else {
        phText.textContent = this._t("ph_stopped");
        phBtn.textContent = this._t("ph_stopped_btn");
        phBtn.disabled = !ents.remoteEntity;
      }
    }

    root.querySelectorAll("[data-btn]").forEach((btn) => {
      btn.disabled = !isAwake;
    });

    const kbdInput = root.querySelector(".kbd-input");
    const kbdBtn = root.querySelector(".kbd-send-btn");
    kbdInput.disabled = !isAwake || !ents.keyboardText;
    kbdBtn.disabled = !isAwake || !ents.keyboardText;

    const submitSw = root.querySelector(".submit-switch");
    submitSw.classList.toggle("on", submitState?.state === "on");
    submitSw.disabled = !ents.submitSwitch;

    const recSw = root.querySelector(".rec-switch");
    recSw.classList.toggle("on", recState?.state === "on");
    recSw.disabled = !ents.recordSwitch;

    const scriptInput = root.querySelector(".macro-script-input");
    if (root.activeElement !== scriptInput && scriptState) {
      const full = scriptState.attributes?.full_script ?? scriptState.state ?? "";
      if (scriptInput.value !== full) {
        scriptInput.value = full;
      }
    }

    const nameInput = root.querySelector(".macro-name-input");
    if (root.activeElement !== nameInput && nameState) {
      const val = nameState.state ?? "";
      if (nameInput.value !== val) {
        nameInput.value = val;
      }
    }

    const chipsBox = root.querySelector(".macro-chips");
    const macroKey = ents.savedMacros
      .map((eid) => `${eid}:${states[eid]?.state}:${states[eid]?.attributes?.friendly_name || ""}`)
      .join("|");
    if (this._savedMacrosKey !== macroKey) {
      this._savedMacrosKey = macroKey;
      chipsBox.innerHTML = "";
      for (const eid of ents.savedMacros) {
        const st = states[eid];
        const rawLabel = st?.attributes?.friendly_name || eid;
        const label = rawLabel.replace(/^.*?Macro:\s*/i, "");
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "ctrl-btn macro-chip";
        chip.textContent = label;
        chip.title = st?.attributes?.script || eid;
        chip.disabled = st?.state === "unavailable";
        chip.addEventListener("click", () => {
          this._callService("button", "press", { entity_id: eid });
        });
        chipsBox.appendChild(chip);
      }
    } else {
      const chips = chipsBox.querySelectorAll(".macro-chip");
      ents.savedMacros.forEach((eid, idx) => {
        if (chips[idx]) {
          chips[idx].disabled = states[eid]?.state === "unavailable";
        }
      });
    }
  }
}

if (!customElements.get("ps5-remote-card")) {
  customElements.define("ps5-remote-card", PS5RemoteCard);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === "ps5-remote-card")) {
  window.customCards.push({
    type: "ps5-remote-card",
    name: "PS5 Remote Control",
    description: "PS5 screen stream (on-demand toggle), dual-column controller pad, keyboard and macros.",
  });
}
