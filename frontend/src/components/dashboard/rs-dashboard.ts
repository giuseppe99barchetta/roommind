import { LitElement, html, nothing } from "lit";
import { customElement, property } from "lit/decorators.js";
import { repeat } from "lit/directives/repeat.js";
import type { HomeAssistant } from "../../types";
import { floorGroups, type AreaInfo } from "../../utils/dashboard";
import { hasDevices } from "../../utils/room-state";
import { localize } from "../../utils/localize";
import { formatTempLocale, tempUnit } from "../../utils/temperature";
import { VACATION_SENTINEL } from "../../utils/constants";
import { formatRemaining } from "../../utils/format";
import { serverNow } from "../../utils/server-clock";
import type { Occupancy } from "../../utils/pet-settings";
import { tokens } from "../../styles/tokens";
import { dashboardStyles } from "./dashboard-styles";
import "./rs-room-card";
import "../shared/rs-pill";

export interface HouseSummary {
  vacationActive: boolean;
  vacationUntil: number | null;
  presenceEnabled: boolean;
  anyoneHome: boolean;
  /** Pet Comfort Mode's view of the house; null while it is off. */
  occupancy?: Occupancy | null;
  outdoorTemp: number | null;
}

/** Rooms tab: house summary pills and the room cards, grouped by floor if wanted. */
@customElement("rs-dashboard")
export class RsDashboard extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  /** All areas in display order, hidden ones included. */
  @property({ attribute: false }) public infos: AreaInfo[] = [];
  @property({ attribute: false }) public hiddenRooms: string[] = [];
  @property({ type: Boolean }) public groupByFloor = false;
  @property({ type: String }) public controlMode: "mpc" | "bangbang" = "mpc";
  @property({ type: Boolean }) public climateControlActive = true;
  @property({ attribute: false }) public summary!: HouseSummary;

  static styles = [tokens, dashboardStyles];

  render() {
    const l = this.hass.language;
    if (this.infos.length === 0) {
      return html`<div class="placeholder">
        <ha-icon icon="mdi:home"></ha-icon>
        <p>${localize("panel.no_areas", l)}<br />${localize("panel.no_areas_hint", l)}</p>
      </div>`;
    }
    const hidden = new Set(this.hiddenRooms);
    const visible = this.infos.filter((i) => !hidden.has(i.area.area_id));
    if (visible.length === 0) {
      return html`${this._renderPills(visible)}
        <div class="placeholder">
          <ha-icon icon="mdi:eye-off-outline"></ha-icon>
          <p>${localize("panel.all_hidden", l)}</p>
          <ha-button @click=${this._requestEdit}>${localize("panel.edit_rooms", l)}</ha-button>
        </div>`;
    }
    const groups = floorGroups(visible, this.hass, this.groupByFloor);
    return html`
      ${this._renderPills(visible)}
      ${groups.map(
        (g) => html`
          ${g.name
            ? html`<h2 class="floor">${g.name} <span class="count">${g.items.length}</span></h2>`
            : nothing}
          <div class="grid">
            ${repeat(
              g.items,
              (i) => i.area.area_id,
              (i) =>
                html`<rs-room-card
                  .hass=${this.hass}
                  .area=${i.area}
                  .config=${i.config}
                  .climateEntityCount=${i.climateEntityCount}
                  .tempSensorCount=${i.tempSensorCount}
                  .controlMode=${this.controlMode}
                  .climateControlActive=${this.climateControlActive}
                ></rs-room-card>`,
            )}
          </div>
        `,
      )}
    `;
  }

  private _renderPills(visible: AreaInfo[]) {
    const l = this.hass.language;
    const s = this.summary;
    // Rooms RoomMind controls: outdoor areas and rooms without devices only measure
    const configured = visible.filter((i) => hasDevices(i.config) && !i.config?.is_outdoor);
    const heating = visible.filter((i) => i.config?.live?.mode === "heating").length;
    const cooling = visible.filter((i) => i.config?.live?.mode === "cooling").length;
    const mold = visible.filter(
      (i) =>
        i.config?.live?.mold_risk_level === "warning" ||
        i.config?.live?.mold_risk_level === "critical",
    ).length;
    const vacationUntil =
      s.vacationActive && s.vacationUntil && s.vacationUntil < VACATION_SENTINEL
        ? new Intl.DateTimeFormat(l, { day: "numeric", month: "short" }).format(
            new Date(s.vacationUntil * 1000),
          )
        : null;

    const pills = [
      configured.length
        ? html`<rs-pill icon="mdi:home-thermometer-outline"
            >${localize("panel.pill.rooms", l)} <b>${configured.length}</b></rs-pill
          >`
        : nothing,
      configured.length
        ? html`<rs-pill icon="mdi:fire" .tone=${heating ? "heat" : "default"}
            >${localize("panel.pill.heating", l)} <b>${heating}</b></rs-pill
          >`
        : nothing,
      cooling
        ? html`<rs-pill icon="mdi:snowflake" tone="cool"
            >${localize("panel.pill.cooling", l)} <b>${cooling}</b></rs-pill
          >`
        : nothing,
      s.outdoorTemp != null
        ? html`<rs-pill icon="mdi:thermometer"
            >${localize("panel.pill.outdoor", l)}
            <b
              >${formatTempLocale(s.outdoorTemp, this.hass)}&nbsp;${tempUnit(this.hass)}</b
            ></rs-pill
          >`
        : nothing,
      s.vacationActive
        ? html`<rs-pill icon="mdi:airplane" tone="ok"
            >${vacationUntil
              ? localize("panel.pill.vacation_until", l, { date: vacationUntil })
              : localize("panel.stat.vacation", l)}</rs-pill
          >`
        : nothing,
      s.occupancy
        ? this._occupancyPill(s.occupancy)
        : s.presenceEnabled && !s.anyoneHome
          ? html`<rs-pill icon="mdi:home-export-outline"
              >${localize("panel.pill.away", l)}</rs-pill
            >`
          : nothing,
      mold
        ? html`<rs-pill icon="mdi:water-alert" tone="warn"
            ><b>${mold}</b> ${localize("panel.pill.mold", l)}</rs-pill
          >`
        : nothing,
    ].filter((p) => p !== nothing);
    if (!pills.length) return nothing;
    return html`<div class="pills" role="list" aria-label=${localize("panel.pill.label", l)}>
      ${pills.map((p) => html`<span role="listitem">${p}</span>`)}
    </div>`;
  }

  /** Who is at home with Pet Comfort Mode on; nothing while somebody is. */
  private _occupancyPill(o: Occupancy) {
    const l = this.hass.language;
    if (o.mode === "pets_only") {
      const assumed = o.pets_uncertain && !o.vacation;
      return html`<rs-pill icon="mdi:paw" tone=${assumed ? "warn" : "ok"}
        >${localize(assumed ? "panel.pill.pets_only_assumed" : "panel.pill.pets_only", l)}</rs-pill
      >`;
    }
    if (o.mode === "away") {
      return html`<rs-pill icon="mdi:home-export-outline"
        >${localize("panel.pill.away", l)}</rs-pill
      >`;
    }
    if (o.people === "unknown") {
      return html`<rs-pill icon="mdi:account-question-outline" tone="warn"
        >${localize("panel.pill.presence_unknown", l)}</rs-pill
      >`;
    }
    const left =
      o.people === "away" && o.activation_at
        ? formatRemaining(o.activation_at, l, serverNow() / 1000)
        : "";
    if (!left) return nothing;
    const pets = o.next_mode === "pets_only";
    return html`<rs-pill icon=${pets ? "mdi:paw" : "mdi:home-export-outline"}
      >${localize(pets ? "panel.pill.pets_soon" : "panel.pill.away_soon", l, { left })}</rs-pill
    >`;
  }

  private _requestEdit() {
    this.dispatchEvent(new CustomEvent("edit-requested", { bubbles: true, composed: true }));
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-dashboard": RsDashboard;
  }
}
