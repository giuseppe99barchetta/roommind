import { LitElement, html, css, nothing } from "lit";
import { unsafeHTML } from "lit/directives/unsafe-html.js";
import { customElement, property, state } from "lit/decorators.js";
import type {
  HomeAssistant,
  HouseVacation,
  RoomVacation,
  HassArea,
  RoomConfig,
  ClimateMode,
  ScheduleEntry,
  CoverScheduleEntry,
  DeviceConfig,
  DehumidifierConfig,
  DeviceType,
  DeviceRole,
  HeatSourceStrategy,
  CapacityPriority,
} from "../types";
import { HEAT_SOURCE_FALLBACK_DEFAULTS } from "../types";
import "./rs-room-insights";
import "./rs-schedule-settings";
import type { ScheduleCardPart } from "./rs-schedule-settings";
import "./room-detail/rs-target-temps";
import { temperaturesHelp } from "./room-detail/edit-dialog-help";
import "./rs-device-section";
import "./rs-dehumidifier-section";
import type { HumiditySettings } from "./rs-dehumidifier-section";
import "./rs-sensor-section";
import "./rs-override-section";
import "./rs-comfort-section";
import {
  ROOM_PET_DEFAULTS,
  roomPetSettings,
  type HousePetComfort,
  type RoomPetSettings,
} from "../utils/pet-settings";
import "./rs-presence-section";
import "./rs-pet-section";
import "./rs-vacation-section";
import "./rs-adaptive-comfort-section";
import {
  ROOM_ADAPTIVE_DEFAULTS,
  roomAdaptiveSettings,
  type RoomAdaptiveSettings,
} from "../utils/adaptive-comfort";
import "./rs-covers-section";
import "./rs-heat-source-section";
import "./shared/rs-heat-source-choice";
import "../components/shared/rs-toggle-row";
import "../components/shared/rs-edit-dialog";
import "../components/shared/rs-info-icon";
import "./room-detail/rs-room-hero";
import "./shared/rs-list-card";
import "./shared/rs-list-row";
import "./shared/rs-segmented";
import "./shared/rs-icon-button";
import type { EffectiveOverride } from "../utils/override";
import { heatSourceStatus } from "../utils/heat-source-status";
import { localize, type TranslationKey } from "../utils/localize";
import { fireSaveStatus } from "../utils/events";
import { ROOM_SECTIONS, type RoomSection } from "../utils/room-sections";
import "./shared/rs-master-detail";
import { DEFAULT_COLD_ALERT_MINUTES, DEFAULT_COLD_ALERT_TEMPERATURE } from "../utils/constants";
import type { AirQualityConfig } from "./rs-sensor-section";
import { changedSettings, snapshotSettings } from "../utils/settings-diff";
import { resolveHeatingSystemType } from "../utils/device-utils";
import type { RsOverrideSection } from "./rs-override-section";

const CONTROL_DOCS_URL =
  "https://github.com/giuseppe99barchetta/roommind/blob/main/docs/control-and-devices.md";

type EditableSection =
  | "schedule"
  | "temperatures"
  | "devices"
  | "sensors"
  | "presence"
  | "covers"
  | "heatSource"
  | "dehumidifier";

@customElement("rs-room-detail")
export class RsRoomDetail extends LitElement {
  @property({ attribute: false }) public area!: HassArea;
  @property({ attribute: false }) public rooms: Record<string, RoomConfig> = {};
  @property({ attribute: false }) public config: RoomConfig | null = null;
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ type: Boolean }) public presenceEnabled = false;
  @property({ attribute: false }) public presencePersons: string[] = [];
  @property({ type: Boolean }) public climateControlActive = true;

  @property({ type: Boolean }) public valveProtectionEnabled = false;
  @property({ type: String }) public boilerEntity = "";
  @property({ attribute: false }) public bypassEntities: string[] = [];
  @property({ type: String }) public presenceAwayAction: "eco" | "off" = "eco";
  /** The house's Pet Comfort Mode; null or disabled: nothing about it is shown. */
  @property({ attribute: false }) public petComfort: HousePetComfort | null = null;
  @property({ type: String }) public scheduleOffAction: "eco" | "off" = "eco";
  @property({ type: String }) public controlMode: "mpc" | "bangbang" = "bangbang";
  @property({ type: Boolean }) public vacationActive = false;
  /** Default length (min) of a new heat source choice, from the settings. */
  @property({ type: Number }) public heatSourceChoiceMinutes = 120;
  @property({ attribute: false }) public vacationUntil: number | null = null;
  /** The house's vacation temperatures, for the room's own ones. */
  @property({ attribute: false }) public vacationDefaults: HouseVacation | null = null;
  @property({ attribute: false }) public outdoorTemp: number | null = null;
  // The override section's effective override (optimistic), shown in the hero
  @state() private _override: EffectiveOverride | null = null;

  @state() private _dehumidifier: DehumidifierConfig | null = null;
  @state() private _humidity: HumiditySettings = {
    humidity_comfort_enabled: false,
    humidity_target: 55,
    humidity_tolerance: 5,
    humidity_priority: "balanced",
    humidity_season_targets: {},
  };
  @state() private _devices: DeviceConfig[] = [];
  @state() private _selectedTempSensor = "";
  @state() private _selectedHumiditySensor = "";
  @state() private _airQuality: AirQualityConfig = {
    co2_sensor: "",
    co2_threshold: 1000,
    voc_sensor: "",
    voc_threshold: null,
    ventilation_entity: "",
  };
  @state() private _selectedOccupancySensors: Set<string> = new Set();
  @state() private _selectedWindowSensors: Set<string> = new Set();
  @state() private _windowOpenDelay = 0;
  @state() private _windowCloseDelay = 0;
  @state() private _keepFanOnlyOnWindowOpen = true;
  @state() private _preconditioningEnabled = true;
  @state() private _residualControlEnabled = false;
  @state() private _moldFRsi = 0.8;
  @state() private _coldAlertTemperature = DEFAULT_COLD_ALERT_TEMPERATURE;
  @state() private _coldAlertMinutes = DEFAULT_COLD_ALERT_MINUTES;
  @state() private _climateMode: ClimateMode = "auto";
  @state() private _schedules: ScheduleEntry[] = [];
  @state() private _scheduleSelectorEntity = "";
  @state() private _comfortHeat = 21.0;
  @state() private _comfortCool = 24.0;
  @state() private _ecoHeat = 17.0;
  @state() private _ecoCool = 27.0;
  @state() private _activeProfile = "";
  @state() private _nightModeEnabled = false;
  @state() private _nightStart = "22:00";
  @state() private _nightEnd = "07:00";
  @state() private _nightHeatDelta = -0.5;
  @state() private _nightCoolDelta = 0.5;
  @state() private _nightRampMinutes = 60;
  /** The sub-page to show, "" for the room itself. */
  @property() public section: RoomSection | "" = "";
  /** Room for the section list beside the section. */
  @property({ type: Boolean }) public wide = false;
  @state() private _error = "";
  @state() private _dirty = false;
  private _deleting = false;
  private _editRevision = 0;
  @state() private _editing: EditableSection | null = null;
  @state() private _focusDevice = "";
  @state() private _detailView: "overview" | "equipment" | "advanced" = "overview";
  @state() private _selectedPresencePersons: string[] = [];
  @state() private _displayName = "";
  @state() private _selectedCovers: Set<string> = new Set();
  @state() private _coversAutoEnabled = false;
  @state() private _coversDeployThreshold = 1.5;
  @state() private _coversMinPosition = 0;
  @state() private _coversOverrideMinutes = 60;
  @state() private _coverSchedules: CoverScheduleEntry[] = [];
  @state() private _coverScheduleSelectorEntity = "";
  @state() private _coversNightClose = false;
  @state() private _coversNightPosition = 0;
  @state() private _coversSnapDeploy = false;
  @state() private _coverOrientations: Record<string, number> = {};
  @state() private _coversNightCloseElevation = 0;
  @state() private _coversNightCloseOffsetMinutes = 0;
  @state() private _coversOutdoorMinTemp: number | null = 10;
  @state() private _coverMinPositions: Record<string, number> = {};
  @state() private _ignorePresence = false;
  @state() private _pets: RoomPetSettings = ROOM_PET_DEFAULTS;
  @state() private _vacation: RoomVacation = { vacation_heat: null, vacation_cool: null };
  @state() private _adaptive: RoomAdaptiveSettings = ROOM_ADAPTIVE_DEFAULTS;
  @state() private _isOutdoor = false;
  @state() private _valveProtectionExclude: Set<string> = new Set();
  @state() private _climateControlEnabled = true;
  @state() private _heatSourceOrchestration = false;
  @state() private _heatSourcePrimaryDelta = 1.5;
  @state() private _heatSourceOutdoorThreshold = 5.0;
  @state() private _heatSourceAcMinOutdoor = -15.0;
  @state() private _nativeHeatSource = false;
  @state() private _heatSourceBoilerOutdoorThreshold = 2;
  @state() private _heatSourceHeatPumpOutdoorThreshold = 8;
  @state() private _heatSourceHybridDelta = 1.5;
  @state() private _heatSourceStrategy: HeatSourceStrategy = "auto";
  @state() private _capacityPriority: CapacityPriority = "normal";
  @state() private _capacityPriorityEntity = "";
  @state() private _heatSourceFallbacks = { ...HEAT_SOURCE_FALLBACK_DEFAULTS };
  @state() private _heatPumpPowerWatts = 0;
  @state() private _optimisticCoverResume = false;

  private _prevAreaId: string | null = null;
  private _saveDebounce?: ReturnType<typeof setTimeout>;
  // Room fields as last known to the backend (JSON per key); a save sends only the
  // keys that differ, so an open room page does not undo changes made elsewhere.
  // null for a room not stored yet: its first save sends everything.
  private _savedPayload: Record<string, string> | null = null;
  // Saves run one after another: each compares against what the previous one stored,
  // so reverting a value while a save is in flight still reaches the backend.
  private _saveQueue: Promise<void> = Promise.resolve();
  private _savesInFlight = 0;

  static styles = css`
    /* The fork's own sections (comfort and profiles, dehumidifier) bring no inner spacing of
       their own: inside a list card they get the card's side and bottom padding */
    .fork-section {
      display: block;
      padding: 0 var(--rs-space-4) var(--rs-space-4);
    }

    .layout:focus,
    .section:focus {
      outline: none;
    }

    .layout {
      display: grid;
      grid-template-columns: minmax(0, 1fr);
      gap: 16px;
      align-items: start;
    }
    .col {
      display: flex;
      flex-direction: column;
      gap: 16px;
      min-width: 0;
    }
    @media (min-width: 960px) {
      .layout {
        grid-template-columns: minmax(320px, 420px) minmax(0, 1fr);
      }
      .col.left {
        position: sticky;
        top: var(--rs-sticky-top, 72px);
      }
    }
    .mode {
      padding: 4px 16px 16px;
    }
    .choice {
      padding: 0 16px 16px;
    }
    .mode-label,
    .mode-desc {
      font-size: 13px;
      color: var(--secondary-text-color);
      margin: 8px 0 6px;
    }
    :host {
      display: block;
      max-width: 2400px;
      margin: 0 auto;
    }

    .detail-layout {
      display: flex;
      flex-direction: column;
      gap: 22px;
    }
    .detail-navigation {
      display: flex;
      align-items: center;
      gap: 8px;
      overflow-x: auto;
      padding: 4px;
      border-radius: 15px;
      background: var(--secondary-background-color, rgba(127, 127, 127, 0.09));
      scrollbar-width: thin;
    }
    .detail-tab {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 9px;
      flex: 1 0 auto;
      white-space: nowrap;
      padding: 12px 14px;
      min-height: 44px;
      border: 1px solid transparent;
      border-radius: 12px;
      background: transparent;
      color: var(--secondary-text-color);
      font: inherit;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      transition:
        background 0.2s ease,
        color 0.2s ease,
        box-shadow 0.2s ease;
    }
    .detail-tab ha-icon {
      --mdc-icon-size: 19px;
    }
    .detail-tab:hover {
      color: var(--primary-text-color);
    }
    .detail-tab[aria-pressed="true"] {
      background: var(--card-background-color);
      color: var(--primary-text-color);
      box-shadow: 0 2px 10px rgba(0, 0, 0, 0.06);
    }
    .detail-tab[aria-pressed="true"] ha-icon {
      color: var(--primary-color);
    }
    .detail-tab:focus-visible {
      outline: 2px solid var(--primary-color);
      outline-offset: -2px;
    }
    .detail-grid[data-view="overview"] > :not([data-group="overview"]),
    .detail-grid[data-view="equipment"] > :not([data-group="equipment"]),
    .detail-grid[data-view="advanced"] > :not([data-group="advanced"]) {
      display: none;
    }

    .detail-grid {
      display: grid;
      grid-template-columns: repeat(12, minmax(0, 1fr));
      gap: 16px;
      align-items: start;
    }

    .detail-grid > * {
      min-width: 0;
    }
    .detail-grid[data-view="equipment"] > .optional-card {
      grid-column: span 6;
    }

    .control-card,
    .comfort-card,
    .schedule-card {
      grid-column: span 4;
    }
    .devices-card,
    .dehumidifier-card,
    .sensors-card {
      grid-column: span 6;
    }
    .optional-card {
      grid-column: span 4;
    }
    .insights-card {
      grid-column: 1 / -1;
    }
    @media (min-width: 1051px) {
      /* Tall comfort card spans two rows so the heat-source card fills the gap under the others. */
      .detail-grid[data-view="overview"] > .comfort-card {
        grid-row: span 2;
      }
    }

    .control-card rs-toggle-row {
      margin-bottom: 16px;
      padding-bottom: 16px;
      border-bottom: 1px solid var(--divider-color);
    }

    @media (max-width: 1050px) {
      .control-card,
      .comfort-card,
      .schedule-card,
      .optional-card {
        grid-column: span 6;
      }
      .devices-card,
      .dehumidifier-card,
      .sensors-card {
        grid-column: span 6;
      }
    }

    @media (max-width: 680px) {
      .detail-grid {
        grid-template-columns: 1fr;
      }
      .detail-grid > * {
        grid-column: 1;
      }
      .detail-grid[data-view="equipment"] > .optional-card {
        grid-column: 1;
      }
      .detail-navigation {
        border-radius: 12px;
      }
      .detail-tab {
        padding: 10px 12px;
        font-size: 12px;
      }
      .detail-tab ha-icon {
        --mdc-icon-size: 17px;
      }
    }

    /* Section cards handled by rs-section-card */

    /* YAML code block for info panels (slotted into edit dialogs) */
    .yaml-block {
      background: var(--code-editor-background-color, rgba(0, 0, 0, 0.35));
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.12));
      border-radius: 6px;
      padding: 10px 14px;
      margin: 8px 0;
      font-family: var(--code-font-family, monospace);
      font-size: 12px;
      line-height: 1.6;
      white-space: pre;
      overflow-x: auto;
      color: var(--primary-text-color);
    }
    .yaml-key {
      color: #82aaff;
    }
    .yaml-value {
      color: #e2a76a;
    }

    /* Actions */
    .actions {
      display: flex;
      align-items: center;
      gap: 12px;
      margin-top: 8px;
      margin-bottom: 24px;
    }

    .error {
      color: var(--error-color, #d32f2f);
      font-size: 13px;
      margin-top: 8px;
    }

    .field-hint {
      color: var(--secondary-text-color);
      font-size: 12px;
    }

    .exceptions-link {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      background: none;
      border: none;
      padding: 8px 0 0;
      margin: 0;
      cursor: pointer;
      font-size: 13px;
      color: var(--primary-color);
      font-family: inherit;
    }

    .exceptions-link:hover {
      text-decoration: underline;
    }

    .helper-link {
      display: inline-block;
      margin-top: 12px;
      color: var(--primary-color);
      font-size: 12px;
      text-decoration: none;
    }

    .helper-link:hover {
      text-decoration: underline;
    }

    .presence-hint {
      margin: 0 16px 8px;
      font-size: 13px;
      color: var(--secondary-text-color);
    }

    .presence-link {
      margin: 0 16px 16px;
    }
  `;

  connectedCallback() {
    super.connectedCallback();
    this._initFromConfig();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._flushSave();
  }

  updated(changedProps: Map<string, unknown>) {
    const previous = changedProps.get("section");
    // A new page starts at its top, with the focus on it
    if (previous !== undefined) {
      globalThis.window?.scrollTo?.(0, 0);
      this.renderRoot
        ?.querySelector<HTMLElement>(".section, .layout")
        ?.focus({ preventScroll: true });
    }

    const currentAreaId = this.config?.area_id ?? this.area?.area_id ?? null;
    const areaChanged = currentAreaId !== this._prevAreaId;

    if (areaChanged) {
      // State still holds the previous room's values here: save them to that room.
      if (this._prevAreaId) this._flushSave(this._prevAreaId);
      this._detailView = "overview";
      this._deleting = false;
      this._initFromConfig();
      this._prevAreaId = currentAreaId;
    } else if (changedProps.has("config") && !this._dirty && !this._saveDebounce) {
      const prevConfig = changedProps.get("config") as RoomConfig | null | undefined;
      // Follow a stored change made elsewhere (automation, switch, card, other device);
      // live-only refreshes keep the fields as they are.
      if (
        prevConfig === null ||
        prevConfig === undefined ||
        storedConfigChanged(prevConfig, this.config)
      ) {
        this._initFromConfig();
      }
    }

    if (
      changedProps.has("config") &&
      this._optimisticCoverResume &&
      !this.config?.live?.cover_auto_paused
    ) {
      this._optimisticCoverResume = false;
    }
  }

  private _initFromConfig() {
    this._airQuality = {
      co2_sensor: this.config?.co2_sensor ?? "",
      co2_threshold: this.config?.co2_threshold ?? 1000,
      voc_sensor: this.config?.voc_sensor ?? "",
      voc_threshold: this.config?.voc_threshold ?? null,
      ventilation_entity: this.config?.ventilation_entity ?? "",
    };
    this._dehumidifier = this.config?.dehumidifier
      ? {
          ...this.config.dehumidifier,
          served_area_ids: [...this.config.dehumidifier.served_area_ids],
        }
      : null;
    this._humidity = {
      humidity_comfort_enabled: this.config?.humidity_comfort_enabled ?? false,
      humidity_target: this.config?.humidity_target ?? 55,
      humidity_tolerance: this.config?.humidity_tolerance ?? 5,
      humidity_priority: this.config?.humidity_priority ?? "balanced",
      humidity_season_targets: { ...(this.config?.humidity_season_targets ?? {}) },
    };
    if (this.config) {
      if (this.config.devices?.length) {
        this._devices = [...this.config.devices];
      } else {
        this._devices = [
          ...(this.config.thermostats ?? []).map((eid) => ({
            entity_id: eid,
            type: "trv" as DeviceType,
            role: "auto" as DeviceRole,
            heating_system_type: this.config!.heating_system_type ?? "",
          })),
          ...(this.config.acs ?? []).map((eid) => ({
            entity_id: eid,
            type: "ac" as DeviceType,
            role: "auto" as DeviceRole,
          })),
        ];
      }
      this._selectedTempSensor = this.config.temperature_sensor;
      this._selectedHumiditySensor = this.config.humidity_sensor ?? "";
      this._selectedOccupancySensors = new Set(this.config.occupancy_sensors ?? []);
      this._selectedWindowSensors = new Set(this.config.window_sensors ?? []);
      this._windowOpenDelay = this.config.window_open_delay ?? 0;
      this._windowCloseDelay = this.config.window_close_delay ?? 0;
      this._keepFanOnlyOnWindowOpen = this.config.keep_fan_only_on_window_open ?? true;
      this._preconditioningEnabled = this.config.preconditioning_enabled ?? true;
      this._residualControlEnabled = this.config.residual_control_enabled ?? false;
      this._moldFRsi = this.config.mold_f_rsi ?? 0.8;
      this._coldAlertTemperature =
        this.config.cold_alert_temperature ?? DEFAULT_COLD_ALERT_TEMPERATURE;
      this._coldAlertMinutes = this.config.cold_alert_minutes ?? DEFAULT_COLD_ALERT_MINUTES;
      this._climateMode = this.config.climate_mode;
      this._schedules = this.config.schedules ?? [];
      this._scheduleSelectorEntity = this.config.schedule_selector_entity ?? "";
      this._comfortHeat = this.config.comfort_heat ?? 21.0;
      this._comfortCool = this.config.comfort_cool ?? 24.0;
      this._ecoHeat = this.config.eco_heat ?? 17.0;
      this._ecoCool = this.config.eco_cool ?? 27.0;
      this._activeProfile = this.config.active_profile ?? "";
      this._nightModeEnabled = this.config.night_mode_enabled ?? false;
      this._nightStart = this.config.night_start ?? "22:00";
      this._nightEnd = this.config.night_end ?? "07:00";
      this._nightHeatDelta = this.config.night_heat_delta ?? -0.5;
      this._nightCoolDelta = this.config.night_cool_delta ?? 0.5;
      this._nightRampMinutes = this.config.night_ramp_minutes ?? 60;
      this._selectedPresencePersons = this.config.presence_persons ?? [];
      this._displayName = this.config.display_name ?? "";
      this._selectedCovers = new Set(this.config.covers ?? []);
      this._coversAutoEnabled = this.config.covers_auto_enabled ?? false;
      this._coversDeployThreshold = this.config.covers_deploy_threshold ?? 1.5;
      this._coversMinPosition = this.config.covers_min_position ?? 0;
      this._coversOverrideMinutes = this.config.covers_override_minutes ?? 60;
      this._coverSchedules = this.config.cover_schedules ?? [];
      this._coverScheduleSelectorEntity = this.config.cover_schedule_selector_entity ?? "";
      this._coversNightClose = this.config.covers_night_close ?? false;
      this._coversNightPosition = this.config.covers_night_position ?? 0;
      this._coversSnapDeploy = this.config.covers_snap_deploy ?? false;
      this._coverOrientations = this.config.cover_orientations ?? {};
      this._coversNightCloseElevation = this.config.covers_night_close_elevation ?? 0;
      this._coversNightCloseOffsetMinutes = this.config.covers_night_close_offset_minutes ?? 0;
      this._coversOutdoorMinTemp = this.config.covers_outdoor_min_temp ?? 10;
      this._coverMinPositions = this.config.cover_min_positions ?? {};
      this._ignorePresence = this.config.ignore_presence ?? false;
      this._pets = roomPetSettings(this.config);
      this._vacation = {
        vacation_heat: this.config.vacation_heat ?? null,
        vacation_cool: this.config.vacation_cool ?? null,
      };
      this._adaptive = roomAdaptiveSettings(this.config);
      this._isOutdoor = this.config.is_outdoor ?? false;
      this._valveProtectionExclude = new Set(this.config.valve_protection_exclude ?? []);
      this._climateControlEnabled = this.config.climate_control_enabled ?? true;
      this._heatSourceOrchestration = this.config.heat_source_orchestration ?? false;
      this._heatSourcePrimaryDelta = this.config.heat_source_primary_delta ?? 1.5;
      this._heatSourceOutdoorThreshold = this.config.heat_source_outdoor_threshold ?? 5.0;
      this._heatSourceAcMinOutdoor = this.config.heat_source_ac_min_outdoor ?? -15.0;
      this._nativeHeatSource = this.config.native_heat_source ?? false;
      this._heatSourceBoilerOutdoorThreshold =
        this.config.heat_source_boiler_outdoor_threshold ?? 2;
      this._heatSourceHeatPumpOutdoorThreshold =
        this.config.heat_source_heat_pump_outdoor_threshold ?? 8;
      this._heatSourceHybridDelta = this.config.heat_source_hybrid_delta ?? 1.5;
      this._heatSourceStrategy = this.config.heat_source_strategy ?? "auto";
      this._capacityPriority = this.config.capacity_priority ?? "normal";
      this._capacityPriorityEntity = this.config.capacity_priority_entity ?? "";
      this._heatSourceFallbacks = {
        unavailable:
          this.config.heat_source_fallback_unavailable ?? HEAT_SOURCE_FALLBACK_DEFAULTS.unavailable,
        outdoor: this.config.heat_source_fallback_outdoor ?? HEAT_SOURCE_FALLBACK_DEFAULTS.outdoor,
        power: this.config.heat_source_fallback_power ?? HEAT_SOURCE_FALLBACK_DEFAULTS.power,
        deficit: this.config.heat_source_fallback_deficit ?? HEAT_SOURCE_FALLBACK_DEFAULTS.deficit,
        response:
          this.config.heat_source_fallback_response ?? HEAT_SOURCE_FALLBACK_DEFAULTS.response,
      };
      this._heatPumpPowerWatts = this.config.heat_pump_power_watts ?? 0;
    } else {
      this._devices = [];
      this._selectedTempSensor = "";
      this._selectedHumiditySensor = "";
      this._selectedOccupancySensors = new Set();
      this._selectedWindowSensors = new Set();
      this._windowOpenDelay = 0;
      this._windowCloseDelay = 0;
      this._keepFanOnlyOnWindowOpen = true;
      this._preconditioningEnabled = true;
      this._residualControlEnabled = false;
      this._moldFRsi = 0.8;
      this._coldAlertTemperature = DEFAULT_COLD_ALERT_TEMPERATURE;
      this._coldAlertMinutes = DEFAULT_COLD_ALERT_MINUTES;
      this._climateMode = "auto";
      this._schedules = [];
      this._scheduleSelectorEntity = "";
      this._comfortHeat = 21.0;
      this._comfortCool = 24.0;
      this._ecoHeat = 17.0;
      this._ecoCool = 27.0;
      this._activeProfile = "";
      this._nightModeEnabled = false;
      this._nightStart = "22:00";
      this._nightEnd = "07:00";
      this._nightHeatDelta = -0.5;
      this._nightCoolDelta = 0.5;
      this._nightRampMinutes = 60;
      this._selectedPresencePersons = [];
      this._displayName = "";
      this._selectedCovers = new Set();
      this._coversAutoEnabled = false;
      this._coversDeployThreshold = 1.5;
      this._coversMinPosition = 0;
      this._coversOverrideMinutes = 60;
      this._coverSchedules = [];
      this._coverScheduleSelectorEntity = "";
      this._coversNightClose = false;
      this._coversNightPosition = 0;
      this._coversSnapDeploy = false;
      this._coverOrientations = {};
      this._coversNightCloseElevation = 0;
      this._coversNightCloseOffsetMinutes = 0;
      this._coversOutdoorMinTemp = 10;
      this._coverMinPositions = {};
      this._ignorePresence = false;
      this._pets = ROOM_PET_DEFAULTS;
      this._vacation = { vacation_heat: null, vacation_cool: null };
      this._adaptive = ROOM_ADAPTIVE_DEFAULTS;
      this._isOutdoor = false;
      this._valveProtectionExclude = new Set();
      this._climateControlEnabled = true;
      this._heatSourceOrchestration = false;
      this._heatSourcePrimaryDelta = 1.5;
      this._heatSourceOutdoorThreshold = 5.0;
      this._heatSourceAcMinOutdoor = -15.0;
      this._nativeHeatSource = false;
      this._heatSourceBoilerOutdoorThreshold = 2;
      this._heatSourceHeatPumpOutdoorThreshold = 8;
      this._heatSourceHybridDelta = 1.5;
      this._heatSourceStrategy = "auto";
      this._heatSourceFallbacks = { ...HEAT_SOURCE_FALLBACK_DEFAULTS };
    }
    this._dirty = false;

    // Unconfigured rooms open the device-edit dialog automatically.
    if (
      this._devices.length === 0 &&
      !this._dehumidifier &&
      this._editing === null &&
      !Object.values(this.rooms).some((room) =>
        room.dehumidifier?.served_area_ids.includes(this.area.area_id),
      )
    ) {
      this._editing = "devices";
    }
    this._savedPayload = this.config ? snapshotSettings(this._buildRoomPayload()) : null;
  }

  private _openEdit = (section: EditableSection) => () => {
    this._focusDevice = "";
    this._editing = section;
  };

  /**
   * The schedule dialog opens the editor page: a pending room save (e.g. the just created
   * helper's assignment) goes out first, the page switch unmounts this element.
   */
  private _onOpenScheduleEditor = async (
    e: CustomEvent<{ entityId: string; kind?: "climate" | "cover" }>,
  ) => {
    e.stopPropagation();
    if (this._saveDebounce) {
      clearTimeout(this._saveDebounce);
      this._saveDebounce = undefined;
      await this._doSave();
    }
    // A save already out (the debounce fired) finishes first
    await this._saveQueue;
    // Still unsaved (an earlier save failed, nothing pending): try again now
    if (this._dirty) await this._doSave();
    // A failed save keeps the page and its edit (the dialog shows the error): leaving would
    // unmount it and, e.g., leave a just created helper unassigned
    if (this._dirty) return;
    this._editing = null;
    this.dispatchEvent(
      new CustomEvent("open-schedule-editor", {
        detail: {
          entityId: e.detail.entityId,
          areaId: this.area.area_id,
          kind: e.detail.kind ?? "climate",
        },
        bubbles: true,
        composed: true,
      }),
    );
  };

  /** A schedule card row opens the schedule or the temperatures dialog. */
  private _onScheduleEditClick = (e: CustomEvent<{ part?: ScheduleCardPart } | undefined>) => {
    e.stopPropagation();
    this._focusDevice = "";
    this._editing = e.detail?.part ?? "schedule";
  };

  /** Presence detection applies to this room (on globally, persons to watch, not ignored). */
  private _presenceActive(): boolean {
    return this.presenceEnabled && !this._ignorePresence && this.presencePersons.length > 0;
  }

  /** A section's own row on the view opens its dialog. */
  private _onSectionEditClick = (section: EditableSection) => (e: Event) => {
    e.stopPropagation();
    this._focusDevice = "";
    this._editing = section;
  };

  /** A device row (or "add") on the view opens the devices dialog on that device. */
  private _onDevicesEditClick = (e: CustomEvent<{ entityId?: string }>) => {
    e.stopPropagation();
    this._focusDevice = e.detail?.entityId ?? "";
    this._editing = "devices";
  };

  private _closeEdit = () => {
    this._editing = null;
    this._focusDevice = "";
  };

  /** Expose effective override for hero-status via the override sub-component. */
  private _getEffectiveOverride(): {
    active: boolean;
    type: import("../types").OverrideType | null;
    heat: number | null;
    cool: number | null;
    until: number | null;
  } {
    const overrideEl = this.shadowRoot?.querySelector(
      "rs-override-section",
    ) as RsOverrideSection | null;
    if (overrideEl) {
      return overrideEl.getEffectiveOverride();
    }
    // Fallback before sub-component mounts
    const live = this.config?.live;
    if (live?.override_active && live.override_type) {
      return {
        active: true,
        type: live.override_type,
        heat: live.override_heat,
        cool: live.override_cool,
        until: live.override_until,
      };
    }
    return { active: false, type: null, heat: null, cool: null, until: null };
  }

  /** Sections this room has now; an address naming another one shows the room. */
  private _sections(): { id: RoomSection; icon: string; secondary: string }[] {
    const l = this.hass.language;
    if (this._isOutdoor) return [];
    return [
      {
        id: "control",
        icon: "mdi:tune",
        secondary: [
          localize(this._climateControlEnabled ? "room.control_on" : "room.control_off", l),
          localize(`mode.${this._climateMode}`, l),
        ].join(" · "),
      },
    ];
  }

  private _openSection(section: RoomSection | "") {
    this.dispatchEvent(
      new CustomEvent("section-changed", { detail: { section }, bubbles: true, composed: true }),
    );
  }

  private _renderSectionList(sections: ReturnType<RsRoomDetail["_sections"]>) {
    if (!sections.length) return nothing;
    const l = this.hass.language;
    return html`<rs-list-card .heading=${localize("room.configure", l)}>
      ${sections.map(
        (s) =>
          html`<rs-list-row
            clickable
            chevron
            single-line
            .icon=${s.icon}
            .heading=${localize(ROOM_SECTIONS[s.id], l)}
            .secondary=${s.secondary}
            .selected=${s.id === this.section}
            @row-click=${() => this._openSection(s.id)}
          ></rs-list-row>`,
      )}
    </rs-list-card>`;
  }

  private _renderSection(section: RoomSection) {
    switch (section) {
      case "control":
        return html`${this._renderControlCard()}
        ${this.config && this._devices.length ? this._renderHeatChoice() : nothing}`;
    }
  }

  /** The room's temporary choice of heat source. */
  private _renderHeatChoice() {
    const l = this.hass.language;
    return html`<rs-list-card .heading=${localize("heat_choice.room_title", l)}>
      <div class="choice">
        <rs-heat-source-choice
          .hass=${this.hass}
          .areaId=${this.area.area_id}
          .choice=${this.config!.heat_source_choice}
          .defaultMinutes=${this.heatSourceChoiceMinutes}
        ></rs-heat-source-choice>
        ${this._renderStrategyStatus(l)}
      </div>
    </rs-list-card>`;
  }

  render() {
    if (!this.area) return nothing;
    const l = this.hass.language;
    const outdoor = this._isOutdoor;
    const sections = this._sections();
    const current = sections.find((s) => s.id === this.section)?.id;

    if (current) {
      // A save error stays in sight on the page that made the change
      const body = html`<div class="section col" tabindex="-1">
        ${this._error ? html`<div class="error" role="alert">${this._error}</div>` : nothing}
        ${this._renderSection(current)}
      </div>`;
      return html`${this.wide
        ? html`<rs-master-detail masterWidth="320px">
            <div slot="master">${this._renderSectionList(sections)}</div>
            <div slot="detail">${body}</div>
          </rs-master-detail>`
        : body}
      ${this._renderEditDialog()}`;
    }

    return html`
      <div class="layout" tabindex="-1">
        <div class="col left">
          <rs-room-hero
            .hass=${this.hass}
            .area=${this.area}
            .config=${this.config}
            .isOutdoor=${outdoor}
            .overrideInfo=${this._override ?? this._getEffectiveOverride()}
            .climateControlActive=${this.climateControlActive && this._climateControlEnabled}
            .controlMode=${this.controlMode}
            .vacationActive=${this.vacationActive}
            .vacationUntil=${this.vacationUntil}
            .outdoorTemp=${this.outdoorTemp}
            @display-name-changed=${this._onDisplayNameChanged}
          >
            ${this.config && !outdoor
              ? html`<rs-override-section
                  slot="control"
                  .hass=${this.hass}
                  .config=${this.config}
                  .climateMode=${this._climateMode}
                  .comfortHeat=${this._comfortHeat}
                  .comfortCool=${this._comfortCool}
                  .ecoHeat=${this._ecoHeat}
                  .ecoCool=${this._ecoCool}
                  .language=${l}
                  .disabled=${!(this.climateControlActive && this._climateControlEnabled)}
                  @override-state=${this._onOverrideState}
                ></rs-override-section>`
              : nothing}
          </rs-room-hero>
        </div>
        <div class="col right">
          ${this._renderSectionList(sections)} ${outdoor ? nothing : this._renderSectionCards()}
          <rs-list-card .heading=${localize("room.section.area", l)}>
            <rs-list-row
              switch
              wrap
              icon="mdi:tree-outline"
              .heading=${localize("room.outdoor_toggle", l)}
              .secondary=${localize("room.outdoor_hint", l)}
              .checked=${this._isOutdoor}
              @toggle-changed=${this._onOutdoorToggle}
            ></rs-list-row>
          </rs-list-card>
          ${!outdoor && this.config
            ? html`<rs-room-insights
                .hass=${this.hass}
                .readiness=${this.config.readiness}
                .decisionReasons=${this.config.live?.decision_reasons ?? []}
                .comfortScore=${this.config.live?.comfort_score}
                .deviceChain=${this.config.live?.device_chain ?? []}
              ></rs-room-insights>`
            : nothing}
          ${this._error ? html`<div class="error" role="alert">${this._error}</div>` : nothing}
        </div>
      </div>
      ${this._renderEditDialog()}
    `;
  }

  private _onOverrideState(e: CustomEvent<EffectiveOverride>) {
    this._override = e.detail;
  }

  /** Climate control switch and climate mode (upstream's control card, the fork's handlers). */
  private _renderControlCard() {
    const l = this.hass.language;
    const modes: { value: ClimateMode; key: TranslationKey; icon: string; desc: TranslationKey }[] =
      [
        { value: "auto", key: "mode.auto", icon: "mdi:autorenew", desc: "mode.auto_desc" },
        {
          value: "heat_only",
          key: "mode.heat_only",
          icon: "mdi:fire",
          desc: "mode.heat_only_desc",
        },
        {
          value: "cool_only",
          key: "mode.cool_only",
          icon: "mdi:snowflake",
          desc: "mode.cool_only_desc",
        },
      ];
    const current = modes.find((m) => m.value === this._climateMode) ?? modes[0];
    const secondary = !this.climateControlActive
      ? localize("card.control_off_global", l)
      : localize(this._climateControlEnabled ? "detail.control.on" : "detail.control.off", l);
    return html`<rs-list-card>
      <rs-list-row
        switch
        icon="mdi:power"
        .iconColor=${this._climateControlEnabled && this.climateControlActive
          ? "var(--primary-color)"
          : ""}
        .heading=${localize("room.climate_control_toggle", l)}
        .secondary=${secondary}
        .checked=${this._climateControlEnabled}
        @toggle-changed=${this._onClimateControlToggle}
      ></rs-list-row>
      <div class="mode">
        <div class="mode-label">${localize("room.section.climate_mode", l)}</div>
        <rs-segmented
          .label=${localize("room.section.climate_mode", l)}
          .options=${modes.map((m) => ({
            value: m.value,
            label: localize(m.key, l),
            icon: m.icon,
          }))}
          .value=${this._climateMode}
          @value-changed=${(e: CustomEvent<{ value: ClimateMode }>) =>
            this._onModeChanged(
              new CustomEvent("mode-changed", { detail: { mode: e.detail.value } }),
            )}
        ></rs-segmented>
        <div class="mode-desc">${localize(current.desc, l)}</div>
      </div>
    </rs-list-card>`;
  }

  /** An edit button in a section card's header, opening the section's edit dialog. */
  private _editButton(section: EditableSection) {
    return html`<rs-icon-button
      slot="header-end"
      icon="mdi:pencil"
      .label=${localize("common.edit", this.hass.language)}
      @click=${this._openEdit(section)}
    ></rs-icon-button>`;
  }

  private _renderSectionCards() {
    const l = this.hass.language;
    const live = this.config?.live;
    return html`
      <rs-list-card .heading=${localize("room.section.schedule", l)}>
        ${this._editButton("schedule")}
        <rs-schedule-settings
          .hass=${this.hass}
          .schedules=${this._schedules}
          .scheduleSelectorEntity=${this._scheduleSelectorEntity}
          .activeScheduleIndex=${live?.active_schedule_index ?? -1}
          .comfortHeat=${this._comfortHeat}
          .comfortCool=${this._comfortCool}
          .ecoHeat=${this._ecoHeat}
          .ecoCool=${this._ecoCool}
          .climateMode=${this._climateMode}
          .scheduleTempWarnings=${live?.schedule_temp_warnings ?? []}
          .scheduleOffAction=${this.scheduleOffAction}
          .presenceAwayAction=${this.presenceAwayAction}
          .presenceActive=${this._presenceActive()}
          .rooms=${this.rooms}
          .roomId=${this.area.area_id}
          .editing=${false}
          @edit-click=${this._onScheduleEditClick}
        ></rs-schedule-settings>
      </rs-list-card>

      <rs-list-card .heading=${localize("room.section.comfort", l)}>
        <div class="fork-section">
          <rs-comfort-section
            .hass=${this.hass}
            .activeProfile=${this._activeProfile}
            .profileTargets=${this.config?.profile_targets ?? {}}
            .climateMode=${this._climateMode}
            .nightModeEnabled=${this._nightModeEnabled}
            .nightStart=${this._nightStart}
            .nightEnd=${this._nightEnd}
            .nightHeatDelta=${this._nightHeatDelta}
            .nightCoolDelta=${this._nightCoolDelta}
            .nightRampMinutes=${this._nightRampMinutes}
            @setting-changed=${this._onComfortSettingChanged}
          ></rs-comfort-section>
          <rs-adaptive-comfort-section
            .hass=${this.hass}
            .settings=${this._adaptive}
            .estimate=${live?.adaptive_comfort ?? null}
            .currentTemp=${live?.current_temp ?? null}
            @adaptive-changed=${this._onAdaptiveChanged}
          ></rs-adaptive-comfort-section>
        </div>
      </rs-list-card>

      <rs-list-card .heading=${localize("room.section.devices", l)}>
        ${this._editButton("devices")}
        <rs-device-section
          .hass=${this.hass}
          .area=${this.area}
          .editing=${false}
          .devices=${this._devices}
          .selectedTempSensor=${this._selectedTempSensor}
          .valveProtectionExclude=${this._valveProtectionExclude}
          .valveProtectionEnabled=${this.valveProtectionEnabled}
          @edit-click=${this._onDevicesEditClick}
        ></rs-device-section>
      </rs-list-card>

      <rs-list-card .heading=${localize("dehumidifier.title", l)}>
        ${this._editButton("dehumidifier")}
        <div class="fork-section">${this._renderDehumidifier(false)}</div>
      </rs-list-card>

      <rs-list-card .heading=${localize("room.section.sensors", l)}>
        ${this._editButton("sensors")}
        <rs-sensor-section
          .hass=${this.hass}
          .area=${this.area}
          .editing=${false}
          .temperatureSensor=${this._selectedTempSensor}
          .humiditySensor=${this._selectedHumiditySensor}
          .occupancySensors=${this._selectedOccupancySensors}
          .windowSensors=${this._selectedWindowSensors}
          .windowOpenDelay=${this._windowOpenDelay}
          .windowCloseDelay=${this._windowCloseDelay}
          .keepFanOnlyOnWindowOpen=${this._keepFanOnlyOnWindowOpen}
          .moldFRsi=${this._moldFRsi}
          .coldAlertTemperature=${this._coldAlertTemperature}
          .coldAlertMinutes=${this._coldAlertMinutes}
          .co2Sensor=${this._airQuality.co2_sensor}
          .co2Threshold=${this._airQuality.co2_threshold}
          .vocSensor=${this._airQuality.voc_sensor}
          .vocThreshold=${this._airQuality.voc_threshold}
          .ventilationEntity=${this._airQuality.ventilation_entity}
          .live=${live}
          .outdoor=${!!this.config?.is_outdoor}
          .heatingSystemType=${resolveHeatingSystemType(this._devices)}
          .language=${l}
          @edit-click=${this._onSectionEditClick("sensors")}
        ></rs-sensor-section>
      </rs-list-card>

      <rs-list-card .heading=${localize("room.section.presence", l)}>
        <rs-presence-section
          .hass=${this.hass}
          .presenceEnabled=${this.presenceEnabled}
          .presencePersons=${this.presencePersons}
          .selectedPresencePersons=${this._selectedPresencePersons}
          .ignorePresence=${this._ignorePresence}
          .awayAction=${this.presenceAwayAction}
          .editing=${false}
          .language=${l}
          @edit-click=${this._openEdit("presence")}
          @open-settings=${this._onOpenPresenceSettings}
        ></rs-presence-section>
        <rs-pet-section
          .hass=${this.hass}
          .pets=${this._pets}
          .house=${this._isOutdoor ? null : this.petComfort}
          .ignorePresence=${this._ignorePresence}
          .editing=${false}
          .language=${l}
          @edit-click=${this._openEdit("presence")}
        ></rs-pet-section>
        <rs-vacation-section
          .hass=${this.hass}
          .vacation=${this._vacation}
          .house=${this._isOutdoor ? null : this.vacationDefaults}
          .editing=${false}
          .language=${l}
          @edit-click=${this._openEdit("presence")}
        ></rs-vacation-section>
      </rs-list-card>

      <rs-list-card .heading=${localize("room.section.covers", l)}>
        <rs-covers-section
          .hass=${this.hass}
          .rooms=${this.rooms}
          .area=${this.area}
          .editing=${false}
          .selectedCovers=${this._selectedCovers}
          .autoEnabled=${this._coversAutoEnabled}
          .forcedReason=${live?.cover_forced_reason ?? ""}
          .coverReason=${live?.cover_reason ?? ""}
          .autoPaused=${this._optimisticCoverResume ? false : (live?.cover_auto_paused ?? false)}
          .overrideUntil=${live?.cover_override_until ?? null}
          .coverOrientations=${this._coverOrientations}
          .coverMinPositions=${this._coverMinPositions}
          @edit-click=${this._openEdit("covers")}
          @cover-resume-auto=${this._onCoverResumeAuto}
        ></rs-covers-section>
      </rs-list-card>

      ${this._selectedTempSensor && this._devices.some((d) => d.type === "ac")
        ? html`<rs-list-card .heading=${localize("room.section.heat_source", l)}>
            ${this._editButton("heatSource")}
            <rs-heat-source-section
              .hass=${this.hass}
              .editing=${false}
              .hasAc=${true}
              .hasTrv=${this._devices.some((d) => d.type === "trv")}
              .heatPumpPower=${this._heatPumpPowerWatts}
              .powerBudgetEstimates=${live?.power_budget_estimates}
              .enabled=${this._heatSourceOrchestration}
              .primaryDelta=${this._heatSourcePrimaryDelta}
              .outdoorThreshold=${this._heatSourceOutdoorThreshold}
              .acMinOutdoor=${this._heatSourceAcMinOutdoor}
              .native=${this._nativeHeatSource}
              .boilerOutdoorThreshold=${this._heatSourceBoilerOutdoorThreshold}
              .heatPumpOutdoorThreshold=${this._heatSourceHeatPumpOutdoorThreshold}
              .hybridDelta=${this._heatSourceHybridDelta}
              .capacityPriority=${this._capacityPriority}
              .capacityPriorityEntity=${this._capacityPriorityEntity}
              .outdoorTemp=${this.outdoorTemp}
              .climateMode=${this._climateMode}
              @edit-click=${this._onSectionEditClick("heatSource")}
            ></rs-heat-source-section>
          </rs-list-card>`
        : nothing}
    `;
  }

  private _renderEditDialog() {
    if (this._editing === null) return nothing;
    const lang = this.hass.language;

    switch (this._editing) {
      case "schedule":
        return html`<rs-edit-dialog
          open
          icon="mdi:calendar"
          .heading=${localize("room.section.schedule", lang)}
          hasInfo
          @rs-dialog-closed=${this._closeEdit}
        >
          ${this._error ? html`<div class="error" role="alert">${this._error}</div>` : nothing}
          <div slot="info">
            <p><strong>${localize("schedule.help_temps_title", lang)}</strong></p>
            <p>${localize("schedule.help_temps", lang)}</p>
            <ol style="margin: 4px 0 0 0; padding-left: 20px; line-height: 1.8">
              <li>${unsafeHTML(localize("schedule.help_temps_1", lang))}</li>
              <li>${unsafeHTML(localize("schedule.help_temps_2", lang))}</li>
              <li>${unsafeHTML(localize("schedule.help_temps_3", lang))}</li>
              <li>${unsafeHTML(localize("schedule.help_temps_4", lang))}</li>
            </ol>
            <p style="margin-top: 12px">
              <strong>${localize("schedule.help_block_title", lang)}</strong>
            </p>
            <p>${unsafeHTML(localize("schedule.help_block", lang))}</p>
            <div class="yaml-block">
              ${unsafeHTML(
                '<span class="yaml-key">schedule</span>:\n' +
                  '  <span class="yaml-key">living_room_heating</span>:\n' +
                  '    <span class="yaml-key">name</span>: <span class="yaml-value">Living Room Heating</span>\n' +
                  '    <span class="yaml-key">monday</span>:\n' +
                  '      - <span class="yaml-key">from</span>: <span class="yaml-value">"06:00:00"</span>\n' +
                  '        <span class="yaml-key">to</span>: <span class="yaml-value">"08:00:00"</span>\n' +
                  '        <span class="yaml-key">data</span>:\n' +
                  '          <span class="yaml-key">temperature</span>: <span class="yaml-value">23</span>\n' +
                  '      - <span class="yaml-key">from</span>: <span class="yaml-value">"17:00:00"</span>\n' +
                  '        <span class="yaml-key">to</span>: <span class="yaml-value">"22:00:00"</span>\n' +
                  '        <span class="yaml-key">data</span>:\n' +
                  '          <span class="yaml-key">temperature</span>: <span class="yaml-value">21.5</span>',
              )}
            </div>
            <p style="margin-top: 8px">${unsafeHTML(localize("schedule.help_block_note", lang))}</p>
            <p style="margin-top: 12px">
              <strong>${localize("schedule.help_split_title", lang)}</strong>
            </p>
            <p>${unsafeHTML(localize("schedule.help_split", lang))}</p>
            <div class="yaml-block">
              ${unsafeHTML(
                '- <span class="yaml-key">from</span>: <span class="yaml-value">"06:00:00"</span>\n' +
                  '  <span class="yaml-key">to</span>: <span class="yaml-value">"08:00:00"</span>\n' +
                  '  <span class="yaml-key">data</span>:\n' +
                  '    <span class="yaml-key">heat_temperature</span>: <span class="yaml-value">21</span>\n' +
                  '    <span class="yaml-key">cool_temperature</span>: <span class="yaml-value">24</span>',
              )}
            </div>
            <p style="margin-top: 8px">${unsafeHTML(localize("schedule.help_split_note", lang))}</p>
            <p style="margin-top: 12px">
              <strong>${localize("schedule.help_multi_title", lang)}</strong>
            </p>
            <p>${unsafeHTML(localize("schedule.help_multi", lang))}</p>
          </div>
          <rs-schedule-settings
            .hass=${this.hass}
            .schedules=${this._schedules}
            .scheduleSelectorEntity=${this._scheduleSelectorEntity}
            .activeScheduleIndex=${this.config?.live?.active_schedule_index ?? -1}
            .comfortHeat=${this._comfortHeat}
            .comfortCool=${this._comfortCool}
            .ecoHeat=${this._ecoHeat}
            .ecoCool=${this._ecoCool}
            .climateMode=${this._climateMode}
            .scheduleTempWarnings=${this.config?.live?.schedule_temp_warnings ?? []}
            .scheduleOffAction=${this.scheduleOffAction}
            .rooms=${this.rooms}
            .roomId=${this.area.area_id}
            .roomName=${this._displayName || this.area.name}
            .editing=${true}
            @schedules-changed=${this._onSchedulesChanged}
            @schedule-selector-changed=${this._onScheduleSelectorChanged}
            @open-schedule-editor=${this._onOpenScheduleEditor}
          ></rs-schedule-settings>
          <rs-toggle-row
            .label=${localize("schedule.preconditioning_toggle", lang)}
            .hint=${localize("schedule.preconditioning_hint", lang)}
            .checked=${this._preconditioningEnabled}
            @toggle-changed=${this._onPreconditioningToggle}
          ></rs-toggle-row>
          ${resolveHeatingSystemType(this._devices) === "radiator"
            ? html`<rs-toggle-row
                .label=${localize("schedule.residual_control_toggle", lang)}
                .hint=${localize("schedule.residual_control_hint", lang)}
                .checked=${this._residualControlEnabled}
                @toggle-changed=${this._onResidualControlToggle}
              ></rs-toggle-row>`
            : nothing}
        </rs-edit-dialog>`;
      case "temperatures":
        return html`<rs-edit-dialog
          open
          icon="mdi:thermometer"
          .heading=${localize("detail.schedule.dialog_temps", lang)}
          hasInfo
          @rs-dialog-closed=${this._closeEdit}
        >
          ${temperaturesHelp(lang)}
          <rs-target-temps
            .hass=${this.hass}
            .comfortHeat=${this._comfortHeat}
            .comfortCool=${this._comfortCool}
            .ecoHeat=${this._ecoHeat}
            .ecoCool=${this._ecoCool}
            .climateMode=${this._climateMode}
            @comfort-heat-changed=${this._onComfortHeatChanged}
            @comfort-cool-changed=${this._onComfortCoolChanged}
            @eco-heat-changed=${this._onEcoHeatChanged}
            @eco-cool-changed=${this._onEcoCoolChanged}
          ></rs-target-temps>
        </rs-edit-dialog>`;
      case "dehumidifier":
        return html`<rs-edit-dialog
          open
          icon="mdi:air-humidifier"
          .heading=${localize("dehumidifier.title", lang)}
          @rs-dialog-closed=${this._closeEdit}
        >
          ${this._renderDehumidifier(true)}
        </rs-edit-dialog>`;
      case "devices":
        return html`<rs-edit-dialog
          open
          icon="mdi:power-plug"
          .heading=${localize("room.section.devices", lang)}
          hasInfo
          @rs-dialog-closed=${this._closeEdit}
        >
          <div slot="info">
            <b>${localize("devices.info.types_title", lang)}</b><br />
            ${localize("devices.info.types_body", lang)}
            <br /><br />
            <b>${localize("devices.info.control_title", lang)}</b><br />
            ${localize("devices.info.control_body", lang)}
            <br /><br />
            <b>${localize("devices.info.modes_title", lang)}</b><br />
            ${localize("devices.info.modes_body", lang)}
            <br /><br />
            <b>${localize("devices.info.heat_source_title", lang)}</b><br />
            ${localize("devices.info.heat_source_body", lang)}
            <br />
            <a class="helper-link" href=${CONTROL_DOCS_URL} target="_blank" rel="noreferrer">
              ${localize("common.learn_more", lang)}
            </a>
          </div>
          <rs-device-section
            .hass=${this.hass}
            .area=${this.area}
            .editing=${true}
            .devices=${this._devices}
            .selectedTempSensor=${this._selectedTempSensor}
            .valveProtectionExclude=${this._valveProtectionExclude}
            .valveProtectionEnabled=${this.valveProtectionEnabled}
            .boilerEntity=${this.boilerEntity}
            .bypassEntities=${this.bypassEntities}
            .focusEntity=${this._focusDevice}
            @device-changed=${this._onDeviceChanged}
            @valve-protection-exclude-toggle=${this._onValveProtectionExcludeToggle}
          ></rs-device-section>
        </rs-edit-dialog>`;
      case "sensors":
        return html`<rs-edit-dialog
          open
          icon="mdi:thermometer"
          .heading=${localize("room.section.sensors", lang)}
          @rs-dialog-closed=${this._closeEdit}
        >
          <rs-sensor-section
            .hass=${this.hass}
            .area=${this.area}
            .editing=${true}
            .temperatureSensor=${this._selectedTempSensor}
            .humiditySensor=${this._selectedHumiditySensor}
            .occupancySensors=${this._selectedOccupancySensors}
            .windowSensors=${this._selectedWindowSensors}
            .windowOpenDelay=${this._windowOpenDelay}
            .windowCloseDelay=${this._windowCloseDelay}
            .keepFanOnlyOnWindowOpen=${this._keepFanOnlyOnWindowOpen}
            .moldFRsi=${this._moldFRsi}
            .coldAlertTemperature=${this._coldAlertTemperature}
            .coldAlertMinutes=${this._coldAlertMinutes}
            .co2Sensor=${this._airQuality.co2_sensor}
            .co2Threshold=${this._airQuality.co2_threshold}
            .vocSensor=${this._airQuality.voc_sensor}
            .vocThreshold=${this._airQuality.voc_threshold}
            .ventilationEntity=${this._airQuality.ventilation_entity}
            .live=${this.config?.live}
            .outdoor=${!!this.config?.is_outdoor}
            .heatingSystemType=${resolveHeatingSystemType(this._devices)}
            .language=${this.hass.language}
            @sensor-changed=${this._onSensorChanged}
          ></rs-sensor-section>
        </rs-edit-dialog>`;
      case "presence":
        return html`<rs-edit-dialog
          open
          icon="mdi:home-account"
          .heading=${localize("room.section.presence", lang)}
          hasInfo
          @rs-dialog-closed=${this._closeEdit}
        >
          <div slot="info">
            <b>${localize("presence.room_help_header", lang)}</b><br />
            ${localize("presence.room_help_body", lang)}
            <br /><br />
            <b>${localize("presence.help_ignore_title", lang)}</b><br />
            ${localize("presence.help_ignore_body", lang)}
          </div>
          <rs-presence-section
            .hass=${this.hass}
            .presenceEnabled=${this.presenceEnabled}
            .presencePersons=${this.presencePersons}
            .selectedPresencePersons=${this._selectedPresencePersons}
            .ignorePresence=${this._ignorePresence}
            .awayAction=${this.presenceAwayAction}
            .editing=${true}
            .language=${this.hass.language}
            @presence-persons-changed=${this._onPresencePersonsChanged}
            @ignore-presence-changed=${this._onIgnorePresenceChanged}
            @open-settings=${this._onOpenPresenceSettings}
          ></rs-presence-section>
          <rs-pet-section
            .hass=${this.hass}
            .pets=${this._pets}
            .house=${this._isOutdoor ? null : this.petComfort}
            .ignorePresence=${this._ignorePresence}
            .editing=${true}
            .language=${this.hass.language}
            @pets-changed=${this._onPetsChanged}
          ></rs-pet-section>
          <rs-vacation-section
            .hass=${this.hass}
            .vacation=${this._vacation}
            .house=${this._isOutdoor ? null : this.vacationDefaults}
            .editing=${true}
            .language=${this.hass.language}
            @vacation-changed=${this._onVacationChanged}
          ></rs-vacation-section>
        </rs-edit-dialog>`;
      case "covers":
        return html`<rs-edit-dialog
          open
          icon="mdi:blinds-horizontal"
          .heading=${localize("room.section.covers", lang)}
          hasInfo
          @rs-dialog-closed=${this._closeEdit}
        >
          ${this._error ? html`<div class="error" role="alert">${this._error}</div>` : nothing}
          <div slot="info">
            <b>${localize("covers.info.selection_title", lang)}</b><br />
            ${localize("covers.info.selection_body", lang)}
            <br /><br />
            <b>${localize("covers.info.schedule_title", lang)}</b><br />
            ${localize("covers.info.schedule_body", lang)}
            <div class="yaml-block">
              ${unsafeHTML(
                '<span class="yaml-key">schedule</span>:\n' +
                  '  <span class="yaml-key">cover_evening</span>:\n' +
                  '    <span class="yaml-key">name</span>: <span class="yaml-value">Cover Evening</span>\n' +
                  '    <span class="yaml-key">monday</span>:\n' +
                  '      - <span class="yaml-key">from</span>: <span class="yaml-value">"20:00:00"</span>\n' +
                  '        <span class="yaml-key">to</span>: <span class="yaml-value">"06:00:00"</span>\n' +
                  '        <span class="yaml-key">data</span>:\n' +
                  '          <span class="yaml-key">position</span>: <span class="yaml-value">10</span>',
              )}
            </div>
            <b>${localize("covers.info.solar_title", lang)}</b><br />
            ${localize("covers.info.solar_body", lang)}
            <br /><br />
            <b>${localize("covers.info.night_title", lang)}</b><br />
            ${localize("covers.info.night_body", lang)}
            <br /><br />
            <b>${localize("covers.info.override_title", lang)}</b><br />
            ${localize("covers.info.override_body", lang)}
            <br /><br />
            <b>${localize("covers.info.priority_title", lang)}</b><br />
            ${localize("covers.info.priority_body", lang)}
            <br /><br />
            <b>${localize("covers.info.entities_title", lang)}</b><br />
            ${localize("covers.info.entities_body", lang)}
          </div>
          <rs-covers-section
            @open-schedule-editor=${this._onOpenScheduleEditor}
            .hass=${this.hass}
            .area=${this.area}
            .editing=${true}
            .selectedCovers=${this._selectedCovers}
            .autoEnabled=${this._coversAutoEnabled}
            .deployThreshold=${this._coversDeployThreshold}
            .minPosition=${this._coversMinPosition}
            .overrideMinutes=${this._coversOverrideMinutes}
            .coverSchedules=${this._coverSchedules}
            .coverScheduleSelectorEntity=${this._coverScheduleSelectorEntity}
            .activeCoverScheduleIndex=${this.config?.live?.active_cover_schedule_index ?? -1}
            .nightClose=${this._coversNightClose}
            .nightPosition=${this._coversNightPosition}
            .snapDeploy=${this._coversSnapDeploy}
            .forcedReason=${this.config?.live?.cover_forced_reason ?? ""}
            .autoPaused=${this._optimisticCoverResume
              ? false
              : (this.config?.live?.cover_auto_paused ?? false)}
            .overrideUntil=${this.config?.live?.cover_override_until ?? null}
            .coverOrientations=${this._coverOrientations}
            .nightCloseElevation=${this._coversNightCloseElevation}
            .nightCloseOffsetMinutes=${this._coversNightCloseOffsetMinutes}
            .outdoorMinTemp=${this._coversOutdoorMinTemp}
            .coverMinPositions=${this._coverMinPositions}
            @covers-toggle=${this._onCoversToggle}
            @setting-changed=${this._onCoverSettingChanged}
            @cover-resume-auto=${this._onCoverResumeAuto}
          ></rs-covers-section>
        </rs-edit-dialog>`;
      case "heatSource":
        return html`<rs-edit-dialog
          open
          icon="mdi:swap-horizontal"
          .heading=${localize("room.section.heat_source", lang)}
          @rs-dialog-closed=${this._closeEdit}
        >
          <rs-heat-source-section
            .hass=${this.hass}
            .editing=${true}
            .hasAc=${this._devices.some((d) => d.type === "ac")}
            .hasTrv=${this._devices.some((d) => d.type === "trv")}
            .enabled=${this._heatSourceOrchestration}
            .primaryDelta=${this._heatSourcePrimaryDelta}
            .outdoorThreshold=${this._heatSourceOutdoorThreshold}
            .acMinOutdoor=${this._heatSourceAcMinOutdoor}
            .boilerOutdoorThreshold=${this._heatSourceBoilerOutdoorThreshold}
            .heatPumpOutdoorThreshold=${this._heatSourceHeatPumpOutdoorThreshold}
            .hybridDelta=${this._heatSourceHybridDelta}
            .strategy=${this._heatSourceStrategy}
            .fallbacks=${this._heatSourceFallbacks}
            .capacityPriority=${this._capacityPriority}
            .capacityPriorityEntity=${this._capacityPriorityEntity}
            .native=${this._nativeHeatSource}
            .heatPumpPower=${this._heatPumpPowerWatts}
            .powerBudgetEstimates=${this.config?.live?.power_budget_estimates}
            .outdoorTemp=${this.outdoorTemp}
            .climateMode=${this._climateMode}
            @setting-changed=${this._onHeatSourceSettingChanged}
          ></rs-heat-source-section>
        </rs-edit-dialog>`;
    }
  }

  // ---- Child event handlers ----

  private _onModeChanged(e: CustomEvent<{ mode: ClimateMode }>) {
    this._climateMode = e.detail.mode;
    this._autoSave();
  }

  private _onSchedulesChanged(e: CustomEvent<{ value: ScheduleEntry[] }>) {
    this._schedules = e.detail.value;
    this._autoSave();
  }

  private _onScheduleSelectorChanged(e: CustomEvent<{ value: string }>) {
    this._scheduleSelectorEntity = e.detail.value;
    this._autoSave();
  }

  private _onComfortHeatChanged(e: CustomEvent<{ value: number }>) {
    this._comfortHeat = e.detail.value;
    if (this._comfortCool < this._comfortHeat) this._comfortCool = this._comfortHeat;
    this._autoSave();
  }

  private _onComfortCoolChanged(e: CustomEvent<{ value: number }>) {
    this._comfortCool = e.detail.value;
    if (this._comfortHeat > this._comfortCool) this._comfortHeat = this._comfortCool;
    this._autoSave();
  }

  private _onEcoHeatChanged(e: CustomEvent<{ value: number }>) {
    this._ecoHeat = e.detail.value;
    if (this._ecoCool < this._ecoHeat) this._ecoCool = this._ecoHeat;
    this._autoSave();
  }

  private _onEcoCoolChanged(e: CustomEvent<{ value: number }>) {
    this._ecoCool = e.detail.value;
    if (this._ecoHeat > this._ecoCool) this._ecoHeat = this._ecoCool;
    this._autoSave();
  }

  private _renderDehumidifier(editing: boolean) {
    return html`<rs-dehumidifier-section
      .hass=${this.hass}
      .areaId=${this.area.area_id}
      .rooms=${this.rooms}
      .config=${this._dehumidifier}
      .live=${this.config?.live?.dehumidifier}
      .humidity=${this._humidity}
      .currentHumidity=${this.config?.live?.current_humidity ?? null}
      .climateControlActive=${this.climateControlActive}
      .roomControlEnabled=${this._climateControlEnabled}
      .editing=${editing}
      @dehumidifier-changed=${(e: CustomEvent<DehumidifierConfig | null>) => {
        this._dehumidifier = e.detail;
        this._autoSave();
      }}
      @humidity-changed=${(e: CustomEvent<Partial<HumiditySettings>>) => {
        this._humidity = { ...this._humidity, ...e.detail };
        this._autoSave();
      }}
    ></rs-dehumidifier-section>`;
  }

  private _onDeviceChanged(e: CustomEvent<{ devices: DeviceConfig[] }>) {
    const oldDeviceIds = new Set(this._devices.map((d) => d.entity_id));
    this._devices = e.detail.devices;
    const newDeviceIds = new Set(this._devices.map((d) => d.entity_id));

    // Clean up valve protection exclude list for removed devices
    for (const eid of oldDeviceIds) {
      if (!newDeviceIds.has(eid) && this._valveProtectionExclude.has(eid)) {
        const nextExclude = new Set(this._valveProtectionExclude);
        nextExclude.delete(eid);
        this._valveProtectionExclude = nextExclude;
      }
    }

    // Moving to non-TRV: remove from valve protection exclude list
    for (const d of this._devices) {
      if (d.type !== "trv" && this._valveProtectionExclude.has(d.entity_id)) {
        const nextExclude = new Set(this._valveProtectionExclude);
        nextExclude.delete(d.entity_id);
        this._valveProtectionExclude = nextExclude;
      }
    }

    this._autoSave();
  }

  private _onSensorChanged(
    e: CustomEvent<{ key: string; value: string | string[] | number | boolean | null }>,
  ) {
    const { key, value } = e.detail;
    if (key in this._airQuality) {
      // The folded air-quality fields (VOC threshold may be null: not judged)
      this._airQuality = { ...this._airQuality, [key as keyof AirQualityConfig]: value };
    } else if (key === "temperature_sensor") {
      this._selectedTempSensor = value as string;
    } else if (key === "humidity_sensor") {
      this._selectedHumiditySensor = value as string;
    } else if (key === "occupancy_sensors") {
      this._selectedOccupancySensors = new Set(value as string[]);
    } else if (key === "window_sensors") {
      this._selectedWindowSensors = new Set(value as string[]);
    } else if (key === "window_open_delay") {
      this._windowOpenDelay = value as number;
    } else if (key === "window_close_delay") {
      this._windowCloseDelay = value as number;
    } else if (key === "keep_fan_only_on_window_open") {
      this._keepFanOnlyOnWindowOpen = value as boolean;
    } else if (key === "mold_f_rsi") {
      this._moldFRsi = value as number;
    } else if (key === "cold_alert_temperature") {
      this._coldAlertTemperature = value as number;
    } else if (key === "cold_alert_minutes") {
      this._coldAlertMinutes = value as number;
    }
    this._autoSave();
  }

  private _onValveProtectionExcludeToggle(e: CustomEvent<{ entityId: string; excluded: boolean }>) {
    const { entityId, excluded } = e.detail;
    const next = new Set(this._valveProtectionExclude);
    if (excluded) {
      next.add(entityId);
    } else {
      next.delete(entityId);
    }
    this._valveProtectionExclude = next;
    this._autoSave();
  }

  private _onPresencePersonsChanged(e: CustomEvent<string[]>) {
    this._selectedPresencePersons = e.detail;
    this._autoSave();
  }

  private _onAdaptiveChanged(e: CustomEvent<RoomAdaptiveSettings>) {
    this._adaptive = e.detail;
    this._autoSave();
  }

  private _onPetsChanged(e: CustomEvent<RoomPetSettings>) {
    this._pets = e.detail;
    this._autoSave();
  }

  private _onVacationChanged(e: CustomEvent<RoomVacation>) {
    this._vacation = e.detail;
    this._autoSave();
  }

  private _onIgnorePresenceChanged(e: CustomEvent<boolean>) {
    this._ignorePresence = e.detail;
    this._autoSave();
  }

  private _onComfortSettingChanged(
    e: CustomEvent<{ key: string; value: string | number | boolean }>,
  ) {
    const { key, value } = e.detail;
    e.stopPropagation();
    if (key === "active_profile") this._activeProfile = value as string;
    else if (key === "night_mode_enabled") this._nightModeEnabled = value as boolean;
    else if (key === "night_start") this._nightStart = value as string;
    else if (key === "night_end") this._nightEnd = value as string;
    else if (key === "night_heat_delta") this._nightHeatDelta = value as number;
    else if (key === "night_cool_delta") this._nightCoolDelta = value as number;
    else if (key === "night_ramp_minutes") this._nightRampMinutes = value as number;
    this._autoSave();
  }

  // ---- Cover event handlers ----

  private _onCoversToggle(e: CustomEvent<{ entityId: string; checked: boolean }>) {
    const { entityId, checked } = e.detail;
    const next = new Set(this._selectedCovers);
    if (checked) {
      next.add(entityId);
    } else {
      next.delete(entityId);
      if (entityId in this._coverOrientations) {
        const nextOrientations = { ...this._coverOrientations };
        delete nextOrientations[entityId];
        this._coverOrientations = nextOrientations;
      }
      if (entityId in this._coverMinPositions) {
        const nextMinPositions = { ...this._coverMinPositions };
        delete nextMinPositions[entityId];
        this._coverMinPositions = nextMinPositions;
      }
    }
    this._selectedCovers = next;
    this._autoSave();
  }

  private _onCoverSettingChanged(e: CustomEvent<{ key: string; value: unknown }>) {
    const { key, value } = e.detail;
    e.stopPropagation();
    if (key === "covers_auto_enabled") this._coversAutoEnabled = value as boolean;
    else if (key === "covers_deploy_threshold") this._coversDeployThreshold = value as number;
    else if (key === "covers_min_position") this._coversMinPosition = value as number;
    else if (key === "covers_override_minutes") this._coversOverrideMinutes = value as number;
    else if (key === "cover_schedules") this._coverSchedules = value as CoverScheduleEntry[];
    else if (key === "cover_schedule_selector_entity")
      this._coverScheduleSelectorEntity = value as string;
    else if (key === "covers_night_close") this._coversNightClose = value as boolean;
    else if (key === "covers_night_position") this._coversNightPosition = value as number;
    else if (key === "covers_snap_deploy") this._coversSnapDeploy = value as boolean;
    else if (key === "cover_orientations")
      this._coverOrientations = value as Record<string, number>;
    else if (key === "covers_night_close_elevation")
      this._coversNightCloseElevation = value as number;
    else if (key === "covers_night_close_offset_minutes")
      this._coversNightCloseOffsetMinutes = value as number;
    else if (key === "covers_outdoor_min_temp") this._coversOutdoorMinTemp = value as number | null;
    else if (key === "cover_min_positions")
      this._coverMinPositions = value as Record<string, number>;
    this._autoSave();
  }

  private async _onCoverResumeAuto() {
    this._optimisticCoverResume = true;
    try {
      await this.hass.callWS({
        type: "roommind/covers/clear_override",
        area_id: this.area.area_id,
      });
    } catch {
      this._optimisticCoverResume = false;
    }
  }

  // ---- Heat source orchestration ----

  /** The lasting strategy in force, and why the room uses the source it uses. */
  private _renderStrategyStatus(l: string) {
    const status = heatSourceStatus(this.config?.live, l);
    return status ? html`<p class="hint">${status}</p>` : nothing;
  }

  private _onHeatSourceSettingChanged(e: CustomEvent<{ key: string; value: unknown }>) {
    const { key, value } = e.detail;
    e.stopPropagation();
    if (key === "heat_source_orchestration") this._heatSourceOrchestration = value as boolean;
    else if (key === "heat_source_primary_delta") this._heatSourcePrimaryDelta = value as number;
    else if (key === "heat_source_outdoor_threshold")
      this._heatSourceOutdoorThreshold = value as number;
    else if (key === "heat_source_ac_min_outdoor") this._heatSourceAcMinOutdoor = value as number;
    else if (key === "native_heat_source") this._nativeHeatSource = value as boolean;
    else if (key === "heat_source_boiler_outdoor_threshold")
      this._heatSourceBoilerOutdoorThreshold = value as number;
    else if (key === "heat_source_heat_pump_outdoor_threshold")
      this._heatSourceHeatPumpOutdoorThreshold = value as number;
    else if (key === "heat_source_hybrid_delta") this._heatSourceHybridDelta = value as number;
    else if (key === "heat_pump_power_watts") this._heatPumpPowerWatts = value as number;
    else if (key === "heat_source_strategy") this._heatSourceStrategy = value as HeatSourceStrategy;
    else if (key === "capacity_priority") this._capacityPriority = value as CapacityPriority;
    else if (key === "capacity_priority_entity") this._capacityPriorityEntity = value as string;
    else if (key.startsWith("heat_source_fallback_"))
      this._heatSourceFallbacks = {
        ...this._heatSourceFallbacks,
        [key.slice("heat_source_fallback_".length)]: value as boolean,
      };
    this._autoSave();
  }

  // ---- Presence settings link ----

  private _onOpenPresenceSettings(e: Event) {
    // Same in-panel navigation as roommind-panel._navigate, straight to the presence category.
    e.preventDefault();
    history.replaceState(null, "", "/roommind/settings/presence");
    window.dispatchEvent(new Event("location-changed"));
  }

  // ---- Outdoor toggle ----

  private _onClimateControlToggle(e: CustomEvent) {
    this._climateControlEnabled = e.detail;
    this._autoSave();
  }

  private _onPreconditioningToggle(e: CustomEvent<boolean>) {
    this._preconditioningEnabled = e.detail;
    this._autoSave();
  }

  private _onResidualControlToggle(e: CustomEvent<boolean>) {
    this._residualControlEnabled = e.detail;
    this._autoSave();
  }

  private _onOutdoorToggle(e: CustomEvent<boolean>) {
    this._isOutdoor = e.detail;
    this._autoSave();
  }

  // ---- Auto-save ----

  private _onDisplayNameChanged(e: CustomEvent<{ value: string }>) {
    this._displayName = e.detail.value;
    this._autoSave();
  }

  private _autoSave() {
    this._dirty = true;
    this._editRevision++;
    // While the room is being deleted, edits stay dirty but schedule nothing.
    if (this._deleting) return;
    if (this._saveDebounce) clearTimeout(this._saveDebounce);
    this._saveDebounce = setTimeout(() => {
      this._saveDebounce = undefined;
      this._doSave();
    }, 500);
  }

  /** Suspend autosave while rooms/delete is pending; pending edits stay dirty.
   * After a successful delete autosave stays suspended so unmount cannot recreate the room. */
  beginDelete() {
    this._deleting = true;
    if (this._saveDebounce) clearTimeout(this._saveDebounce);
    this._saveDebounce = undefined;
  }

  /** The delete was rejected: resume autosave, save kept edits and show the error. */
  deleteFailed(message: string) {
    this._deleting = false;
    if (this._dirty) void this._doSave();
    this._error = message;
  }

  private _flushSave(areaId?: string) {
    if (!this._saveDebounce) return;
    clearTimeout(this._saveDebounce);
    this._saveDebounce = undefined;
    this._doSave(areaId);
  }

  private _buildRoomPayload() {
    return {
      devices: this._devices,
      temperature_sensor: this._selectedTempSensor,
      humidity_sensor: this._selectedHumiditySensor,
      dehumidifier: this._dehumidifier,
      ...this._humidity,
      occupancy_sensors: [...this._selectedOccupancySensors],
      window_sensors: [...this._selectedWindowSensors],
      window_open_delay: this._windowOpenDelay,
      window_close_delay: this._windowCloseDelay,
      climate_mode: this._climateMode,
      schedules: this._schedules,
      schedule_selector_entity: this._scheduleSelectorEntity,
      comfort_heat: this._comfortHeat,
      comfort_cool: this._comfortCool,
      eco_heat: this._ecoHeat,
      eco_cool: this._ecoCool,
      active_profile: this._activeProfile,
      night_mode_enabled: this._nightModeEnabled,
      night_start: this._nightStart,
      night_end: this._nightEnd,
      night_heat_delta: this._nightHeatDelta,
      night_cool_delta: this._nightCoolDelta,
      night_ramp_minutes: this._nightRampMinutes,
      presence_persons: this._selectedPresencePersons.filter((p) => p),
      display_name: this._displayName,
      covers: [...this._selectedCovers],
      climate_control_enabled: this._climateControlEnabled,
      keep_fan_only_on_window_open: this._keepFanOnlyOnWindowOpen,
      preconditioning_enabled: this._preconditioningEnabled,
      residual_control_enabled: this._residualControlEnabled,
      mold_f_rsi: this._moldFRsi,
      cold_alert_temperature: this._coldAlertTemperature,
      cold_alert_minutes: this._coldAlertMinutes,
      covers_auto_enabled: this._coversAutoEnabled,
      covers_deploy_threshold: this._coversDeployThreshold,
      covers_min_position: this._coversMinPosition,
      covers_override_minutes: this._coversOverrideMinutes,
      cover_schedules: this._coverSchedules,
      cover_schedule_selector_entity: this._coverScheduleSelectorEntity,
      covers_night_close: this._coversNightClose,
      covers_night_position: this._coversNightPosition,
      covers_snap_deploy: this._coversSnapDeploy,
      cover_orientations: this._coverOrientations,
      covers_night_close_elevation: this._coversNightCloseElevation,
      covers_night_close_offset_minutes: this._coversNightCloseOffsetMinutes,
      covers_outdoor_min_temp: this._coversOutdoorMinTemp,
      cover_min_positions: this._coverMinPositions,
      ignore_presence: this._ignorePresence,
      ...this._pets,
      ...this._vacation,
      ...this._adaptive,
      is_outdoor: this._isOutdoor,
      valve_protection_exclude: [...this._valveProtectionExclude],
      heat_source_orchestration: this._heatSourceOrchestration,
      heat_source_primary_delta: this._heatSourcePrimaryDelta,
      heat_source_outdoor_threshold: this._heatSourceOutdoorThreshold,
      heat_source_ac_min_outdoor: this._heatSourceAcMinOutdoor,
      native_heat_source: this._nativeHeatSource,
      heat_source_boiler_outdoor_threshold: this._heatSourceBoilerOutdoorThreshold,
      heat_source_heat_pump_outdoor_threshold: this._heatSourceHeatPumpOutdoorThreshold,
      heat_source_hybrid_delta: this._heatSourceHybridDelta,
      heat_source_strategy: this._heatSourceStrategy,
      capacity_priority: this._capacityPriority,
      capacity_priority_entity: this._capacityPriorityEntity,
      heat_source_fallback_unavailable: this._heatSourceFallbacks.unavailable,
      heat_source_fallback_outdoor: this._heatSourceFallbacks.outdoor,
      heat_source_fallback_power: this._heatSourceFallbacks.power,
      heat_source_fallback_deficit: this._heatSourceFallbacks.deficit,
      heat_source_fallback_response: this._heatSourceFallbacks.response,
      heat_pump_power_watts: this._heatPumpPowerWatts,
      ...this._airQuality,
    };
  }

  private _doSave(areaId = this.area.area_id): Promise<void> {
    // Captured now: a flush to the previous room runs while the next room initialises,
    // so its fields and snapshot must be read before the queue gets to it.
    const full = this._buildRoomPayload();
    const snapshot = this._savedPayload;
    const savedRevision = this._editRevision;
    fireSaveStatus(this, "saving");
    this._error = "";
    const run = () => this._saveNow(areaId, full, snapshot, savedRevision);
    // Idle: start right away (the request goes out now); busy: after the running one.
    const started = this._savesInFlight === 0 ? run() : this._saveQueue.then(run);
    this._savesInFlight++;
    this._saveQueue = started.finally(() => {
      this._savesInFlight--;
    });
    return this._saveQueue;
  }

  private async _saveNow(
    areaId: string,
    full: ReturnType<RsRoomDetail["_buildRoomPayload"]>,
    capturedSnapshot: Record<string, string> | null,
    savedRevision: number,
  ) {
    // A delete began while this save waited in the queue: rooms/save would recreate the
    // room. The edits stay dirty; a rejected delete saves them again (deleteFailed).
    if (this._deleting) return;
    try {
      // A new room's first save may have stored it meanwhile: compare against that.
      const snapshot =
        capturedSnapshot ?? (areaId === this.area.area_id ? this._savedPayload : null);
      const body = snapshot ? changedSettings(full, snapshot) : full;
      if (Object.keys(body).length) {
        await this.hass.callWS({ type: "roommind/rooms/save", area_id: areaId, ...body });
      }
      if (snapshot) Object.assign(snapshot, snapshotSettings(body));
      else if (areaId === this.area.area_id) this._savedPayload = snapshotSettings(full);

      // An edit made while this save was in flight is still unsaved.
      if (this._editRevision === savedRevision) this._dirty = false;
      fireSaveStatus(this, "saved");

      this.dispatchEvent(
        new CustomEvent("room-updated", {
          bubbles: true,
          composed: true,
        }),
      );
    } catch (err: unknown) {
      const message =
        err instanceof Error
          ? err.message
          : localize("room.error_save_fallback", this.hass.language);
      this._error = message;
      fireSaveStatus(this, "error");
    }
  }
}

/** True when the stored room settings differ (the live block refreshes every cycle). */
function storedConfigChanged(prev: RoomConfig, next: RoomConfig | null | undefined): boolean {
  if (!next) return false;
  const stored = (c: RoomConfig) => JSON.stringify({ ...c, live: undefined });
  return stored(prev) !== stored(next);
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-room-detail": RsRoomDetail;
  }
}
