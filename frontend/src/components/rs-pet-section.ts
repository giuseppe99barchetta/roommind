/**
 * rs-pet-section – A room's part in Pet Comfort Mode: whether it takes part, its own
 * temperatures (empty: the house's) and whether it goes first. Part of the presence card and
 * dialog; renders nothing while the mode is off. Fires `pets-changed` with all the values.
 */
import { LitElement, html, nothing, css } from "lit";
import { customElement, property } from "lit/decorators.js";
import type { HomeAssistant } from "../types";
import { localize } from "../utils/localize";
import {
  ROOM_PET_DEFAULTS,
  type HousePetComfort,
  type RoomPetSettings,
} from "../utils/pet-settings";
import { formatTempLocale, tempUnit } from "../utils/temperature";
import { tokens } from "../styles/tokens";
import { formStyles } from "../styles/form-styles";
import "./shared/rs-list-row";
import "./shared/rs-number-field";

@customElement("rs-pet-section")
export class RsPetSection extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public pets: RoomPetSettings = ROOM_PET_DEFAULTS;
  @property({ attribute: false }) public house: HousePetComfort | null = null;
  @property({ type: Boolean }) public ignorePresence = false;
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

  private _set<K extends keyof RoomPetSettings>(key: K, value: RoomPetSettings[K]) {
    this.pets = { ...this.pets, [key]: value };
    this.dispatchEvent(
      new CustomEvent("pets-changed", { detail: this.pets, bubbles: true, composed: true }),
    );
  }

  render() {
    if (!this.house?.enabled) return nothing;
    return this.editing ? this._renderEdit(this.house) : this._renderView(this.house);
  }

  private _renderView(house: HousePetComfort) {
    const l = this.language;
    const p = this.pets;
    const heat = this._temp(p.pet_comfort_heat ?? house.heat);
    const own = p.pet_comfort_heat != null;
    return html`<rs-list-row
      clickable
      chevron
      icon="mdi:paw"
      .heading=${localize("pets.room_title", l)}
      .secondary=${!p.pet_comfort_enabled
        ? localize("pets.room_excluded", l)
        : [
            localize(own ? "pets.room_own" : "pets.room_house", l),
            ...(p.pet_priority ? [localize("pets.priority", l)] : []),
          ].join(" · ")}
      .value=${p.pet_comfort_enabled ? heat : ""}
      @row-click=${(e: Event) => {
        e.stopPropagation();
        this.dispatchEvent(new CustomEvent("edit-click", { bubbles: true, composed: true }));
      }}
    ></rs-list-row>`;
  }

  private _renderEdit(house: HousePetComfort) {
    const l = this.language;
    const p = this.pets;
    const standard = (value: number) =>
      localize("pets.house_value", l, { value: this._temp(value) });
    return html`<div class="group">
      <h4 class="group-title">${localize("pets.room_title", l)}</h4>
      <rs-list-row
        switch
        wrap
        icon="mdi:paw"
        .heading=${localize("pets.room_enable", l)}
        .secondary=${localize(
          p.pet_comfort_enabled ? "pets.room_enable_hint" : "pets.room_excluded",
          l,
        )}
        .checked=${p.pet_comfort_enabled}
        @toggle-changed=${(e: CustomEvent<boolean>) => this._set("pet_comfort_enabled", e.detail)}
      ></rs-list-row>
      ${p.pet_comfort_enabled
        ? html`${this.ignorePresence
              ? html`<p class="note">${localize("pets.room_ignores", l)}</p>`
              : nothing}
            <div class="pair">
              ${this._field("pet_comfort_heat", localize("pets.heat", l), standard(house.heat))}
              ${this._field(
                "pet_comfort_cool",
                localize("pets.cool", l),
                house.cool == null ? localize("pets.cool_hint", l) : standard(house.cool),
              )}
              ${house.night_behavior === "night_target"
                ? this._field(
                    "pet_night_heat",
                    localize("pets.night_heat", l),
                    house.night_heat == null
                      ? localize("pets.night_heat_hint", l)
                      : standard(house.night_heat),
                  )
                : nothing}
            </div>
            <rs-list-row
              switch
              wrap
              .heading=${localize("pets.priority", l)}
              .secondary=${localize("pets.priority_hint", l)}
              .checked=${p.pet_priority}
              @toggle-changed=${(e: CustomEvent<boolean>) => this._set("pet_priority", e.detail)}
            ></rs-list-row>`
        : nothing}
    </div>`;
  }

  private _field(
    key: "pet_comfort_heat" | "pet_comfort_cool" | "pet_night_heat",
    label: string,
    hint: string,
  ) {
    return html`<rs-number-field
      .hass=${this.hass}
      kind="temperature"
      allow-empty
      .label=${label}
      .hint=${hint}
      .min=${5}
      .max=${35}
      .value=${this.pets[key]}
      @value-changed=${(e: CustomEvent<{ value: number | null }>) => this._set(key, e.detail.value)}
    ></rs-number-field>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-pet-section": RsPetSection;
  }
}
