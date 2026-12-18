/**
 * rs-adaptive-comfort-section – A room's part in Adaptive Thermal Comfort, inside the comfort
 * card: follow the house, on or off, how sensitive the room is and where its windows face; the
 * room's own maximum and wall sensor under "More". Below, what the estimate says now, with the
 * figures behind it on request. Fires `adaptive-changed` with all the room's values.
 */
import { LitElement, html, css, nothing } from "lit";
import { customElement, property } from "lit/decorators.js";
import type { HassEntity, HomeAssistant } from "../types";
import { localize, type TranslationKey } from "../utils/localize";
import { formatNumber, formatPercent } from "../utils/format";
import { formatTempLocale, tempUnit } from "../utils/temperature";
import {
  EXPOSURES,
  ROOM_ADAPTIVE_DEFAULTS,
  adaptiveStatus,
  signedDelta,
  suppressionText,
  toggleExposure,
  type AdaptiveEstimate,
  type Exposure,
  type RoomAdaptiveSettings,
} from "../utils/adaptive-comfort";
import { inputStyles } from "../styles/input-styles";
import { tokens } from "../styles/tokens";
import "./shared/rs-field";
import "./shared/rs-list-row";
import "./shared/rs-number-field";
import "./shared/rs-segmented";

const SENSITIVITY: Array<[string, number]> = [
  ["low", 0.5],
  ["normal", 1.0],
  ["high", 1.5],
];

@customElement("rs-adaptive-comfort-section")
export class RsAdaptiveComfortSection extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public settings: RoomAdaptiveSettings = ROOM_ADAPTIVE_DEFAULTS;
  /** The backend's estimate of the last cycle; null while the feature is off for the room. */
  @property({ attribute: false }) public estimate: AdaptiveEstimate | null = null;
  @property({ attribute: false }) public currentTemp: number | null = null;

  static styles = [
    tokens,
    inputStyles,
    css`
      :host {
        display: block;
        margin-top: var(--rs-space-4);
        padding-top: var(--rs-space-4);
        border-top: 1px solid var(--divider-color);
      }
      .stack {
        display: flex;
        flex-direction: column;
        gap: var(--rs-space-4);
      }
      .status {
        margin-inline: calc(-1 * var(--rs-space-4));
      }
      details {
        font-size: var(--rs-font-md);
      }
      summary {
        cursor: pointer;
        color: var(--secondary-text-color);
        padding: var(--rs-space-1) 0;
      }
      summary:focus-visible {
        outline: 2px solid var(--primary-color);
        border-radius: 4px;
      }
      details[open] > :not(summary) {
        margin-top: var(--rs-space-3);
      }
      dl {
        display: grid;
        grid-template-columns: minmax(0, 1fr) auto;
        gap: 6px var(--rs-space-4);
        margin: 0;
        font-variant-numeric: tabular-nums;
      }
      dt {
        color: var(--secondary-text-color);
      }
      dd {
        margin: 0;
        text-align: end;
      }
      .note {
        margin: var(--rs-space-3) 0 0;
        font-size: var(--rs-font-sm);
        line-height: 1.4;
        color: var(--secondary-text-color);
      }
    `,
  ];

  private _set<K extends keyof RoomAdaptiveSettings>(key: K, value: RoomAdaptiveSettings[K]) {
    if (this.settings[key] === value) return;
    this.settings = { ...this.settings, [key]: value };
    this.dispatchEvent(
      new CustomEvent("adaptive-changed", { detail: this.settings, bubbles: true, composed: true }),
    );
  }

  private get _l(): string {
    return this.hass.language;
  }

  render() {
    const l = this._l;
    const s = this.settings;
    return html`<div class="stack">
      <rs-field
        .label=${localize("adaptive.title", l)}
        .info=${localize("adaptive.room_info", l)}
        .hint=${localize(`adaptive.mode_hint.${s.adaptive_comfort_mode}`, l)}
      >
        <rs-segmented
          .label=${localize("adaptive.title", l)}
          .options=${(["global", "on", "off"] as const).map((mode) => ({
            value: mode,
            label: localize(`adaptive.mode.${mode}`, l),
          }))}
          .value=${s.adaptive_comfort_mode}
          @value-changed=${(
            e: CustomEvent<{ value: RoomAdaptiveSettings["adaptive_comfort_mode"] }>,
          ) => this._set("adaptive_comfort_mode", e.detail.value)}
        ></rs-segmented>
      </rs-field>
      ${s.adaptive_comfort_mode === "off" ? nothing : this._renderOptions()}
      ${this.estimate ? this._renderEstimate(this.estimate) : nothing}
    </div>`;
  }

  private _renderOptions() {
    const l = this._l;
    const s = this.settings;
    const preset = SENSITIVITY.find(([, v]) => v === s.adaptive_comfort_sensitivity);
    return html`
      <rs-field
        .label=${localize("adaptive.sensitivity", l)}
        .hint=${localize("adaptive.sensitivity_hint", l)}
      >
        <rs-segmented
          .label=${localize("adaptive.sensitivity", l)}
          .options=${SENSITIVITY.map(([key]) => ({
            value: key,
            label: localize(`adaptive.sensitivity.${key}` as TranslationKey, l),
          }))}
          .value=${preset?.[0] ?? null}
          @value-changed=${(e: CustomEvent<{ value: string }>) =>
            this._set(
              "adaptive_comfort_sensitivity",
              SENSITIVITY.find(([key]) => key === e.detail.value)?.[1] ?? 1,
            )}
        ></rs-segmented>
      </rs-field>
      <rs-field
        .label=${localize("adaptive.exposure", l)}
        .hint=${localize("adaptive.exposure_hint", l)}
      >
        <rs-segmented
          wrap
          size="sm"
          .label=${localize("adaptive.exposure", l)}
          .options=${["auto", ...EXPOSURES].map((exposure) => ({
            value: exposure,
            label: localize(`adaptive.exposure.${exposure}` as TranslationKey, l),
          }))}
          .values=${s.adaptive_comfort_exposure.length ? s.adaptive_comfort_exposure : ["auto"]}
          @value-changed=${(e: CustomEvent<{ value: Exposure | "auto" }>) =>
            this._set(
              "adaptive_comfort_exposure",
              toggleExposure(s.adaptive_comfort_exposure, e.detail.value),
            )}
        ></rs-segmented>
      </rs-field>
      <details>
        <summary>${localize("adaptive.room_more", l)}</summary>
        <div class="stack">
          <rs-number-field
            .hass=${this.hass}
            kind="temperature-delta"
            allow-empty
            .label=${localize("adaptive.room_max", l)}
            .hint=${localize("adaptive.room_max_hint", l)}
            .min=${0}
            .max=${1.5}
            .step=${0.1}
            .value=${s.adaptive_comfort_max_offset}
            @value-changed=${(e: CustomEvent<{ value: number | null }>) =>
              this._set("adaptive_comfort_max_offset", e.detail.value)}
          ></rs-number-field>
          <div>
            <ha-entity-picker
              .hass=${this.hass}
              .value=${s.adaptive_comfort_surface_sensor}
              .includeDomains=${["sensor"]}
              .entityFilter=${(e: HassEntity) => e.attributes?.device_class === "temperature"}
              .label=${localize("adaptive.surface_sensor", l)}
              allow-custom-entity
              @value-changed=${(e: CustomEvent) =>
                this._set("adaptive_comfort_surface_sensor", (e.detail?.value as string) ?? "")}
            ></ha-entity-picker>
            <p class="note">${localize("adaptive.surface_sensor_hint", l)}</p>
          </div>
        </div>
      </details>
    `;
  }

  private _temp(celsius: number | null): string {
    return celsius == null
      ? "–"
      : `${formatTempLocale(celsius, this.hass, 0, 1)} ${tempUnit(this.hass)}`;
  }

  private _watts(value: number | null): string {
    return value == null ? "–" : `${formatNumber(value, this.hass)}\u00a0W/m²`;
  }

  private _renderEstimate(e: AdaptiveEstimate) {
    const l = this._l;
    const confidence = localize(`adaptive.confidence.${e.confidence}`, l);
    const source = localize(`adaptive.source.${e.sky_source}`, l);
    const rows: Array<[string, string]> = [
      [localize("adaptive.row.current", l), this._temp(this.currentTemp)],
      [localize("adaptive.row.base", l), this._temp(e.base_heat_target)],
      [localize("adaptive.row.effective", l), this._temp(e.effective_heat_target)],
      [localize("adaptive.row.offset", l), signedDelta(e.offset, this.hass)],
      [
        localize("adaptive.row.cloud", l),
        e.cloud_coverage == null ? "–" : formatPercent(e.cloud_coverage, this.hass),
      ],
      [localize("adaptive.row.clear_sky", l), this._watts(e.clear_sky_irradiance)],
      [localize("adaptive.row.actual", l), this._watts(e.actual_irradiance)],
      [localize("adaptive.row.deficit", l), this._watts(e.solar_deficit)],
      [localize("adaptive.row.solar", l), signedDelta(e.solar_offset, this.hass)],
      [localize("adaptive.row.radiant", l), signedDelta(e.radiant_offset, this.hass)],
      [localize("adaptive.row.operative", l), this._temp(e.operative_estimate)],
      [
        localize("adaptive.row.source", l),
        e.sky_stale ? `${source} · ${localize("adaptive.stale", l)}` : source,
      ],
      [localize("adaptive.row.confidence", l), confidence],
    ];
    const why = suppressionText(e, l);
    if (why) rows.push([localize("adaptive.row.suppressed", l), why]);
    return html`<div class="status">
        <rs-list-row
          wrap
          icon=${e.active ? "mdi:weather-cloudy-arrow-right" : "mdi:weather-partly-cloudy"}
          .iconColor=${e.active ? "var(--rs-heat)" : ""}
          .heading=${adaptiveStatus(e, this.hass)}
          .secondary=${localize("adaptive.confidence_line", l, { confidence })}
        ></rs-list-row>
      </div>
      <details>
        <summary>${localize("adaptive.how", l)}</summary>
        <dl>
          ${rows.map(
            ([label, value]) =>
              html`<dt>${label}</dt>
                <dd>${value}</dd>`,
          )}
        </dl>
        <p class="note">${localize("adaptive.estimate_note", l)}</p>
      </details>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-adaptive-comfort-section": RsAdaptiveComfortSection;
  }
}
