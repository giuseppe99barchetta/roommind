/**
 * rs-vacation-section – A room's own vacation temperatures (empty: the house's). Part of the
 * presence card and dialog, also for rooms that ignore presence: vacation counts there too.
 * Fires `vacation-changed` with both values.
 */
import { LitElement, html, nothing, css } from "lit";
import { customElement, property } from "lit/decorators.js";
import type { HomeAssistant, HouseVacation, RoomVacation } from "../types";
import { localize } from "../utils/localize";
import { formatTempLocale, tempUnit } from "../utils/temperature";
import { tokens } from "../styles/tokens";
import { formStyles } from "../styles/form-styles";
import "./shared/rs-list-row";
import "./shared/rs-number-field";

@customElement("rs-vacation-section")
export class RsVacationSection extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public vacation: RoomVacation = {
    vacation_heat: null,
    vacation_cool: null,
  };
  /** null: nothing is shown (outdoor room). */
  @property({ attribute: false }) public house: HouseVacation | null = null;
  @property({ type: Boolean, reflect: true }) public editing = false;
  @property() public language = "en";

  static styles = [
    tokens,
    formStyles,
    css`
      :host {
        display: block;
        --rs-form-inline: var(--rs-space-4);
      }
      :host([editing]) {
        margin-top: var(--rs-space-6);
      }
      .pair {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
        gap: var(--rs-space-3);
      }
    `,
  ];

  private _temp(value: number): string {
    return `${formatTempLocale(value, this.hass, 0, 1)} ${tempUnit(this.hass)}`;
  }

  render() {
    if (!this.house) return nothing;
    return this.editing ? this._renderEdit(this.house) : this._renderView(this.house);
  }

  private _renderView(house: HouseVacation) {
    const l = this.language;
    const { vacation_heat, vacation_cool } = this.vacation;
    const heat = vacation_heat ?? house.heat;
    const own = vacation_heat != null || vacation_cool != null;
    return html`<rs-list-row
      clickable
      chevron
      icon="mdi:airplane"
      .heading=${localize("vacation.room_title", l)}
      .secondary=${localize(own ? "pets.room_own" : "pets.room_house", l)}
      .value=${heat == null ? "" : this._temp(heat)}
      @row-click=${(e: Event) => {
        e.stopPropagation();
        this.dispatchEvent(new CustomEvent("edit-click", { bubbles: true, composed: true }));
      }}
    ></rs-list-row>`;
  }

  private _renderEdit(house: HouseVacation) {
    const l = this.language;
    const { vacation_heat, vacation_cool } = this.vacation;
    const standard = (value: number) =>
      localize("pets.house_value", l, { value: this._temp(value) });
    const coolHint = !house.cooling_enabled
      ? localize("vacation.room_cool_off", l)
      : house.cool == null
        ? localize("vacation.room_cool_eco", l)
        : standard(house.cool);
    // Each field stops at the other one: the backend refuses cooling below heating
    return html`<div class="group">
      <h4 class="group-title">${localize("vacation.room_title", l)}</h4>
      <p class="note">${localize("vacation.room_note", l)}</p>
      <div class="pair">
        ${this._field(
          "vacation_heat",
          localize("pets.heat", l),
          house.heat == null ? localize("vacation.room_heat_house", l) : standard(house.heat),
          5,
          Math.min(25, vacation_cool ?? 25),
        )}
        ${this._field(
          "vacation_cool",
          localize("pets.cool", l),
          coolHint,
          Math.max(5, vacation_heat ?? 5),
          35,
        )}
      </div>
    </div>`;
  }

  private _field(key: keyof RoomVacation, label: string, hint: string, min: number, max: number) {
    return html`<rs-number-field
      .hass=${this.hass}
      kind="temperature"
      allow-empty
      .label=${label}
      .hint=${hint}
      .min=${min}
      .max=${max}
      .value=${this.vacation[key]}
      @value-changed=${(e: CustomEvent<{ value: number | null }>) => {
        this.vacation = { ...this.vacation, [key]: e.detail.value };
        this.dispatchEvent(
          new CustomEvent("vacation-changed", {
            detail: this.vacation,
            bubbles: true,
            composed: true,
          }),
        );
      }}
    ></rs-number-field>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-vacation-section": RsVacationSection;
  }
}
