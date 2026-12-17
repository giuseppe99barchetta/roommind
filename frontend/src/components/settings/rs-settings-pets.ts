/**
 * rs-settings-pets – Pet Comfort Mode, below the presence settings: how the pets are detected,
 * the delay after the last person left, the temperatures and what happens at night, on vacation
 * and when a priority room gets too cold. Fires the whole group as one `pets` setting.
 */
import { html, css, nothing } from "lit";
import { customElement, property } from "lit/decorators.js";
import { RsSettingsBase } from "./rs-settings-base";
import type { HomeAssistant } from "../../types";
import { localize, type TranslationKey } from "../../utils/localize";
import { PET_DEFAULTS, type PetEntity, type PetSettings } from "../../utils/pet-settings";
import "../shared/rs-icon-button";
import "../shared/rs-number-field";
import "../shared/rs-segmented";

/** Entities whose state can say that a pet is at home. */
const PET_DOMAINS = ["person", "device_tracker", "binary_sensor", "input_boolean", "sensor"];

@customElement("rs-settings-pets")
export class RsSettingsPets extends RsSettingsBase {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public pets: PetSettings = PET_DEFAULTS;
  /** Presence detection is on and somebody is tracked. */
  @property({ type: Boolean }) public presenceReady = false;

  private _set<K extends keyof PetSettings>(key: K, value: PetSettings[K]) {
    if (this.pets[key] === value) return;
    // Two events before the next render must not undo each other
    this.pets = { ...this.pets, [key]: value };
    this._fire("pets", this.pets);
  }

  render() {
    const l = this.hass.language;
    const p = this.pets;
    return html`
      <div class="settings-section">
        <rs-list-row
          switch
          wrap
          icon="mdi:paw"
          .heading=${localize("pets.enable", l)}
          .secondary=${localize("pets.enable_hint", l)}
          .checked=${p.pet_comfort_enabled}
          @toggle-changed=${(e: CustomEvent<boolean>) => this._set("pet_comfort_enabled", e.detail)}
        ></rs-list-row>
        ${p.pet_comfort_enabled && !this.presenceReady
          ? html`<p class="note warn">
              <ha-icon icon="mdi:information-outline" aria-hidden="true"></ha-icon>
              <span>${localize("pets.needs_presence", l)}</span>
            </p>`
          : nothing}
      </div>
      ${p.pet_comfort_enabled
        ? html`${this._renderDetection(l)} ${this._renderTargets(l)} ${this._renderAbsence(l)}
          ${this._renderAlerts(l)}`
        : nothing}
    `;
  }

  private _renderDetection(l: string) {
    const p = this.pets;
    return html`<div class="settings-section stack">
      ${this._choice(
        "pet_presence_mode",
        ["always", "entities", "manual"],
        "pets.detection",
        "pets.detection_",
      )}
      ${p.pet_presence_mode === "always"
        ? html`<p class="note">${localize("pets.detection_always_hint", l)}</p>`
        : nothing}
      ${p.pet_presence_mode === "manual"
        ? html`<rs-list-row
            switch
            wrap
            .heading=${localize("pets.manual_present", l)}
            .secondary=${localize("pets.manual_present_hint", l)}
            .checked=${p.pet_manual_present}
            @toggle-changed=${(e: CustomEvent<boolean>) =>
              this._set("pet_manual_present", e.detail)}
          ></rs-list-row>`
        : nothing}
      ${p.pet_presence_mode === "entities" ? this._renderEntities(l) : nothing}
    </div>`;
  }

  private _renderEntities(l: string) {
    const p = this.pets;
    const entities = p.pet_presence_entities;
    return html`
      <p class="note">${localize("pets.entities_hint", l)}</p>
      ${entities.map((entity, index) => this._renderEntity(entity, index, l))}
      <ha-entity-picker
        .hass=${this.hass}
        .includeDomains=${PET_DOMAINS}
        .entityFilter=${(e: { entity_id: string }) =>
          !entities.some((x) => x.entity_id === e.entity_id)}
        .label=${localize("pets.add_entity", l)}
        @value-changed=${(e: CustomEvent) => {
          const id = e.detail?.value;
          if (typeof id === "string" && id && !entities.some((x) => x.entity_id === id)) {
            this._set("pet_presence_entities", [...entities, { entity_id: id, states: [] }]);
          }
          const picker = e.target as HTMLElement & { value: string };
          picker.value = "";
        }}
      ></ha-entity-picker>
      ${this._choice(
        "pet_presence_fallback",
        ["present", "last_known"],
        "pets.fallback",
        "pets.fallback_",
      )}
      <p class="note">${localize("pets.fallback_hint", l)}</p>
      <rs-number-field
        .hass=${this.hass}
        .label=${localize("pets.max_age", l)}
        .hint=${localize("pets.max_age_hint", l)}
        suffix="h"
        .min=${0}
        .max=${720}
        .value=${p.pet_presence_max_age_hours}
        @value-changed=${(e: CustomEvent<{ value: number }>) =>
          this._set("pet_presence_max_age_hours", e.detail.value)}
      ></rs-number-field>
    `;
  }

  private _renderEntity(entity: PetEntity, index: number, l: string) {
    const state = this.hass.states[entity.entity_id];
    const name = String(state?.attributes?.friendly_name ?? entity.entity_id);
    const replace = (next: PetEntity[]) => this._set("pet_presence_entities", next);
    const entities = this.pets.pet_presence_entities;
    return html`<div class="pet-entity">
      <div class="pet-head">
        <ha-icon
          icon=${state ? "mdi:paw" : "mdi:alert-circle-outline"}
          aria-hidden="true"
        ></ha-icon>
        <span class="pet-name">${name}</span>
        <span class="pet-state">${state?.state ?? localize("detail.devices.unavailable", l)}</span>
        <rs-icon-button
          size="sm"
          icon="mdi:close"
          .label=${localize("common.remove_named", l, { name })}
          @click=${() => replace(entities.filter((_, i) => i !== index))}
        ></rs-icon-button>
      </div>
      <ha-textfield
        .label=${localize("pets.states", l)}
        .value=${entity.states.join(", ")}
        .placeholder=${"on, home"}
        @change=${(e: Event) => {
          const states = (e.target as HTMLInputElement).value
            .split(",")
            .map((s) => s.trim().slice(0, 64))
            .filter(Boolean);
          replace(entities.map((x, i) => (i === index ? { ...x, states } : x)));
        }}
      ></ha-textfield>
    </div>`;
  }

  private _renderTargets(l: string) {
    const p = this.pets;
    return html`<div class="settings-section stack">
      <h3 class="section-title">${localize("pets.targets", l)}</h3>
      <div class="threshold-grid">
        ${this._temperature("pet_comfort_heat", "pets.heat", "")}
        ${this._temperature("pet_comfort_cool", "pets.cool", "pets.cool_hint")}
      </div>
      <p class="note">${localize("pets.targets_hint", l)}</p>
      ${this._choice(
        "pet_night_behavior",
        ["keep", "schedule", "night_target"],
        "pets.night",
        "pets.night_",
      )}
      <p class="note">${localize(`pets.night_${p.pet_night_behavior}_hint`, l)}</p>
      ${p.pet_night_behavior === "night_target"
        ? html`<div class="threshold-grid">
            ${this._temperature("pet_night_heat", "pets.night_heat", "pets.night_heat_hint")}
          </div>`
        : nothing}
    </div>`;
  }

  private _renderAbsence(l: string) {
    const p = this.pets;
    return html`<div class="settings-section stack">
      <rs-number-field
        .hass=${this.hass}
        .label=${localize("pets.delay", l)}
        .hint=${localize("pets.delay_hint", l)}
        suffix="min"
        .min=${0}
        .max=${1440}
        .value=${p.pet_away_delay_minutes}
        @value-changed=${(e: CustomEvent<{ value: number }>) =>
          this._set("pet_away_delay_minutes", e.detail.value)}
      ></rs-number-field>
      ${this._choice(
        "pet_vacation_behavior",
        ["follow", "home", "away"],
        "pets.vacation",
        "pets.vacation_",
      )}
      <p class="note">${localize("pets.vacation_hint", l)}</p>
      <ha-entity-picker
        .hass=${this.hass}
        .value=${p.expected_return_entity}
        .includeDomains=${["input_datetime", "sensor"]}
        .entityFilter=${(e: { entity_id: string }) =>
          e.entity_id.startsWith("input_datetime.") ||
          this.hass.states[e.entity_id]?.attributes?.device_class === "timestamp"}
        .label=${localize("pets.expected_return", l)}
        @value-changed=${(e: CustomEvent) =>
          this._set("expected_return_entity", (e.detail?.value as string) || "")}
      ></ha-entity-picker>
      <p class="note">${localize("pets.expected_return_hint", l)}</p>
    </div>`;
  }

  private _renderAlerts(l: string) {
    const p = this.pets;
    return html`<div class="settings-section stack">
      <rs-list-row
        switch
        wrap
        .heading=${localize("pets.alerts", l)}
        .secondary=${localize("pets.alerts_hint", l)}
        .checked=${p.pet_notifications_enabled}
        @toggle-changed=${(e: CustomEvent<boolean>) =>
          this._set("pet_notifications_enabled", e.detail)}
      ></rs-list-row>
      ${p.pet_notifications_enabled
        ? html`<div class="threshold-grid">
            <rs-number-field
              .hass=${this.hass}
              .label=${localize("pets.alert_minutes", l)}
              suffix="min"
              .min=${5}
              .max=${1440}
              .value=${p.pet_alert_minutes}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._set("pet_alert_minutes", e.detail.value)}
            ></rs-number-field>
            <rs-number-field
              .hass=${this.hass}
              kind="temperature-delta"
              .label=${localize("pets.alert_deviation", l)}
              .min=${0.5}
              .max=${10}
              .value=${p.pet_alert_deviation}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._set("pet_alert_deviation", e.detail.value)}
            ></rs-number-field>
            ${this._temperature("pet_max_temperature", "pets.alert_max", "pets.alert_max_hint")}
          </div>`
        : nothing}
    </div>`;
  }

  /** A temperature of the group; all but the heating target may stay empty. */
  private _temperature(
    key: "pet_comfort_heat" | "pet_comfort_cool" | "pet_night_heat" | "pet_max_temperature",
    label: TranslationKey,
    hint: TranslationKey | "",
  ) {
    const l = this.hass.language;
    return html`<rs-number-field
      .hass=${this.hass}
      kind="temperature"
      .label=${localize(label, l)}
      .hint=${hint ? localize(hint, l) : ""}
      .min=${5}
      .max=${35}
      .allowEmpty=${key !== "pet_comfort_heat"}
      .value=${this.pets[key]}
      @value-changed=${(e: CustomEvent<{ value: number | null }>) =>
        this._set(key, e.detail.value as number)}
    ></rs-number-field>`;
  }

  private _choice<
    K extends
      | "pet_presence_mode"
      | "pet_presence_fallback"
      | "pet_night_behavior"
      | "pet_vacation_behavior",
  >(key: K, values: readonly PetSettings[K][], label: TranslationKey, prefix: string) {
    const l = this.hass.language;
    return html`<div>
      <span class="field-label">${localize(label, l)}</span>
      <rs-segmented
        wrap
        .label=${localize(label, l)}
        .options=${values.map((value) => ({
          value,
          label: localize(`${prefix}${value}` as TranslationKey, l),
        }))}
        .value=${this.pets[key]}
        @value-changed=${(e: CustomEvent<{ value: string }>) => {
          const value = values.find((v) => v === e.detail.value);
          if (value) this._set(key, value);
        }}
      ></rs-segmented>
    </div>`;
  }

  static styles = [
    RsSettingsBase.settingsBaseStyles,
    css`
      .settings-section:first-child {
        border-top: 1px solid var(--divider-color);
        padding-top: var(--rs-space-4);
      }
      h3 {
        margin: 0;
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
      .pet-entity {
        display: flex;
        flex-direction: column;
        gap: var(--rs-space-2);
        padding: var(--rs-space-2) var(--rs-space-3) var(--rs-space-3);
        border-radius: var(--rs-radius-sm);
        background: var(--rs-fill);
      }
      .pet-head {
        display: flex;
        align-items: center;
        gap: var(--rs-space-3);
        --mdc-icon-size: 18px;
      }
      .pet-head ha-icon,
      .pet-state {
        color: var(--secondary-text-color);
      }
      .pet-name {
        flex: 1;
        min-width: 0;
        font-size: var(--rs-font-md);
        font-weight: 500;
        overflow-wrap: anywhere;
      }
      .pet-state {
        font-size: 13px;
      }
    `,
  ];
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-settings-pets": RsSettingsPets;
  }
}
