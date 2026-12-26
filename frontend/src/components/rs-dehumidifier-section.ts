/** Dedicated and shared humidity control, separate from thermal equipment. */
import { LitElement, html, css, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type {
  DehumidifierConfig,
  DehumidifierDeviceStatus,
  DehumidifierStatus,
  HomeAssistant,
  RoomConfig,
  Season,
} from "../types";
import { localize, type TranslationKey } from "../utils/localize";
import { getSelectValue, openEntityInfo } from "../utils/events";
import { inputStyles } from "../styles/input-styles";
import "./shared/rs-entity-picker-field";
import "./shared/rs-field";
import "./shared/rs-list-row";
import type { RsNumberField } from "./shared/rs-number-field";
import "./shared/rs-number-field";
import "./shared/rs-segmented";

export type HumiditySettings = Required<
  Pick<
    RoomConfig,
    | "humidity_comfort_enabled"
    | "humidity_target"
    | "humidity_tolerance"
    | "humidity_priority"
    | "humidity_season_targets"
  >
>;

/** A mold run lasts at least this long (MOLD_DEHUMIDIFIER_MIN_RUN_MINUTES in the backend). */
const MOLD_MIN_RUN = 20;
/** Lowest vacation start, and the start when only times are set (MOLD_SURFACE_RH_EARLY in the backend). */
const VACATION_START_RH = 65;
const MAX_VACATION_TIMES = 24;

const SEASONS: Season[] = ["winter", "spring", "summer", "autumn"];

@customElement("rs-dehumidifier-section")
export class RsDehumidifierSection extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ type: String }) public areaId = "";
  @property({ attribute: false }) public rooms: Record<string, RoomConfig> = {};
  @property({ attribute: false }) public config: DehumidifierConfig | null = null;
  @property({ attribute: false }) public live?: DehumidifierStatus;
  @property({ attribute: false }) public humidity!: HumiditySettings;
  @property({ type: Boolean }) public editing = false;
  @property({ type: Boolean }) public climateControlActive = true;
  @property({ type: Boolean }) public roomControlEnabled = true;
  @property({ type: Number }) public currentHumidity: number | null = null;
  @state() private _adopting = false;
  @state() private _laundryBusy = false;

  static styles = [
    inputStyles,
    css`
      :host {
        display: block;
      }
      .fields,
      .overview {
        display: grid;
        gap: 16px;
      }
      * {
        box-sizing: border-box;
      }
      .device,
      .room-summary {
        border: 1px solid var(--divider-color, rgba(128, 128, 128, 0.18));
        border-radius: 14px;
        padding: 16px;
        min-width: 0;
      }
      .panel {
        display: grid;
        gap: 14px;
      }
      .panel + .panel {
        border-top: 1px solid var(--divider-color, rgba(128, 128, 128, 0.16));
        padding-top: 16px;
      }
      /* switch rows reach the dialog/card edge like the other 2.0 rows */
      .panel > rs-list-row,
      .rooms {
        margin-inline: calc(-1 * var(--rs-space-4, 16px));
      }
      .device-icon {
        display: grid;
        place-items: center;
        flex-shrink: 0;
        width: 30px;
        height: 30px;
        border-radius: 9px;
        color: var(--primary-color);
        background: color-mix(in srgb, var(--primary-color) 10%, transparent);
        font-size: 12px;
        font-weight: 700;
      }
      h4 {
        margin: 0;
        font-size: 14px;
        font-weight: 600;
        color: var(--primary-text-color);
      }
      .eyebrow {
        display: block;
        color: var(--secondary-text-color);
        font-size: 12px;
        margin-bottom: 6px;
      }
      .room-summary {
        background: var(--secondary-background-color);
        display: grid;
        gap: 14px;
      }
      .summary-heading,
      .name,
      .summary-values {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
        flex-wrap: wrap;
      }
      .summary-values > div {
        flex: 1;
        min-width: 100px;
      }
      .metric {
        font-size: 28px;
        line-height: 1.2;
        font-weight: 600;
        letter-spacing: -0.04em;
        font-variant-numeric: tabular-nums;
      }
      .metric small {
        font-size: 16px;
        color: var(--secondary-text-color);
        margin-inline-start: 3px;
      }
      .badge {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        padding: 5px 9px;
        border-radius: 8px;
        font-size: 11px;
        line-height: 1.4;
        background: var(--secondary-background-color);
        color: var(--secondary-text-color);
      }
      .badge.active {
        color: var(--primary-color);
        background: color-mix(in srgb, var(--primary-color) 12%, transparent);
      }
      .badge.warning {
        color: var(--warning-color, #e99b22);
        background: color-mix(in srgb, var(--warning-color, #e99b22) 12%, transparent);
      }
      .device {
        display: grid;
        gap: 12px;
      }
      .device-identity {
        display: flex;
        align-items: center;
        gap: 10px;
        min-width: 0;
        flex: 1;
      }
      .device-icon {
        width: 38px;
        height: 38px;
        --mdc-icon-size: 22px;
      }
      .device-identity > div {
        min-width: 0;
      }
      .device-name {
        font-weight: 600;
        overflow-wrap: anywhere;
      }
      .chips {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
      }
      .chip {
        padding: 5px 9px;
        border: 1px solid var(--divider-color, rgba(128, 128, 128, 0.18));
        border-radius: 8px;
        font-size: 12px;
      }
      .chip.host {
        border-style: dashed;
        color: var(--primary-color);
      }
      .notice {
        display: flex;
        align-items: flex-start;
        gap: 10px;
        padding: 12px;
        border-radius: 10px;
        background: var(--secondary-background-color);
      }
      .notice ha-icon {
        --mdc-icon-size: 18px;
        flex-shrink: 0;
        color: var(--primary-color);
      }
      .notice.warning {
        border-inline-start: 3px solid var(--warning-color, #e99b22);
      }
      .notice strong {
        display: block;
        font-size: 12px;
        margin-bottom: 4px;
        color: var(--primary-text-color);
      }
      details {
        border-top: 1px solid var(--divider-color, rgba(128, 128, 128, 0.16));
        padding-top: 12px;
      }
      summary {
        cursor: pointer;
        color: var(--secondary-text-color);
        font-size: 13px;
        line-height: 1.6;
      }
      summary:focus-visible {
        outline: 2px solid var(--primary-color);
        outline-offset: 4px;
      }
      .details-body {
        display: grid;
        gap: 12px;
        padding-top: 14px;
      }
      .facts {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 12px;
        margin: 0;
      }
      dt {
        font-size: 12px;
        color: var(--secondary-text-color);
        margin-bottom: 4px;
      }
      dd {
        margin: 0;
        font-size: 16px;
        font-weight: 600;
      }
      .guide {
        margin: 0;
        padding-inline-start: 20px;
        display: grid;
        gap: 10px;
      }
      .numbers {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 140px), 1fr));
        gap: 12px;
      }
      .hint {
        color: var(--secondary-text-color);
        font-size: 13px;
        line-height: 1.5;
        margin: 0;
      }
      button {
        font: inherit;
        color: var(--primary-color);
        background: none;
        border: 0;
        cursor: pointer;
        padding: 4px 0;
        text-align: start;
      }
      button:focus-visible {
        outline: 2px solid var(--primary-color);
        outline-offset: 2px;
      }
      .configure {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        gap: 8px;
        justify-self: start;
        min-height: 44px;
        padding: 10px 14px;
        border: 1px solid var(--primary-color);
        border-radius: 10px;
      }
      .configure ha-icon {
        --mdc-icon-size: 18px;
      }
      .laundry-actions {
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
        margin-top: 8px;
      }
      label {
        display: flex;
        align-items: center;
        gap: 8px;
      }
      fieldset {
        border: 0;
        margin: 0;
        padding: 0;
      }
      @media (max-width: 480px) {
        .device,
        .room-summary {
          padding: 12px;
        }
      }
    `,
  ];

  private _label(key: TranslationKey) {
    return localize(key, this.hass.language);
  }

  private _roomName(id: string) {
    return this.rooms[id]?.display_name || this.hass.areas?.[id]?.name || id;
  }

  private _deviceChanged(config: DehumidifierConfig | null) {
    this.dispatchEvent(
      new CustomEvent("dehumidifier-changed", { detail: config, bubbles: true, composed: true }),
    );
  }

  private _humidityChanged(changes: Partial<HumiditySettings>) {
    this.dispatchEvent(
      new CustomEvent("humidity-changed", { detail: changes, bubbles: true, composed: true }),
    );
  }

  private _selectDevice(e: CustomEvent<string>) {
    e.stopPropagation();
    this._deviceChanged(
      e.detail
        ? {
            served_area_ids: [],
            mode: "auto",
            min_run_minutes: 5,
            min_off_minutes: 5,
            power_watts: 0,
            ...this.config,
            entity_id: e.detail,
          }
        : null,
    );
  }

  private _number(
    key: "min_run_minutes" | "min_off_minutes" | "power_watts" | "laundry_minutes",
    value: number,
  ) {
    if (this.config)
      this._deviceChanged(
        this._withVacationLimits({
          ...this.config,
          [key]: Math.max(
            key === "laundry_minutes" ? 1 : 0,
            Math.min(key === "power_watts" ? 100000 : 1440, value),
          ),
        }),
      );
  }

  /** Vacation figures the backend accepts: minutes fit a whole minimum run, the stop is below the start. */
  private _withVacationLimits(config: DehumidifierConfig): DehumidifierConfig {
    const changed = { ...config };
    const least = Math.ceil(Math.max(config.min_run_minutes, MOLD_MIN_RUN));
    // 0 minutes per day = never by itself
    if (changed.vacation_max_minutes)
      changed.vacation_max_minutes = Math.max(least, changed.vacation_max_minutes);
    if (changed.vacation_cycle_minutes != null)
      changed.vacation_cycle_minutes = Math.max(least, changed.vacation_cycle_minutes);
    if (changed.vacation_stop_rh != null)
      changed.vacation_stop_rh = Math.min(
        (changed.vacation_start_rh ?? VACATION_START_RH) - 1,
        changed.vacation_stop_rh,
      );
    return changed;
  }

  private _vacationNumber(
    config: DehumidifierConfig,
    key:
      | "vacation_start_rh"
      | "vacation_stop_rh"
      | "vacation_max_minutes"
      | "vacation_cycle_minutes",
    min: number,
    max: number,
    suffix: string,
  ) {
    return html`<rs-number-field
      allow-empty
      .hass=${this.hass}
      .label=${this._label(`dehumidifier.${key}`)}
      .value=${config[key] ?? null}
      .min=${min}
      .max=${max}
      .step=${1}
      .suffix=${suffix}
      @value-changed=${(e: CustomEvent<{ value: number | null }>) => {
        const changed = this._withVacationLimits({ ...config, [key]: e.detail.value ?? undefined });
        // Moved back to the value it had, nothing re-renders: make the field drop the entry
        const field = e.currentTarget as RsNumberField;
        field.value = changed[key] ?? null;
        field.requestUpdate("value", e.detail.value);
        this._deviceChanged(changed);
      }}
    ></rs-number-field>`;
  }

  /** One field per start time and an empty one to add the next; an emptied field goes away. */
  private _vacationTimes(config: DehumidifierConfig) {
    const times = config.vacation_times ?? [];
    const shown = times.length < MAX_VACATION_TIMES ? [...times, ""] : times;
    return shown.map(
      (time, i) =>
        html`<ha-textfield
          type="time"
          .label=${time
            ? `${this._label("dehumidifier.vacation_time")} ${i + 1}`
            : this._label("dehumidifier.vacation_time_add")}
          .value=${time}
          @change=${(e: Event) => {
            const field = e.target as HTMLInputElement;
            const next = [...times];
            if (field.value) next[i] = field.value.slice(0, 5);
            else next.splice(i, 1);
            field.value = next[i] ?? ""; // the next one moves up, also when it is the same time
            this._deviceChanged({ ...config, vacation_times: next.length ? next : undefined });
          }}
        ></ha-textfield>`,
    );
  }

  private _vacationFields(config: DehumidifierConfig) {
    const device = this.live?.devices.find((d) => d.entity_id === config.entity_id);
    return html`${this._heading("vacation.room_title")}
      <div class="numbers">
        ${this._vacationNumber(config, "vacation_start_rh", VACATION_START_RH, 90, "%")}
        ${this._vacationNumber(config, "vacation_stop_rh", 45, 89, "%")}
        ${this._vacationNumber(config, "vacation_max_minutes", 0, 1440, "min")}
      </div>
      <p class="hint">${this._label("dehumidifier.vacation_hint")}</p>
      <div class="numbers">
        ${this._vacationTimes(config)}
        ${this._vacationNumber(config, "vacation_cycle_minutes", MOLD_MIN_RUN, 1440, "min")}
      </div>
      <p class="hint">${this._label("dehumidifier.vacation_times_hint")}</p>
      ${config.mode === "manual"
        ? html`<p class="hint">${this._label("dehumidifier.vacation_manual")}</p>`
        : device
          ? this._vacationStatus(device)
          : nothing}`;
  }

  private _vacationStatus(device: DehumidifierDeviceStatus) {
    const max = device.vacation?.max_minutes;
    if (!max) return nothing;
    return html`<p class="hint">
      ${localize("dehumidifier.vacation_status", this.hass.language, {
        ran: device.today?.run_min ?? 0,
        max,
      })}
    </p>`;
  }

  private _laundrySettings(config: DehumidifierConfig) {
    const modes = this._availableModes();
    return html`<details>
      <summary>${this._label("dehumidifier.laundry")}</summary>
      <div class="details-body">
        <p class="hint">${this._label("dehumidifier.laundry_hint")}</p>
        ${modes.length
          ? html`<ha-select
              .label=${this._label("dehumidifier.laundry_mode")}
              .value=${config.laundry_mode ?? ""}
              .options=${[
                { value: "", label: this._label("dehumidifier.start_mode_keep") },
                ...modes.map((mode) => ({ value: mode, label: mode })),
              ]}
              @selected=${(e: Event) => {
                const value = getSelectValue(e);
                if (value !== (config.laundry_mode ?? ""))
                  this._deviceChanged({ ...config, laundry_mode: value });
              }}
              @closed=${(e: Event) => e.stopPropagation()}
              fixedMenuPosition
              style="width: 100%;"
            ></ha-select>`
          : nothing}
        ${config.fan_entity
          ? html`<ha-select
              .label=${this._label("dehumidifier.laundry_fan_speed")}
              .value=${config.laundry_fan_speed ?? "high"}
              .options=${["low", "medium", "high"].map((value) => ({ value, label: value }))}
              @selected=${(e: Event) => {
                const value = getSelectValue(e);
                if (
                  (value === "low" || value === "medium" || value === "high") &&
                  value !== (config.laundry_fan_speed ?? "high")
                )
                  this._deviceChanged({ ...config, laundry_fan_speed: value });
              }}
              @closed=${(e: Event) => e.stopPropagation()}
              fixedMenuPosition
              style="width: 100%;"
            ></ha-select>`
          : nothing}
        <div class="numbers">
          <rs-number-field
            .label=${this._label("dehumidifier.laundry_minutes")}
            .value=${config.laundry_minutes ?? 180}
            .min=${1}
            .max=${1440}
            .step=${15}
            .suffix=${"min"}
            @value-changed=${(e: CustomEvent<{ value: number }>) =>
              this._number("laundry_minutes", e.detail.value)}
          ></rs-number-field>
        </div>
      </div>
    </details>`;
  }

  private async _laundry(entityId: string, action: "start" | "stop", minutes?: number) {
    this._laundryBusy = true;
    try {
      await this.hass.callWS({
        type: "roommind/dehumidifier/laundry",
        entity_id: entityId,
        action,
        ...(minutes ? { minutes } : {}),
      });
    } catch {
      /* the next status refresh shows whether the laundry run changed */
    } finally {
      this._laundryBusy = false;
    }
  }

  private _time(seconds: number) {
    return new Date(seconds * 1000).toLocaleTimeString(this.hass.language, {
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  private _laundryView(device: DehumidifierDeviceStatus) {
    if (!device.available && device.laundry_until == null) return nothing;
    if (device.laundry_until == null)
      return html`<button
        class="configure"
        type="button"
        ?disabled=${this._laundryBusy}
        @click=${() => this._laundry(device.entity_id, "start")}
      >
        <ha-icon icon="mdi:tshirt-crew-outline"></ha-icon>
        ${this._label("dehumidifier.laundry_start")}
      </button>`;
    return html`<div class="notice" role="status">
      <ha-icon icon="mdi:tshirt-crew-outline"></ha-icon>
      <div>
        <strong
          >${localize("dehumidifier.laundry_until", this.hass.language, {
            time: this._time(device.laundry_until),
          })}</strong
        >
        <p class="hint">${this._label("dehumidifier.laundry_running_hint")}</p>
        <div class="laundry-actions">
          <button
            class="configure"
            type="button"
            ?disabled=${this._laundryBusy}
            @click=${() => this._laundry(device.entity_id, "start", 60)}
          >
            <ha-icon icon="mdi:timer-plus-outline"></ha-icon>
            ${this._label("dehumidifier.laundry_extend")}
          </button>
          <button
            class="configure"
            type="button"
            ?disabled=${this._laundryBusy}
            @click=${() => this._laundry(device.entity_id, "stop")}
          >
            <ha-icon icon="mdi:stop"></ha-icon>
            ${this._label("dehumidifier.laundry_stop")}
          </button>
        </div>
      </div>
    </div>`;
  }

  private _reasonLabel(reason: string | null | undefined) {
    return reason
      ? localize(`dehumidifier.why_${reason}` as TranslationKey, this.hass.language)
      : "–";
  }

  private _usageView(device: DehumidifierDeviceStatus) {
    const day = device.today;
    if (!day && !device.start_reason && !device.stop_reason) return nothing;
    const hours = (minutes: number) => `${(minutes / 60).toFixed(1)} h`;
    return html`<details>
      <summary>${this._label("dehumidifier.usage")}</summary>
      <div class="details-body">
        <dl class="facts">
          <div>
            <dt>${this._label("dehumidifier.last_start")}</dt>
            <dd>${this._reasonLabel(device.start_reason)}</dd>
          </div>
          <div>
            <dt>${this._label("dehumidifier.last_stop")}</dt>
            <dd>${this._reasonLabel(device.stop_reason)}</dd>
          </div>
          ${day
            ? html`<div>
                  <dt>${this._label("dehumidifier.usage_runtime")}</dt>
                  <dd>${hours(day.run_min)}</dd>
                </div>
                <div>
                  <dt>${this._label("dehumidifier.usage_night")}</dt>
                  <dd>${hours(day.night_min)}</dd>
                </div>
                <div>
                  <dt>${this._label("dehumidifier.usage_cycles")}</dt>
                  <dd>${day.cycles}</dd>
                </div>
                ${day.energy && day.energy_wh != null
                  ? html`<div>
                      <dt>${this._label("dehumidifier.usage_energy")}</dt>
                      <dd>
                        ${(day.energy_wh / 1000).toFixed(2)} kWh
                        (${this._label(
                          day.energy === "measured"
                            ? "dehumidifier.power_measured"
                            : "dehumidifier.usage_estimated",
                        )})
                      </dd>
                    </div>`
                  : nothing}`
            : nothing}
          ${device.yesterday
            ? html`<div>
                <dt>${this._label("dehumidifier.usage_yesterday")}</dt>
                <dd>
                  ${hours(device.yesterday.run_min)} · ${device.yesterday.cycles}
                  ${this._label("dehumidifier.usage_cycles_short")}
                </dd>
              </div>`
            : nothing}
        </dl>
      </div>
    </details>`;
  }

  /** Native modes the selected humidifier reports, for the start mode picker. */
  private _availableModes(): string[] {
    const entityId = this.config?.entity_id ?? "";
    if (!entityId.startsWith("humidifier.")) return [];
    const modes = this.hass.states?.[entityId]?.attributes?.available_modes;
    return Array.isArray(modes) ? modes.map(String) : [];
  }

  private _seasonTargetsEnabled() {
    return Object.values(this.humidity.humidity_season_targets ?? {}).some((v) => v != null);
  }

  private _toggleSeasonTargets(enabled: boolean) {
    const base = this.humidity.humidity_target;
    this._humidityChanged({
      humidity_season_targets: enabled
        ? Object.fromEntries(SEASONS.map((season) => [season, base]))
        : {},
    });
  }

  private _seasonTarget(season: Season, value: number) {
    this._humidityChanged({
      humidity_season_targets: {
        ...this.humidity.humidity_season_targets,
        [season]: Math.max(30, Math.min(80, value)),
      },
    });
  }

  private _startModePicker(config: DehumidifierConfig) {
    const modes = this._availableModes();
    if (config.mode !== "auto" || !modes.length) return nothing;
    return html`<ha-select
        .label=${this._label("dehumidifier.start_mode")}
        .value=${config.start_mode ?? ""}
        .options=${[
          { value: "", label: this._label("dehumidifier.start_mode_keep") },
          ...modes.map((mode) => ({ value: mode, label: mode })),
        ]}
        @selected=${(e: Event) => {
          const value = getSelectValue(e);
          if (value !== (config.start_mode ?? ""))
            this._deviceChanged({ ...config, start_mode: value });
        }}
        @closed=${(e: Event) => e.stopPropagation()}
        fixedMenuPosition
        style="width: 100%;"
      ></ha-select>
      <p class="hint">${this._label("dehumidifier.start_mode_hint")}</p>`;
  }

  private _seasonTargetFields() {
    const enabled = this._seasonTargetsEnabled();
    return html`<rs-list-row
        switch
        wrap
        .heading=${this._label("dehumidifier.season_targets")}
        .secondary=${this._label("dehumidifier.season_targets_hint")}
        .checked=${enabled}
        @toggle-changed=${(e: CustomEvent<boolean>) => this._toggleSeasonTargets(e.detail)}
      ></rs-list-row>
      ${enabled
        ? html`<div class="numbers">
            ${SEASONS.map(
              (season) =>
                html`<rs-number-field
                  .label=${this._label(`dehumidifier.season_${season}`)}
                  .value=${this.humidity.humidity_season_targets?.[season] ??
                  this.humidity.humidity_target}
                  .min=${30}
                  .max=${80}
                  .step=${1}
                  suffix="%"
                  @value-changed=${(e: CustomEvent<{ value: number }>) =>
                    this._seasonTarget(season, e.detail.value)}
                ></rs-number-field>`,
            )}
          </div>`
        : nothing}`;
  }

  private _heading(title: TranslationKey) {
    return html`<h4>${this._label(title)}</h4>`;
  }

  /** A choice of fixed options (mode, priority); the picked option's explanation below it. */
  private _choices<T extends string>(
    title: TranslationKey,
    options: readonly T[],
    value: T,
    labelKey: (option: T) => TranslationKey,
    hintKey: (option: T) => TranslationKey,
    pick: (option: T) => void,
  ) {
    return html`<rs-field .label=${this._label(title)} .hint=${this._label(hintKey(value))}>
      <rs-segmented
        wrap
        .label=${this._label(title)}
        .options=${options.map((option) => ({
          value: option,
          label: this._label(labelKey(option)),
        }))}
        .value=${value}
        @value-changed=${(e: CustomEvent<{ value: string }>) => {
          e.stopPropagation();
          pick(e.detail.value as T);
        }}
      ></rs-segmented>
    </rs-field>`;
  }

  private _disabledNotice(room: string) {
    return html`<div class="notice warning" role="status">
      <ha-icon icon="mdi:pause-circle-outline"></ha-icon>
      <div>
        <strong>${this._label("dehumidifier.reason_disabled")}</strong>
        <p class="hint">${localize("dehumidifier.disabled_hint", this.hass.language, { room })}</p>
      </div>
    </div>`;
  }

  private _guide() {
    return html`<details>
      <summary>${this._label("dehumidifier.how_it_works")}</summary>
      <ol class="details-body guide hint">
        <li>${this._label("dehumidifier.guide_device")}</li>
        <li>${this._label("dehumidifier.guide_comfort")}</li>
        <li>${this._label("dehumidifier.guide_shared")}</li>
      </ol>
    </details>`;
  }

  render() {
    if (!this.editing) return this._view();
    const config = this.config;
    const sharedDevices = (this.live?.devices ?? []).filter((d) => d.owner_area_id !== this.areaId);
    return html`<div class="fields">
      <p class="hint">${this._label("dehumidifier.intro")}</p>
      ${this._guide()}
      ${!this.climateControlActive || (config && !this.roomControlEnabled)
        ? this._disabledNotice(this._roomName(this.areaId))
        : nothing}
      <section class="panel">
        <rs-entity-picker-field
          .hass=${this.hass}
          .label=${this._label("dehumidifier.device")}
          .value=${config?.entity_id ?? ""}
          .includeDomains=${["humidifier", "switch"]}
          @value-changed=${this._selectDevice}
        ></rs-entity-picker-field>
        <p class="hint">${this._label("dehumidifier.device_hint")}</p>
        ${config
          ? html`<rs-entity-picker-field
                .hass=${this.hass}
                .label=${this._label("dehumidifier.tank_sensor")}
                .value=${config.tank_full_entity ?? ""}
                .includeDomains=${["binary_sensor"]}
                @value-changed=${(e: CustomEvent<string>) => {
                  e.stopPropagation();
                  this._deviceChanged({ ...config, tank_full_entity: e.detail || undefined });
                }}
              ></rs-entity-picker-field>
              <p class="hint">${this._label("dehumidifier.tank_sensor_hint")}</p>
              <rs-entity-picker-field
                .hass=${this.hass}
                .label=${this._label("dehumidifier.fan_entity")}
                .value=${config.fan_entity ?? ""}
                .includeDomains=${["select"]}
                @value-changed=${(e: CustomEvent<string>) => {
                  e.stopPropagation();
                  this._deviceChanged({ ...config, fan_entity: e.detail || undefined });
                }}
              ></rs-entity-picker-field>
              <p class="hint">${this._label("dehumidifier.fan_entity_hint")}</p>
              <rs-entity-picker-field
                .hass=${this.hass}
                .label=${this._label("dehumidifier.power_entity")}
                .value=${config.power_entity ?? ""}
                .includeDomains=${["sensor"]}
                .entityFilter=${(e: { attributes: Record<string, unknown> }) =>
                  e.attributes.device_class === "power" ||
                  ["W", "kW"].includes(String(e.attributes.unit_of_measurement))}
                @value-changed=${(e: CustomEvent<string>) => {
                  e.stopPropagation();
                  this._deviceChanged({ ...config, power_entity: e.detail || undefined });
                }}
              ></rs-entity-picker-field>
              <p class="hint">${this._label("dehumidifier.power_entity_hint")}</p>`
          : nothing}
        ${!config && sharedDevices.length
          ? html`<div class="notice">
              <ha-icon icon="mdi:home-group"></ha-icon>
              <div>
                <strong>${this._label("dehumidifier.shared_available")}</strong>
                <p class="hint">
                  ${sharedDevices.map((d) => this._roomName(d.owner_area_id)).join(", ")}.
                  ${this._label("dehumidifier.shared_available_hint")}
                </p>
              </div>
            </div>`
          : nothing}
        ${config
          ? html`
              ${this._choices(
                "dehumidifier.mode",
                ["auto", "manual"] as const,
                config.mode,
                (mode) => `dehumidifier.${mode}`,
                (mode) =>
                  mode === "auto" ? "dehumidifier.auto_hint" : "dehumidifier.manual_option_hint",
                (mode) => this._deviceChanged({ ...config, mode }),
              )}
              ${this._startModePicker(config)}
              ${config.mode === "auto" && config.fan_entity
                ? html`<ha-select
                      .label=${this._label("dehumidifier.max_fan_speed")}
                      .value=${config.max_fan_speed ?? "high"}
                      .options=${["low", "medium", "high"].map((value) => ({
                        value,
                        label: value,
                      }))}
                      @selected=${(e: Event) => {
                        const value = getSelectValue(e);
                        if (
                          (value === "low" || value === "medium" || value === "high") &&
                          value !== (config.max_fan_speed ?? "high")
                        )
                          this._deviceChanged({ ...config, max_fan_speed: value });
                      }}
                      @closed=${(e: Event) => e.stopPropagation()}
                      fixedMenuPosition
                      style="width: 100%;"
                    ></ha-select>
                    <p class="hint">${this._label("dehumidifier.max_fan_speed_hint")}</p>
                    <rs-entity-picker-field
                      .hass=${this.hass}
                      .label=${this._label("dehumidifier.quiet_media_player")}
                      .value=${config.quiet_media_player ?? ""}
                      .includeDomains=${["media_player"]}
                      @value-changed=${(e: CustomEvent<string>) => {
                        e.stopPropagation();
                        this._deviceChanged({
                          ...config,
                          quiet_media_player: e.detail || undefined,
                        });
                      }}
                    ></rs-entity-picker-field>
                    <p class="hint">${this._label("dehumidifier.quiet_media_player_hint")}</p>`
                : nothing}
            `
          : nothing}
      </section>
      ${config
        ? html`<section class="panel">
            ${this._heading("dehumidifier.served_rooms")}
            <p class="hint">${this._label("dehumidifier.coverage_hint")}</p>
            <div class="chips">
              <span class="chip host"
                >${this._roomName(this.areaId)} · ${this._label("dehumidifier.host_room")}</span
              >
            </div>
            <fieldset>
              <legend class="eyebrow">${this._label("dehumidifier.additional_rooms")}</legend>
              <div class="rooms">
                ${Object.entries(this.rooms)
                  .filter(([id, r]) => id !== this.areaId && !r.is_outdoor)
                  .map(
                    ([id]) =>
                      html`<rs-list-row
                        switch
                        icon="mdi:door"
                        .heading=${this._roomName(id)}
                        .checked=${config.served_area_ids.includes(id)}
                        @toggle-changed=${(e: CustomEvent<boolean>) => {
                          const selected = e.detail;
                          this._deviceChanged({
                            ...config,
                            served_area_ids: selected
                              ? [...new Set([...config.served_area_ids, id])]
                              : config.served_area_ids.filter((a) => a !== id),
                          });
                        }}
                      ></rs-list-row>`,
                  )}
              </div>
            </fieldset>
            ${config.served_area_ids.length
              ? html`<p class="hint">${this._label("dehumidifier.shared_hint")}</p>`
              : nothing}
          </section>`
        : nothing}
      <section class="panel">
        ${this._heading("dehumidifier.room_comfort")}
        <rs-list-row
          switch
          wrap
          .heading=${this._label("dehumidifier.comfort")}
          .secondary=${this._label("dehumidifier.comfort_hint")}
          .checked=${this.humidity.humidity_comfort_enabled}
          @toggle-changed=${(e: CustomEvent<boolean>) =>
            this._humidityChanged({ humidity_comfort_enabled: e.detail })}
        ></rs-list-row>
        <div class="numbers">
          <rs-number-field
            .label=${this._label("dehumidifier.target")}
            .value=${this.humidity.humidity_target}
            .min=${30}
            .max=${80}
            .step=${1}
            suffix="%"
            @value-changed=${(e: CustomEvent<{ value: number }>) =>
              this._humidityChanged({
                humidity_target: Math.max(30, Math.min(80, e.detail.value)),
              })}
          ></rs-number-field>
          <rs-number-field
            .label=${this._label("dehumidifier.tolerance")}
            .value=${this.humidity.humidity_tolerance}
            .min=${0}
            .max=${20}
            .step=${1}
            suffix="%"
            @value-changed=${(e: CustomEvent<{ value: number }>) =>
              this._humidityChanged({
                humidity_tolerance: Math.max(0, Math.min(20, e.detail.value)),
              })}
          ></rs-number-field>
        </div>
        <p class="hint">${this._label("dehumidifier.tolerance_hint")}</p>
        ${this._seasonTargetFields()}
        ${this._choices(
          "dehumidifier.priority",
          ["comfort", "balanced", "energy"] as const,
          this.humidity.humidity_priority,
          (priority) => `dehumidifier.priority_${priority}`,
          (priority) => `dehumidifier.priority_${priority}_hint`,
          (priority) => this._humidityChanged({ humidity_priority: priority }),
        )}
      </section>
      ${config
        ? html`<details>
              <summary>${this._label("dehumidifier.protections")}</summary>
              <div class="details-body">
                <p class="hint">${this._label("dehumidifier.timing_hint")}</p>
                <div class="numbers">
                  ${(["min_run_minutes", "min_off_minutes", "power_watts"] as const).map(
                    (key) =>
                      html`<rs-number-field
                        .label=${this._label(`dehumidifier.${key}`)}
                        .value=${config[key]}
                        .min=${0}
                        .max=${key === "power_watts" ? 100000 : 1440}
                        .step=${1}
                        .suffix=${key === "power_watts" ? "W" : "min"}
                        @value-changed=${(e: CustomEvent<{ value: number }>) =>
                          this._number(key, e.detail.value)}
                      ></rs-number-field>`,
                  )}
                </div>
                <p class="hint">${this._label("dehumidifier.power_hint")}</p>
                ${this._vacationFields(config)}
              </div>
            </details>
            ${this._laundrySettings(config)}`
        : nothing}
    </div>`;
  }

  private async _adopt(entityId: string) {
    this._adopting = true;
    try {
      await this.hass.callWS({ type: "roommind/dehumidifier/adopt", entity_id: entityId });
    } catch {
      /* the next status refresh shows whether the device is still manual */
    } finally {
      this._adopting = false;
    }
  }

  private _deviceView(device: DehumidifierDeviceStatus) {
    const shared = device.served_area_ids.length > 1;
    const stateLabel = !device.available
      ? "dehumidifier.reason_unavailable"
      : device.state !== "on"
        ? "dehumidifier.off"
        : device.action === "drying"
          ? "dehumidifier.drying"
          : device.action === "idle"
            ? "dehumidifier.idle"
            : "dehumidifier.on";
    return html`<div class="device">
      <div class="name">
        <div class="device-identity">
          <ha-icon class="device-icon" icon="mdi:air-humidifier"></ha-icon>
          <div>
            <button
              type="button"
              class="device-name"
              @click=${() => openEntityInfo(this, device.entity_id)}
            >
              ${this.hass.states[device.entity_id]?.attributes.friendly_name ?? device.entity_id}
            </button>
            <p class="hint">
              ${this._label("dehumidifier.host")}: ${this._roomName(device.owner_area_id)}
            </p>
          </div>
        </div>
        <span class="badge ${device.available && device.state === "on" ? "active" : ""}"
          >${this._label(stateLabel)}</span
        >
      </div>
      <div>
        <span class="eyebrow"
          >${this._label(shared ? "dehumidifier.shared_device" : "dehumidifier.local_device")}</span
        >
        <div class="chips">
          ${device.served_area_ids.map(
            (id) =>
              html`<span class="chip ${id === device.owner_area_id ? "host" : ""}"
                >${this._roomName(id)}</span
              >`,
          )}
        </div>
      </div>
      ${device.reason === "disabled"
        ? this._disabledNotice(this._roomName(device.owner_area_id))
        : device.reason
          ? html`<div
              class="notice ${device.reason === "unavailable" || device.reason === "error"
                ? "warning"
                : ""}"
            >
              <ha-icon
                icon=${device.reason === "manual" ||
                device.reason === "manual_override" ||
                device.reason === "user_off"
                  ? "mdi:hand-back-right-outline"
                  : "mdi:pause-circle-outline"}
              ></ha-icon>
              <div>
                <strong>${this._label(`dehumidifier.reason_${device.reason}`)}</strong>
                ${device.reason === "manual"
                  ? html`<p class="hint">${this._label("dehumidifier.manual_hint")}</p>
                      ${device.mode !== "manual" && device.available
                        ? html`<button
                            class="configure"
                            type="button"
                            ?disabled=${this._adopting}
                            @click=${() => this._adopt(device.entity_id)}
                          >
                            <ha-icon icon="mdi:robot"></ha-icon>
                            ${this._label("dehumidifier.adopt")}
                          </button>`
                        : nothing}`
                  : device.reason === "overdry"
                    ? html`<p class="hint">
                        ${device.overdry_until != null
                          ? localize("dehumidifier.overdry_hint", this.hass.language, {
                              time: this._time(device.overdry_until),
                            })
                          : this._label("dehumidifier.overdry_hint_air")}
                      </p>`
                    : device.reason === "user_off" && device.user_off_until != null
                      ? html`<p class="hint">
                          ${localize("dehumidifier.user_off_hint", this.hass.language, {
                            time: new Date(device.user_off_until * 1000).toLocaleTimeString(
                              this.hass.language,
                              {
                                hour: "2-digit",
                                minute: "2-digit",
                              },
                            ),
                          })}
                        </p>`
                      : nothing}
              </div>
            </div>`
          : device.state === "off" && !device.requested
            ? html`<p class="hint">${this._label("dehumidifier.waiting_hint")}</p>`
            : nothing}
      ${device.commanded != null &&
      (device.commanded ? device.state !== "on" : device.state === "on")
        ? html`<p class="hint">
            ${this._label(
              device.commanded ? "dehumidifier.command_on" : "dehumidifier.command_off",
            )}
          </p>`
        : nothing}
      ${this.live?.assigned_entity_id === device.entity_id
        ? html`<p class="hint">${this._label("dehumidifier.assigned")}</p>`
        : nothing}
      ${device.pending_rooms.length
        ? html`<p class="hint">
            ${this._label("dehumidifier.requests")}:
            ${device.pending_rooms.map((id) => this._roomName(id)).join(", ")}
          </p>`
        : nothing}
      ${device.fan_speed
        ? html`<p class="hint">${this._label("dehumidifier.fan_speed")}: ${device.fan_speed}</p>`
        : nothing}
      ${device.quiet && device.state === "on" && device.reason !== "manual"
        ? html`<p class="hint">${this._label("dehumidifier.quiet_active")}</p>`
        : nothing}
      ${device.forecast_minutes && Object.keys(device.forecast_minutes).length
        ? html`<p class="hint">
            ${this._label("dehumidifier.forecast")}:
            ${Object.entries(device.forecast_minutes)
              .map(
                ([id, m]) =>
                  `${this._roomName(id)} ${m == null ? this._label("dehumidifier.forecast_over") : m === 0 ? "✓" : `${m} min`}`,
              )
              .join(", ")}
            ${device.forecast_power_w
              ? ` · ${device.forecast_power_w} W${device.state === "on" && device.measured_power_w != null ? ` (${this._label("dehumidifier.power_measured")})` : ""}`
              : ""}
            ${device.forecast_heat_c ? ` · +${device.forecast_heat_c} °C` : ""}
            ${device.forecast_learned ? "" : ` (${this._label("dehumidifier.forecast_estimate")})`}
          </p>`
        : nothing}
      ${device.forecast_unreachable
        ? html`<div class="notice" role="status">
            <ha-icon icon="mdi:alert-outline"></ha-icon>
            <div>${this._label("dehumidifier.forecast_unreachable")}</div>
          </div>`
        : nothing}
      ${this._vacationStatus(device)} ${this._laundryView(device)} ${this._usageView(device)}
      ${device.last_run
        ? html`<p class="hint">
            ${this._label("dehumidifier.last_run")}: ${Math.round(device.last_run.predicted)} /
            ${Math.round(device.last_run.actual)} min
          </p>`
        : nothing}
      ${device.target_humidity != null || device.humidity_floor != null
        ? html`<details>
            <summary>${this._label("dehumidifier.device_details")}</summary>
            <div class="details-body">
              <dl class="facts">
                ${device.target_humidity != null
                  ? html`<div>
                      <dt>${this._label("dehumidifier.device_target")}</dt>
                      <dd>${device.target_humidity}%</dd>
                    </div>`
                  : nothing}
                ${device.humidity_floor != null
                  ? html`<div>
                      <dt>${this._label("dehumidifier.floor")}</dt>
                      <dd>${device.humidity_floor}%</dd>
                    </div>`
                  : nothing}
              </dl>
              ${shared
                ? html`<p class="hint">${this._label("dehumidifier.device_target_hint")}</p>`
                : nothing}
            </div>
          </details>`
        : nothing}
    </div>`;
  }

  private _view() {
    const devices = this.live?.devices ?? [];
    return html`<div class="overview">
      <div class="room-summary">
        <div class="summary-heading">
          <h4>${this._label("dehumidifier.room_comfort")}</h4>
          <span class="badge ${this.humidity.humidity_comfort_enabled ? "active" : ""}"
            >${this._label(
              this.humidity.humidity_comfort_enabled
                ? "dehumidifier.comfort_enabled"
                : "dehumidifier.comfort_disabled",
            )}</span
          >
        </div>
        <div class="summary-values">
          ${this.currentHumidity != null
            ? html`<div>
                <span class="eyebrow">${this._label("dehumidifier.measured")}</span
                ><span class="metric">${Math.round(this.currentHumidity)}<small>%</small></span>
              </div>`
            : nothing}
          <div>
            <span class="eyebrow">${this._label("dehumidifier.target")}</span
            ><span class="metric">${this.humidity.humidity_target}<small>%</small></span>
          </div>
        </div>
        ${!this.humidity.humidity_comfort_enabled
          ? html`<p class="hint">${this._label("dehumidifier.comfort_off_hint")}</p>`
          : this._seasonTargetsEnabled()
            ? html`<p class="hint">${this._label("dehumidifier.season_targets_active")}</p>`
            : nothing}
      </div>
      ${!devices.length
        ? html`<div class="notice">
            <ha-icon icon="mdi:air-humidifier"></ha-icon>
            <p class="hint">
              ${this._label(this.config ? "dehumidifier.status_pending" : "dehumidifier.empty")}
            </p>
          </div>`
        : nothing}
      ${devices.map((device) => this._deviceView(device))}
      ${this.live?.request
        ? html`<p class="hint">
            ${this._label(
              this.live.request === "mold"
                ? "dehumidifier.request_mold"
                : "dehumidifier.request_comfort",
            )}
          </p>`
        : nothing}
      <button
        class="configure"
        type="button"
        @click=${() =>
          this.dispatchEvent(new CustomEvent("edit-click", { bubbles: true, composed: true }))}
      >
        <ha-icon icon=${this.config || devices.length ? "mdi:tune-variant" : "mdi:plus"}></ha-icon>
        ${this._label(
          this.config || devices.length ? "dehumidifier.configure" : "dehumidifier.add",
        )}
      </button>
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-dehumidifier-section": RsDehumidifierSection;
  }
}
