/**
 * rs-settings-adaptive-comfort – Adaptive Thermal Comfort for the house: the switch, the largest
 * increase and what it may take into account; data sources and stabilisation under "Advanced".
 * Fires the whole group as one `adaptiveComfort` setting.
 */
import { html, css, nothing } from "lit";
import { customElement, property } from "lit/decorators.js";
import { RsSettingsBase } from "./rs-settings-base";
import type { HassEntity, HomeAssistant } from "../../types";
import { localize } from "../../utils/localize";
import { ADAPTIVE_DEFAULTS, type AdaptiveSettings } from "../../utils/adaptive-comfort";
import "../shared/rs-number-field";

@customElement("rs-settings-adaptive-comfort")
export class RsSettingsAdaptiveComfort extends RsSettingsBase {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public settings: AdaptiveSettings = ADAPTIVE_DEFAULTS;
  /** The weather entity of the Sensors settings, "" when none. */
  @property({ type: String }) public weatherEntity = "";

  private _set<K extends keyof AdaptiveSettings>(key: K, value: AdaptiveSettings[K]) {
    if (this.settings[key] === value) return;
    // Two events before the next render must not undo each other
    this.settings = { ...this.settings, [key]: value };
    this._fire("adaptiveComfort", this.settings);
  }

  private _toggle(key: keyof AdaptiveSettings, heading: string, hint: string, icon = "") {
    return html`<rs-list-row
      switch
      wrap
      .icon=${icon}
      .heading=${heading}
      .secondary=${hint}
      .checked=${!!this.settings[key]}
      @toggle-changed=${(e: CustomEvent<boolean>) => this._set(key, e.detail as never)}
    ></rs-list-row>`;
  }

  private _sensor(
    key: "adaptive_comfort_cloud_sensor" | "adaptive_comfort_irradiance_sensor",
    label: string,
    hint: string,
    units: string[],
  ) {
    return html`<div>
      <ha-entity-picker
        .hass=${this.hass}
        .value=${this.settings[key]}
        .includeDomains=${["sensor"]}
        .entityFilter=${(e: HassEntity) =>
          units.includes(String(e.attributes?.unit_of_measurement ?? ""))}
        .label=${label}
        allow-custom-entity
        @value-changed=${(e: CustomEvent) => this._set(key, (e.detail?.value as string) ?? "")}
      ></ha-entity-picker>
      <span class="field-hint">${hint}</span>
    </div>`;
  }

  render() {
    const l = this.hass.language;
    const s = this.settings;
    const weather = this.weatherEntity
      ? String(
          this.hass.states[this.weatherEntity]?.attributes?.friendly_name ?? this.weatherEntity,
        )
      : "";
    const noSky =
      !weather && !s.adaptive_comfort_cloud_sensor && !s.adaptive_comfort_irradiance_sensor;
    return html`
      <div class="settings-section first">
        ${this._toggle(
          "adaptive_comfort_enabled",
          localize("adaptive.enable", l),
          localize("adaptive.enable_hint", l),
          "mdi:weather-cloudy-clock",
        )}
        ${s.adaptive_comfort_enabled && noSky && s.adaptive_comfort_solar_enabled
          ? html`<p class="note warn">
              <ha-icon icon="mdi:information-outline" aria-hidden="true"></ha-icon>
              <span>${localize("adaptive.no_sky", l)}</span>
            </p>`
          : nothing}
      </div>
      <div class="settings-section stack">
        <rs-number-field
          .hass=${this.hass}
          kind="temperature-delta"
          .label=${localize("adaptive.max_offset", l)}
          .hint=${localize("adaptive.max_offset_hint", l)}
          .min=${0}
          .max=${1.5}
          .step=${0.1}
          .value=${s.adaptive_comfort_max_offset}
          @value-changed=${(e: CustomEvent<{ value: number }>) =>
            this._set("adaptive_comfort_max_offset", e.detail.value)}
        ></rs-number-field>
        ${this._toggle(
          "adaptive_comfort_solar_enabled",
          localize("adaptive.solar", l),
          weather
            ? localize("adaptive.solar_hint_weather", l, { name: weather })
            : localize("adaptive.solar_hint", l),
        )}
        ${this._toggle(
          "adaptive_comfort_radiant_enabled",
          localize("adaptive.radiant", l),
          localize("adaptive.radiant_hint", l),
        )}
        ${this._toggle(
          "adaptive_comfort_forecast_enabled",
          localize("adaptive.forecast", l),
          localize("adaptive.forecast_hint", l),
        )}
        <p class="note">${localize("adaptive.estimate_note", l)}</p>
      </div>
      <details class="settings-section">
        <summary>${localize("adaptive.advanced", l)}</summary>
        <div class="stack advanced">
          ${this._sensor(
            "adaptive_comfort_irradiance_sensor",
            localize("adaptive.irradiance_sensor", l),
            localize("adaptive.irradiance_sensor_hint", l),
            ["W/m²", "W/m2", "kW/m²", "kW/m2"],
          )}
          ${this._sensor(
            "adaptive_comfort_cloud_sensor",
            localize("adaptive.cloud_sensor", l),
            localize("adaptive.cloud_sensor_hint", l),
            ["%"],
          )}
          <div class="threshold-grid">
            <rs-number-field
              .label=${localize("adaptive.smoothing", l)}
              .hint=${localize("adaptive.smoothing_hint", l)}
              suffix="min"
              .min=${5}
              .max=${240}
              .value=${s.adaptive_comfort_smoothing_minutes}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._set("adaptive_comfort_smoothing_minutes", e.detail.value)}
            ></rs-number-field>
            <rs-number-field
              .hass=${this.hass}
              kind="temperature-delta"
              .label=${localize("adaptive.rate", l)}
              .hint=${localize("adaptive.rate_hint", l)}
              .min=${0.1}
              .max=${3}
              .step=${0.1}
              .value=${s.adaptive_comfort_rate}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._set("adaptive_comfort_rate", e.detail.value)}
            ></rs-number-field>
            <rs-number-field
              .hass=${this.hass}
              kind="temperature-delta"
              .label=${localize("adaptive.deadband", l)}
              .hint=${localize("adaptive.deadband_hint", l)}
              .min=${0.1}
              .max=${0.5}
              .step=${0.1}
              .value=${s.adaptive_comfort_deadband}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._set("adaptive_comfort_deadband", e.detail.value)}
            ></rs-number-field>
          </div>
        </div>
      </details>
    `;
  }

  static styles = [
    RsSettingsBase.settingsBaseStyles,
    css`
      summary {
        cursor: pointer;
        font-size: var(--rs-font-md);
        color: var(--primary-text-color);
        padding: var(--rs-space-1) 0;
      }
      summary:focus-visible {
        outline: 2px solid var(--primary-color);
        border-radius: 4px;
      }
      .advanced {
        margin-top: var(--rs-space-3);
      }
      .note.warn {
        display: flex;
        gap: var(--rs-space-2);
        align-items: flex-start;
        margin-top: var(--rs-space-2);
        color: var(--primary-text-color);
        --mdc-icon-size: 18px;
      }
      .note.warn ha-icon {
        color: var(--rs-warn);
        flex: none;
      }
    `,
  ];
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-settings-adaptive-comfort": RsSettingsAdaptiveComfort;
  }
}
