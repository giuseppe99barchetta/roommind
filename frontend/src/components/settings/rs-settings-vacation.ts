/**
 * rs-settings-vacation – Vacation mode settings.
 */
import { css, html, nothing } from "lit";
import { RsSettingsBase } from "./rs-settings-base";
import "../shared/rs-number-field";
import { customElement, property, state } from "lit/decorators.js";
import type { HomeAssistant } from "../../types";
import { localize } from "../../utils/localize";

@customElement("rs-settings-vacation")
export class RsSettingsVacation extends RsSettingsBase {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ type: Boolean }) public vacationActive = false;
  @property({ type: Number }) public vacationTemp = 15;
  @property({ type: String }) public vacationUntil = "";
  @property({ attribute: false }) public vacationCool: number | null = null;
  @property({ attribute: false }) public coolingEnabled = true;
  @property({ type: Number }) public moldBoost = 0;
  /** Mold detection or prevention is on: only then the walls are estimated. */
  @property({ type: Boolean }) public moldEstimate = false;
  /** Time picked before a date; used once the date is set. */
  @state() private _time = "00:00";

  render() {
    const l = this.hass.language;

    return html`
      <div class="settings-section first">
        <rs-list-row
          switch
          wrap
          .heading=${localize("vacation.switch", l)}
          .secondary=${localize("vacation.hint", l)}
          .checked=${this.vacationActive}
          @toggle-changed=${(e: CustomEvent<boolean>) => {
            const active = e.detail;
            this._fire("vacationActive", active);
            if (!active) this._fire("vacationUntil", "");
          }}
        ></rs-list-row>
      </div>

      ${this.vacationActive
        ? html`
            <div class="settings-section">
              <div class="threshold-field">${this._renderEndDate()}</div>
            </div>
          `
        : nothing}

      <div class="settings-section">
        <div class="threshold-grid">
          <rs-number-field
            .hass=${this.hass}
            kind="temperature"
            .label=${localize("vacation.setback_temp", l)}
            .hint=${localize("vacation.setback_hint", l)}
            .min=${5}
            .max=${25}
            .value=${this.vacationTemp}
            @value-changed=${(e: CustomEvent<{ value: number }>) =>
              this._fire("vacationTemp", e.detail.value)}
          ></rs-number-field>
          <rs-number-field
            .hass=${this.hass}
            kind="temperature-delta"
            .label=${localize("vacation.mold_boost", l)}
            .hint=${localize(
              this.moldEstimate ? "vacation.mold_boost_hint" : "vacation.mold_boost_needs",
              l,
            )}
            .min=${0}
            .max=${3}
            .value=${this.moldBoost}
            @value-changed=${(e: CustomEvent<{ value: number }>) =>
              this._fire("vacationMoldBoost", e.detail.value)}
          ></rs-number-field>
        </div>
      </div>

      <div class="settings-section">
        <rs-list-row
          switch
          wrap
          .heading=${localize("vacation.cooling", l)}
          .secondary=${localize("vacation.cooling_hint", l)}
          .checked=${this.coolingEnabled}
          @toggle-changed=${(e: CustomEvent<boolean>) =>
            this._fire("vacationCoolingEnabled", e.detail)}
        ></rs-list-row>
        ${this.coolingEnabled
          ? html`<div class="threshold-grid">
              <rs-number-field
                .hass=${this.hass}
                kind="temperature"
                allow-empty
                .label=${localize("vacation.max_temp", l)}
                .hint=${localize("vacation.max_temp_hint", l)}
                .min=${5}
                .max=${35}
                .value=${this.vacationCool}
                @value-changed=${(e: CustomEvent<{ value: number | null }>) =>
                  this._fire("vacationCool", e.detail.value)}
              ></rs-number-field>
            </div>`
          : nothing}
      </div>
    `;
  }

  /**
   * Home Assistant's own date and time fields show the date in HA's language and format; a plain
   * datetime-local field follows the browser instead. The field stays as fallback for releases
   * that do not define ha-selector in the panel.
   */
  private _renderEndDate() {
    const l = this.hass.language;
    if (customElements.get("ha-selector")) {
      const [date, time] = this.vacationUntil ? this.vacationUntil.split("T") : ["", ""];
      return html`<div class="end-date">
        <ha-selector
          class="date"
          .hass=${this.hass}
          .selector=${{ date: {} }}
          .label=${localize("vacation.end_day", l)}
          .required=${false}
          .value=${date}
          @value-changed=${(e: CustomEvent<{ value?: string }>) => {
            e.stopPropagation();
            this._setEnd(e.detail.value ?? "", time || this._time);
          }}
        ></ha-selector>
        <ha-selector
          class="time"
          .hass=${this.hass}
          .selector=${{ time: { no_second: true } }}
          .label=${localize("vacation.end_time", l)}
          .required=${false}
          .value=${time || this._time}
          @value-changed=${(e: CustomEvent<{ value?: string }>) => {
            e.stopPropagation();
            this._time = (e.detail.value ?? "").slice(0, 5) || "00:00";
            if (date) this._setEnd(date, this._time);
          }}
        ></ha-selector>
      </div>`;
    }
    return html`<label class="field-label" for="vacation-until"
        >${localize("vacation.end_date", l)}</label
      >
      <ha-textfield
        id="vacation-until"
        .value=${this.vacationUntil}
        aria-label=${localize("vacation.end_date", l)}
        type="datetime-local"
        @change=${(e: Event) => this._fire("vacationUntil", (e.target as HTMLInputElement).value)}
      ></ha-textfield>`;
  }

  private _setEnd(date: string, time: string) {
    const until = date ? `${date}T${time.slice(0, 5) || "00:00"}` : "";
    if (until !== this.vacationUntil) this._fire("vacationUntil", until);
  }

  static styles = [
    RsSettingsBase.settingsBaseStyles,
    css`
      /* the time field carries its label above, the date field inside: align their bottoms */
      .end-date {
        display: flex;
        flex-wrap: wrap;
        align-items: flex-end;
        gap: var(--rs-space-4) var(--rs-space-2);
      }
      .end-date .date {
        flex: 0 1 240px;
        min-width: 0;
        /* ha-input keeps 8 px for a hint it does not show */
        margin-bottom: -8px;
      }
      .end-date .time {
        flex: none;
        width: auto;
      }
      .threshold-field .field-label {
        margin: 0;
        color: var(--secondary-text-color);
        font-size: var(--rs-font-sm);
      }
    `,
  ];
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-settings-vacation": RsSettingsVacation;
  }
}
