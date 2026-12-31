import { LitElement, html, css, nothing, type PropertyValues } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HomeAssistant, HassArea, RoomLiveData } from "../types";
import { getEntitiesForArea } from "../utils/room-state";
import { localize } from "../utils/localize";
import { getSelectValue, openEntityInfo } from "../utils/events";
import { formatTempLocale, sensorToCelsius, tempUnit } from "../utils/temperature";
import { formatNumber, formatPercent } from "../utils/format";
import { tokens } from "../styles/tokens";
import { inputStyles } from "../styles/input-styles";
import { formStyles } from "../styles/form-styles";
import {
  DEFAULT_CO2_THRESHOLD,
  DEFAULT_COLD_ALERT_MINUTES,
  DEFAULT_COLD_ALERT_TEMPERATURE,
  MAX_CO2_THRESHOLD,
  MIN_CO2_THRESHOLD,
} from "../utils/constants";
import "./shared/rs-field";
import "./shared/rs-number-field";
import "./shared/rs-icon-button";
import "./shared/rs-info-icon";
import "./shared/rs-list-row";

type SensorKind = "temp" | "humidity" | "occupancy" | "window" | "co2" | "voc" | "ventilation";
type SingleKind = "temp" | "humidity" | "co2" | "voc" | "ventilation";

/** The room's air-quality fields as rs-room-detail keeps them for the save. */
export interface AirQualityConfig {
  co2_sensor: string;
  co2_threshold: number;
  voc_sensor: string;
  voc_threshold: number | null;
  ventilation_entity: string;
}

// Wall temperature factor presets (DIN 4108-2) for the coldest wall spot.
const F_RSI_PRESETS = [
  { value: 0.8, key: "devices.wall_preset_plain" },
  { value: 0.7, key: "devices.wall_preset_corner" },
  { value: 0.6, key: "devices.wall_preset_bridge" },
] as const;

/** Mirrors the backend's window delay clamp (websocket_api.py). */
const MAX_WINDOW_DELAY_S = 3600;

const OCCUPANCY_CLASSES = ["occupancy", "motion", "presence"];
const WINDOW_CLASSES = ["window", "door", "opening"];
const VENTILATION_DOMAINS = ["fan", "switch", "input_boolean"];
const SINGLE_KEYS: Record<SingleKind, string> = {
  temp: "temperature_sensor",
  humidity: "humidity_sensor",
  co2: "co2_sensor",
  voc: "voc_sensor",
  ventilation: "ventilation_entity",
};

@customElement("rs-sensor-section")
export class RsSensorSection extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public area!: HassArea;
  @property({ type: String }) public temperatureSensor = "";
  @property({ type: String }) public humiditySensor = "";
  @property({ attribute: false }) public occupancySensors: Set<string> = new Set();
  @property({ attribute: false }) public windowSensors: Set<string> = new Set();
  @property({ type: Number }) public windowOpenDelay = 0;
  @property({ type: Number }) public windowCloseDelay = 0;
  @property({ type: String }) public co2Sensor = "";
  @property({ type: Number }) public co2Threshold = DEFAULT_CO2_THRESHOLD;
  @property({ type: String }) public vocSensor = "";
  @property({ attribute: false }) public vocThreshold: number | null = null;
  @property({ type: String }) public ventilationEntity = "";
  @property({ type: Boolean }) public keepFanOnlyOnWindowOpen = true;
  @property({ type: Number }) public moldFRsi = 0.8;
  /** °C, 0 = no cold room alert. */
  @property({ type: Number }) public coldAlertTemperature = DEFAULT_COLD_ALERT_TEMPERATURE;
  @property({ type: Number }) public coldAlertMinutes = DEFAULT_COLD_ALERT_MINUTES;
  /** Live state of the room: air quality judgement and whether RoomMind runs the ventilation. */
  @property({ attribute: false }) public live?: RoomLiveData;
  @property({ type: String }) public heatingSystemType = "";
  @property({ type: Boolean }) public editing = false;
  /** Outdoor area: only temperature and humidity, nothing that controls. */
  @property({ type: Boolean }) public outdoor = false;
  @property() public language = "en";

  /** Kind whose entity picker is open. */
  @state() private _pickerFor: SensorKind | null = null;
  private _focusKind: SensorKind | null = null;
  private _areaIds = new Set<string>();
  @state() private _calcSurface = "";
  @state() private _calcRoom = "";
  @state() private _calcOutdoor = "";

  static styles = [
    tokens,
    inputStyles,
    formStyles,
    css`
      :host {
        display: block;
        --rs-form-inline: var(--rs-space-4);
        container-type: inline-size;
      }

      .group-title ha-icon {
        --mdc-icon-size: 18px;
        margin-inline-end: var(--rs-space-1);
      }

      .rows {
        display: flex;
        flex-direction: column;
      }

      .picker {
        display: flex;
        align-items: center;
        gap: var(--rs-space-2);
      }

      .picker ha-entity-picker {
        flex: 1;
        min-width: 0;
      }

      .pair {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: var(--rs-space-3);
      }

      @container (max-width: 520px) {
        .pair {
          grid-template-columns: 1fr;
        }
      }
    `,
  ];

  render() {
    if (!this.editing) {
      return this._renderViewMode();
    }
    return this._renderEditMode();
  }

  // ─── View mode ───

  private _renderViewMode() {
    const l = this.hass.language;
    const delays = [
      this.windowOpenDelay
        ? `${localize("devices.window_open_delay", l)}: ${this.windowOpenDelay} s`
        : "",
      this.windowCloseDelay
        ? `${localize("devices.window_close_delay", l)}: ${this.windowCloseDelay} s`
        : "",
    ].filter(Boolean);
    return html`
      ${this.temperatureSensor
        ? this._row(
            this.temperatureSensor,
            "mdi:thermometer",
            this.temperatureSensor.startsWith("climate.")
              ? `${localize("detail.sensors.temperature", l)} · ${localize("sensors.device_sensor", l)}`
              : localize("detail.sensors.temperature", l),
            this._tempValue(this.temperatureSensor),
          )
        : html`<rs-list-row
            clickable
            chevron
            icon="mdi:thermometer-off"
            .heading=${localize("detail.sensors.temperature", l)}
            .secondary=${localize(
              this.outdoor ? "sensors.outdoor_no_temperature" : "detail.sensors.no_temperature",
              l,
            )}
            @row-click=${this._fireEdit}
          ></rs-list-row>`}
      ${this.humiditySensor
        ? this._row(
            this.humiditySensor,
            "mdi:water-percent",
            this.outdoor
              ? localize("detail.sensors.humidity", l)
              : `${localize("detail.sensors.humidity", l)} · ${localize("devices.wall_factor", l)} ${this.moldFRsi.toFixed(2)} (${this._wallPresetLabel(l)})`,
            this._humidityValue(this.humiditySensor),
          )
        : nothing}
      ${this.outdoor ? nothing : this._renderControlRows(delays)}
      ${this.outdoor ? nothing : this._renderAirRows()}
      <rs-list-row
        clickable
        plain-icon
        variant="primary"
        icon="mdi:plus"
        .heading=${localize("detail.sensors.add", l)}
        @row-click=${this._fireEdit}
      ></rs-list-row>
    `;
  }

  /** Window and occupancy rows; they only matter where RoomMind controls. */
  private _renderControlRows(delays: string[]) {
    const l = this.hass.language;
    return html`
      ${[...this.windowSensors].map((id) => {
        const open = this.hass.states[id]?.state === "on";
        return this._row(
          id,
          open ? "mdi:window-open-variant" : "mdi:window-closed-variant",
          [localize("detail.sensors.window", l), ...delays].join(" · "),
          this._binaryValue(id, "detail.sensors.open", "detail.sensors.closed"),
          open ? "var(--rs-warn)" : "",
        );
      })}
      ${[...this.occupancySensors].map((id) => {
        const on = this.hass.states[id]?.state === "on";
        return this._row(
          id,
          "mdi:motion-sensor",
          localize("detail.sensors.occupancy", l),
          this._binaryValue(id, "detail.sensors.occupied", "detail.sensors.free"),
          on ? "var(--rs-ok)" : "",
        );
      })}
    `;
  }

  /** CO2, VOC and the ventilation entity (#267). */
  private _renderAirRows() {
    const l = this.hass.language;
    const reason = this.live?.air_quality_bad ? this.live.air_quality_reason : null;
    const vocNote = this.vocThreshold == null ? localize("sensors.voc_not_judged", l) : "";
    return html`
      ${this.co2Sensor
        ? this._row(
            this.co2Sensor,
            "mdi:molecule-co2",
            [
              localize("detail.sensors.co2", l),
              reason === "co2" ? localize("sensors.air_bad", l) : "",
            ]
              .filter(Boolean)
              .join(" · "),
            this._numberValue(this.co2Sensor),
            reason === "co2" ? "var(--rs-warn)" : "",
          )
        : nothing}
      ${this.vocSensor
        ? this._row(
            this.vocSensor,
            "mdi:air-filter",
            [
              localize("detail.sensors.voc", l),
              reason === "voc" ? localize("sensors.air_bad", l) : vocNote,
            ]
              .filter(Boolean)
              .join(" · "),
            this._numberValue(this.vocSensor),
            reason === "voc" ? "var(--rs-warn)" : "",
          )
        : nothing}
      ${this.ventilationEntity && (this.co2Sensor || this.vocSensor)
        ? this._row(
            this.ventilationEntity,
            "mdi:fan",
            [
              localize("detail.sensors.ventilation", l),
              this.live?.air_ventilation_active ? localize("sensors.ventilation_running", l) : "",
            ]
              .filter(Boolean)
              .join(" · "),
            this._onOffValue(this.ventilationEntity),
            this.live?.air_ventilation_active ? "var(--rs-ok)" : "",
          )
        : nothing}
    `;
  }

  private _row(entityId: string, icon: string, secondary: string, value: string, color = "") {
    const name =
      (this.hass.states[entityId]?.attributes?.friendly_name as string | undefined) || entityId;
    return html`<rs-list-row
      clickable
      chevron
      .icon=${icon}
      .iconColor=${color}
      icon-label=${localize("detail.more_info", this.hass.language)}
      .heading=${name}
      .secondary=${secondary}
      .value=${value}
      @row-click=${this._fireEdit}
      @icon-click=${() => openEntityInfo(this, entityId)}
    ></rs-list-row>`;
  }

  /** A climate reading is already in Home Assistant's unit, a sensor's is in its own. */
  private _tempValue(entityId: string): string {
    const st = this.hass.states[entityId];
    const raw = entityId.startsWith("climate.") ? st?.attributes?.current_temperature : st?.state;
    const num = Number(raw);
    if (raw == null || raw === "" || !Number.isFinite(num)) {
      return st ? localize("detail.devices.unavailable", this.hass.language) : "";
    }
    const shown = entityId.startsWith("climate.")
      ? formatNumber(num, this.hass, 1)
      : formatTempLocale(sensorToCelsius(num, entityId, this.hass), this.hass);
    return `${shown}\u00a0${tempUnit(this.hass)}`;
  }

  private _humidityValue(entityId: string): string {
    const st = this.hass.states[entityId];
    const num = Number(st?.state);
    if (st?.state != null && st.state !== "" && Number.isFinite(num))
      return formatPercent(num, this.hass);
    return st ? localize("detail.devices.unavailable", this.hass.language) : "";
  }

  /** A CO2/VOC reading with the sensor's own unit. */
  private _numberValue(entityId: string): string {
    const st = this.hass.states[entityId];
    const num = Number(st?.state);
    if (st?.state == null || st.state === "" || !Number.isFinite(num)) {
      return st ? localize("detail.devices.unavailable", this.hass.language) : "";
    }
    const unit = st.attributes?.unit_of_measurement as string | undefined;
    return [formatNumber(num, this.hass, 0, Math.abs(num) < 10 ? 2 : 0), unit]
      .filter(Boolean)
      .join("\u00a0");
  }

  private _onOffValue(entityId: string): string {
    const state = this.hass.states[entityId]?.state;
    if (state === "on") return localize("detail.on", this.hass.language);
    if (state === "off") return localize("detail.off", this.hass.language);
    return localize("detail.devices.unavailable", this.hass.language);
  }

  private _binaryValue(
    entityId: string,
    onKey: "detail.sensors.open" | "detail.sensors.occupied",
    offKey: "detail.sensors.closed" | "detail.sensors.free",
  ): string {
    const state = this.hass.states[entityId]?.state;
    if (state === "on") return localize(onKey, this.hass.language);
    if (state === "off") return localize(offKey, this.hass.language);
    return localize("detail.devices.unavailable", this.hass.language);
  }

  private _fireEdit(e: Event) {
    e.stopPropagation();
    this.dispatchEvent(new CustomEvent("edit-click", { bubbles: true, composed: true }));
  }

  // ─── Edit mode ───

  /** The pressed row or button is gone after an add or remove: keep the focus in its section. */
  protected updated(changed: PropertyValues): void {
    if (changed.has("_pickerFor") && changed.get("_pickerFor") !== undefined) {
      this._focusPicker(changed.get("_pickerFor") as SensorKind | null);
    }
    if (!this._focusKind || !this.editing) return;
    const lists = [
      "temperatureSensor",
      "humiditySensor",
      "occupancySensors",
      "windowSensors",
      "co2Sensor",
      "vocSensor",
      "ventilationEntity",
    ];
    if (!lists.some((p) => changed.has(p))) return;
    const section = this.renderRoot.querySelector(`section[data-kind="${this._focusKind}"]`);
    this._focusKind = null;
    const target = section?.querySelector<HTMLElement & { updateComplete?: Promise<unknown> }>(
      "rs-list-row[clickable], rs-icon-button",
    );
    void target?.updateComplete?.then(() => target.focus());
  }

  /** Entities a kind accepts: the area candidates and the picker use the same rule. */
  private _accepts(kind: SensorKind, entityId: string): boolean {
    const attrs = this.hass.states[entityId]?.attributes ?? {};
    const domain = entityId.split(".")[0];
    const dc = attrs.device_class as string | undefined;
    switch (kind) {
      case "temp":
        return (
          (domain === "sensor" && dc === "temperature") ||
          (domain === "climate" && attrs.current_temperature != null) ||
          (domain === "input_number" && attrs.unit_of_measurement !== "%")
        );
      case "humidity":
        return (
          (domain === "sensor" && dc === "humidity") ||
          (domain === "input_number" && attrs.unit_of_measurement === "%")
        );
      case "occupancy":
        return (
          (domain === "binary_sensor" && OCCUPANCY_CLASSES.includes(dc ?? "")) ||
          domain === "input_boolean"
        );
      case "window":
        return domain === "binary_sensor" && WINDOW_CLASSES.includes(dc ?? "");
      case "co2":
        return domain === "sensor" && dc === "carbon_dioxide";
      case "voc":
        // Any sensor: VOC sensors report an index, ppb or µg/m³ under many (or no) classes
        return domain === "sensor";
      case "ventilation":
        return VENTILATION_DOMAINS.includes(domain);
    }
  }

  private _single(kind: SingleKind): string {
    return {
      temp: this.temperatureSensor,
      humidity: this.humiditySensor,
      co2: this.co2Sensor,
      voc: this.vocSensor,
      ventilation: this.ventilationEntity,
    }[kind];
  }

  private _assigned(kind: SensorKind): string[] {
    if (kind === "occupancy" || kind === "window") {
      return [...(kind === "occupancy" ? this.occupancySensors : this.windowSensors)];
    }
    const id = this._single(kind);
    return id ? [id] : [];
  }

  private _renderEditMode() {
    const areaIds = getEntitiesForArea(this.area.area_id, this.hass?.entities, this.hass?.devices)
      .map((e) => e.entity_id)
      .filter((id) => !id.substring(id.indexOf(".") + 1).startsWith("roommind_"));
    this._areaIds = new Set(areaIds);
    // Candidates as before: input_number helpers only through the picker. Climate devices
    // measure next to the radiator or at the air inlet: pickable, but never suggested
    const inArea = (kind: SensorKind) =>
      this.hass?.states
        ? areaIds.filter(
            (id) =>
              !id.startsWith("input_number.") &&
              !id.startsWith("climate.") &&
              (kind !== "ventilation" || id.startsWith("fan.")) &&
              this._accepts(kind, id),
          )
        : [];
    const l = this.hass.language;

    return html`
      ${this._renderKind(
        "temp",
        inArea("temp"),
        this.outdoor ? nothing : this._renderColdAlert(l),
        this._renderTempNote(l),
      )}
      ${this._renderKind(
        "humidity",
        inArea("humidity"),
        this.outdoor ? nothing : this._renderWallFactor(l),
      )}
      ${this.outdoor
        ? nothing
        : html`${this._renderKind("window", inArea("window"), this._renderWindowSettings(l))}
          ${this._renderKind("occupancy", inArea("occupancy"), nothing)}
          ${this._renderKind("co2", inArea("co2"), this._renderCo2Settings(l))}
          ${this._renderKind("voc", inArea("voc"), this._renderVocSettings(l))}
          ${this.co2Sensor || this.vocSensor || this.ventilationEntity
            ? this._renderKind(
                "ventilation",
                inArea("ventilation"),
                nothing,
                html`<p class="note">${localize("sensors.ventilation_note", l)}</p>`,
              )
            : nothing}`}
    `;
  }

  /** Opened: focus the picker; closed with its button: back to the row that opened it. */
  private _focusPicker(previous: SensorKind | null) {
    type Focusable = HTMLElement & { updateComplete?: Promise<unknown>; open?: () => void };
    const kind = this._pickerFor ?? previous;
    if (!kind || this._focusKind) return;
    const section = this.renderRoot.querySelector(`section[data-kind="${kind}"]`);
    const target = section?.querySelector<Focusable>(
      this._pickerFor ? "ha-entity-picker" : "rs-list-row[variant=primary]",
    );
    // HA's picker opens its search list itself; older releases only take the focus
    void target?.updateComplete?.then(() =>
      typeof target.open === "function" ? target.open() : target.focus(),
    );
  }

  private _kindMeta(kind: SensorKind) {
    switch (kind) {
      case "temp":
        return {
          icon: "mdi:thermometer",
          title: "detail.sensors.temperature",
          info: "sensors.temp_info",
        } as const;
      case "humidity":
        return {
          icon: "mdi:water-percent",
          title: "detail.sensors.humidity",
          info: "sensors.humidity_info",
        } as const;
      case "window":
        return {
          icon: "mdi:window-open-variant",
          title: "detail.sensors.window",
          info: "sensors.window_info",
        } as const;
      case "occupancy":
        return {
          icon: "mdi:motion-sensor",
          title: "detail.sensors.occupancy",
          info: "sensors.occupancy_info",
        } as const;
      case "co2":
        return {
          icon: "mdi:molecule-co2",
          title: "detail.sensors.co2",
          info: "sensors.co2_info",
        } as const;
      case "voc":
        return {
          icon: "mdi:air-filter",
          title: "detail.sensors.voc",
          info: "sensors.voc_info",
        } as const;
      case "ventilation":
        return {
          icon: "mdi:fan",
          title: "detail.sensors.ventilation",
          info: "sensors.ventilation_info",
        } as const;
    }
  }

  private _renderKind(
    kind: SensorKind,
    areaCandidates: string[],
    settings: unknown,
    note: unknown = nothing,
  ) {
    const l = this.hass.language;
    const meta = this._kindMeta(kind);
    const assigned = this._assigned(kind);
    const single = kind !== "occupancy" && kind !== "window";
    const suggestions = areaCandidates.filter((id) => !assigned.includes(id));
    return html`<section class="group" data-kind=${kind}>
      <h4 class="group-title">
        <ha-icon .icon=${meta.icon} aria-hidden="true"></ha-icon>
        ${localize(meta.title, l)}
        <rs-info-icon .text=${localize(meta.info, l)}></rs-info-icon>
      </h4>
      ${note}
      <div class="rows">
        ${assigned.map((id) => this._renderAssigned(kind, id, this._areaIds.has(id)))}
        ${!assigned.length && kind !== "temp"
          ? html`<p class="note">
              ${localize(
                kind === "ventilation" ? "sensors.no_ventilation" : "sensors.none_assigned",
                l,
              )}
            </p>`
          : nothing}
        ${suggestions.map(
          (id) =>
            html`<rs-list-row
              clickable
              plain-icon
              icon="mdi:plus"
              .heading=${this._entityName(id)}
              .secondary=${localize(
                single && assigned.length ? "sensors.use_instead" : "detail.devices.add_suggestion",
                l,
              )}
              .value=${this._kindValue(kind, id)}
              @row-click=${() => this._add(kind, id)}
            ></rs-list-row>`,
        )}
        ${this._renderPicker(kind)}
      </div>
      ${settings}
    </section>`;
  }

  private _renderAssigned(kind: SensorKind, entityId: string, inArea: boolean) {
    const l = this.hass.language;
    const name = this._entityName(entityId);
    const on = this.hass.states[entityId]?.state === "on";
    const color =
      kind === "window" && on ? "var(--rs-warn)" : kind === "occupancy" && on ? "var(--rs-ok)" : "";
    const icon =
      kind === "window"
        ? on
          ? "mdi:window-open-variant"
          : "mdi:window-closed-variant"
        : this._kindMeta(kind).icon;
    return html`<rs-list-row
      single-line
      .icon=${icon}
      .iconColor=${color}
      icon-label=${localize("detail.more_info", l)}
      .heading=${name}
      .secondary=${[
        entityId,
        kind === "temp" && entityId.startsWith("climate.")
          ? localize("sensors.device_sensor", l)
          : "",
        inArea ? "" : localize("devices.other_area", l),
      ]
        .filter(Boolean)
        .join(" · ")}
      .value=${this._kindValue(kind, entityId)}
      @icon-click=${() => openEntityInfo(this, entityId)}
    >
      <rs-icon-button
        slot="end"
        size="sm"
        icon="mdi:close"
        .label=${localize("common.remove_named", l, { name })}
        @click=${() => this._remove(kind, entityId)}
      ></rs-icon-button>
    </rs-list-row>`;
  }

  private _renderPicker(kind: SensorKind) {
    const l = this.hass.language;
    const label = localize(
      this._assigned(kind).length ? "sensors.choose_other" : "sensors.choose",
      l,
    );
    if (this._pickerFor !== kind) {
      return html`<rs-list-row
        clickable
        plain-icon
        variant="primary"
        icon="mdi:magnify"
        .heading=${label}
        @row-click=${() => {
          this._pickerFor = kind;
        }}
      ></rs-list-row>`;
    }
    const domains = {
      temp: ["sensor", "climate", "input_number"],
      humidity: ["sensor", "input_number"],
      occupancy: ["binary_sensor", "input_boolean"],
      window: ["binary_sensor"],
      co2: ["sensor"],
      voc: ["sensor"],
      ventilation: VENTILATION_DOMAINS,
    }[kind];
    return html`<div class="picker">
      <ha-entity-picker
        .hass=${this.hass}
        .includeDomains=${domains}
        .entityFilter=${(e: { entity_id: string }) =>
          !e.entity_id.substring(e.entity_id.indexOf(".") + 1).startsWith("roommind_") &&
          !this._assigned(kind).includes(e.entity_id) &&
          this._accepts(kind, e.entity_id)}
        .value=${""}
        .autofocus=${true}
        .label=${label}
        @value-changed=${(e: CustomEvent) => {
          const id = e.detail?.value as string;
          (e.target as HTMLElement & { value: string }).value = "";
          if (id) this._add(kind, id);
        }}
      ></ha-entity-picker>
      <rs-icon-button
        size="sm"
        icon="mdi:close"
        .label=${localize("common.close", l)}
        @click=${() => {
          this._pickerFor = null;
        }}
      ></rs-icon-button>
    </div>`;
  }

  private _kindValue(kind: SensorKind, entityId: string): string {
    if (kind === "temp") return this._tempValue(entityId);
    if (kind === "humidity") return this._humidityValue(entityId);
    if (kind === "co2" || kind === "voc") return this._numberValue(entityId);
    if (kind === "ventilation") return this._onOffValue(entityId);
    return kind === "window"
      ? this._binaryValue(entityId, "detail.sensors.open", "detail.sensors.closed")
      : this._binaryValue(entityId, "detail.sensors.occupied", "detail.sensors.free");
  }

  private _entityName(entityId: string): string {
    return (
      (this.hass.states[entityId]?.attributes?.friendly_name as string | undefined) || entityId
    );
  }

  private _renderTempNote(l: string) {
    const key = this.outdoor
      ? "sensors.outdoor_note"
      : !this.temperatureSensor
        ? "detail.sensors.no_temperature"
        : this.temperatureSensor.startsWith("climate.")
          ? "sensors.device_sensor_note"
          : "sensors.full_control_note";
    return html`<p class="note">${localize(key, l)}</p>`;
  }

  /** Alert for a cold room or a missing reading; the range starts at 0 °C, which means off. */
  private _renderColdAlert(l: string) {
    return html`
      <h4 class="group-title">
        ${localize("sensors.cold_alert", l)}
        <rs-info-icon .text=${localize("sensors.cold_alert_info", l)}></rs-info-icon>
      </h4>
      ${this.coldAlertTemperature > 0
        ? html`<div class="pair">
            <rs-number-field
              .hass=${this.hass}
              kind="temperature"
              .label=${localize("sensors.cold_alert_temperature", l)}
              .min=${1}
              .max=${25}
              .value=${this.coldAlertTemperature}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._fireSensorChanged("cold_alert_temperature", e.detail.value)}
            ></rs-number-field>
            <rs-number-field
              .label=${localize("sensors.cold_alert_minutes", l)}
              .suffix=${"min"}
              .min=${5}
              .max=${1440}
              .step=${5}
              .value=${this.coldAlertMinutes}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._fireSensorChanged("cold_alert_minutes", e.detail.value)}
            ></rs-number-field>
          </div>`
        : nothing}
      <rs-list-row
        switch
        wrap
        .heading=${localize("sensors.cold_alert_enabled", l)}
        .secondary=${localize("sensors.cold_alert_hint", l)}
        .checked=${this.coldAlertTemperature > 0}
        @toggle-changed=${(e: CustomEvent<boolean>) =>
          this._fireSensorChanged(
            "cold_alert_temperature",
            e.detail ? DEFAULT_COLD_ALERT_TEMPERATURE : 0,
          )}
      ></rs-list-row>
    `;
  }

  private _renderWindowSettings(l: string) {
    if (this.windowSensors.size === 0) return nothing;
    return html`
      <div class="pair">
        <rs-number-field
          .label=${localize("devices.window_open_delay", l)}
          .info=${localize("sensors.window_open_delay_info", l)}
          suffix="s"
          .min=${0}
          .max=${MAX_WINDOW_DELAY_S}
          .value=${this.windowOpenDelay}
          @value-changed=${(e: CustomEvent<{ value: number }>) =>
            this._fireSensorChanged("window_open_delay", e.detail.value)}
        ></rs-number-field>
        <rs-number-field
          .label=${localize("devices.window_close_delay", l)}
          .info=${localize("sensors.window_close_delay_info", l)}
          suffix="s"
          .min=${0}
          .max=${MAX_WINDOW_DELAY_S}
          .value=${this.windowCloseDelay}
          @value-changed=${(e: CustomEvent<{ value: number }>) =>
            this._fireSensorChanged("window_close_delay", e.detail.value)}
        ></rs-number-field>
      </div>
      <rs-list-row
        switch
        wrap
        .heading=${localize("devices.keep_fan_only_window", l)}
        .secondary=${localize("devices.keep_fan_only_window_hint", l)}
        .checked=${this.keepFanOnlyOnWindowOpen}
        @toggle-changed=${(e: CustomEvent<boolean>) =>
          this._fireSensorChanged("keep_fan_only_on_window_open", e.detail)}
      ></rs-list-row>
      ${this.heatingSystemType === "underfloor" && this.windowOpenDelay < 300
        ? html`<p class="note warn">
            <ha-icon icon="mdi:information-outline" aria-hidden="true"></ha-icon>
            <span>${localize("devices.underfloor_delay_hint", l)}</span>
          </p>`
        : nothing}
    `;
  }

  private _wallPresetLabel(l: string) {
    const preset = F_RSI_PRESETS.find((p) => Math.abs(p.value - this.moldFRsi) < 0.005);
    return localize(preset ? preset.key : "devices.wall_preset_measured", l);
  }

  /** The fork's wall temperature factor for mold risk: presets, own value, measured calculator. */
  private _renderWallFactor(l: string) {
    if (!this.humiditySensor) return nothing;
    const preset = F_RSI_PRESETS.find((p) => Math.abs(p.value - this.moldFRsi) < 0.005);
    const surface = parseFloat(this._calcSurface);
    const room = parseFloat(this._calcRoom);
    const outdoor = parseFloat(this._calcOutdoor);
    const measured = (surface - outdoor) / (room - outdoor);
    const measuredOk = room - outdoor >= 5 && measured >= 0.5 && measured <= 0.95;
    const unit = tempUnit(this.hass);
    const calc = [
      ["devices.wall_measure_surface", this._calcSurface, (v: string) => (this._calcSurface = v)],
      ["devices.wall_measure_room", this._calcRoom, (v: string) => (this._calcRoom = v)],
      ["devices.wall_measure_outdoor", this._calcOutdoor, (v: string) => (this._calcOutdoor = v)],
    ] as const;
    return html`
      <h4 class="group-title">
        ${localize("devices.wall_factor", l)}
        <rs-info-icon .text=${localize("devices.wall_factor_hint", l)}></rs-info-icon>
      </h4>
      <div class="pair">
        <ha-select
          .label=${localize("devices.wall_preset", l)}
          .value=${preset ? String(preset.value) : "custom"}
          .options=${[
            ...F_RSI_PRESETS.map((p) => ({
              value: String(p.value),
              label: `${localize(p.key, l)} (${p.value.toFixed(2)})`,
            })),
            { value: "custom", label: localize("devices.wall_preset_measured", l) },
          ]}
          fixedMenuPosition
          @selected=${(e: Event) => {
            const v = getSelectValue(e);
            if (v && v !== "custom") this._fireWallFactor(parseFloat(v));
          }}
          @closed=${(e: Event) => e.stopPropagation()}
        >
          ${F_RSI_PRESETS.map(
            (p) =>
              html`<ha-list-item value=${String(p.value)}
                >${localize(p.key, l)} (${p.value.toFixed(2)})</ha-list-item
              >`,
          )}
          <ha-list-item value="custom">${localize("devices.wall_preset_measured", l)}</ha-list-item>
        </ha-select>
        <rs-number-field
          .label=${localize("devices.wall_factor", l)}
          .min=${0.5}
          .max=${0.95}
          .step=${0.01}
          .value=${this.moldFRsi}
          @value-changed=${(e: CustomEvent<{ value: number }>) =>
            this._fireWallFactor(e.detail.value)}
        ></rs-number-field>
      </div>
      <p class="note">${localize("devices.wall_measure_hint", l)}</p>
      <div class="pair">
        ${calc.map(
          ([key, value, set]) =>
            html`<ha-textfield
              type="number"
              step="0.1"
              .suffix=${unit}
              .label=${localize(key, l)}
              .value=${value}
              @input=${(e: Event) => set((e.target as HTMLInputElement).value)}
            ></ha-textfield>`,
        )}
      </div>
      ${measuredOk
        ? html`<ha-button @click=${() => this._fireWallFactor(Math.round(measured * 100) / 100)}>
            ${localize("devices.wall_measure_apply", l, { value: measured.toFixed(2) })}
          </ha-button>`
        : this._calcSurface && this._calcRoom && this._calcOutdoor
          ? html`<p class="note warn">
              <ha-icon icon="mdi:information-outline" aria-hidden="true"></ha-icon>
              <span>${localize("devices.wall_measure_invalid", l)}</span>
            </p>`
          : nothing}
    `;
  }

  private _fireWallFactor(value: number) {
    if (isNaN(value) || value < 0.5 || value > 0.95) return;
    this._fireSensorChanged("mold_f_rsi", value);
  }

  /** Occupancy and window hold a list, every other kind one entity (a new one replaces it). */
  private _add(kind: SensorKind, entityId: string) {
    this._pickerFor = null;
    this._focusKind = kind;
    if (kind === "occupancy") this._onOccupancyToggle(entityId, true);
    else if (kind === "window") this._onWindowToggle(entityId, true);
    else this._onSensorSelected(entityId, kind);
  }

  private _remove(kind: SensorKind, entityId: string) {
    this._focusKind = kind;
    if (kind === "occupancy") this._onOccupancyToggle(entityId, false);
    else if (kind === "window") this._onWindowToggle(entityId, false);
    else this._onSensorSelected("", kind);
  }

  private _onSensorSelected(entityId: string, kind: SingleKind) {
    const key = SINGLE_KEYS[kind];
    this.dispatchEvent(
      new CustomEvent("sensor-changed", {
        detail: { key, value: entityId },
        bubbles: true,
        composed: true,
      }),
    );
  }

  private _onOccupancyToggle(entityId: string, checked: boolean) {
    const next = new Set(this.occupancySensors);
    if (checked) next.add(entityId);
    else next.delete(entityId);
    this.dispatchEvent(
      new CustomEvent("sensor-changed", {
        detail: { key: "occupancy_sensors", value: [...next] },
        bubbles: true,
        composed: true,
      }),
    );
  }

  private _onWindowToggle(entityId: string, checked: boolean) {
    const next = new Set(this.windowSensors);
    if (checked) next.add(entityId);
    else next.delete(entityId);
    this.dispatchEvent(
      new CustomEvent("sensor-changed", {
        detail: { key: "window_sensors", value: [...next] },
        bubbles: true,
        composed: true,
      }),
    );
  }

  private _renderCo2Settings(l: string) {
    if (!this.co2Sensor) return nothing;
    return html`<rs-number-field
      .label=${localize("sensors.air_threshold", l)}
      .info=${localize("sensors.co2_threshold_info", l)}
      suffix="ppm"
      .min=${MIN_CO2_THRESHOLD}
      .max=${MAX_CO2_THRESHOLD}
      .step=${1}
      .value=${this.co2Threshold}
      @value-changed=${(e: CustomEvent<{ value: number }>) =>
        this._fireSensorChanged("co2_threshold", e.detail.value)}
    ></rs-number-field>`;
  }

  /** In the sensor's own unit: VOC sensors report an index, ppb or µg/m³, no default fits all. */
  private _renderVocSettings(l: string) {
    if (!this.vocSensor) return nothing;
    const unit =
      (this.hass.states[this.vocSensor]?.attributes?.unit_of_measurement as string | undefined) ??
      "";
    // A plain field, not rs-number-field: that rounds to a step, the backend takes any value >= 0.001
    return html`<rs-field
      .info=${localize("sensors.voc_threshold_info", l)}
      .hint=${this.vocThreshold == null ? localize("sensors.voc_not_judged", l) : ""}
    >
      <ha-textfield
        type="number"
        min="0.001"
        step="any"
        .suffix=${unit}
        .label=${localize("sensors.air_threshold", l)}
        .value=${this.vocThreshold == null ? "" : String(this.vocThreshold)}
        @change=${(e: Event) => {
          const raw = (e.target as HTMLInputElement).value.trim();
          const v = Number(raw);
          this._fireSensorChanged("voc_threshold", raw === "" || !(v >= 0.001) ? null : v);
        }}
      ></ha-textfield>
    </rs-field>`;
  }

  private _fireSensorChanged(key: string, value: boolean | number | null) {
    this.dispatchEvent(
      new CustomEvent("sensor-changed", {
        detail: { key, value },
        bubbles: true,
        composed: true,
      }),
    );
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-sensor-section": RsSensorSection;
  }
}
