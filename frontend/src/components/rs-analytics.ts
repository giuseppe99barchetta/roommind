/**
 * rs-analytics – Analytics tab orchestrator.
 * Delegates rendering to rs-analytics-toolbar, rs-analytics-chart, rs-analytics-model.
 */
import { LitElement, html, css, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HomeAssistant, RoomConfig, AnalyticsData, AnalyticsDataPoint } from "../types";
import {
  QUICK_RANGE_DAYS,
  haTimeZone,
  isoDateInZone,
  quickRange,
  startOfDayInZone,
} from "../utils/analytics-time";
import { localize, type TranslationKey } from "../utils/localize";
import "./analytics/rs-analytics-toolbar";
import "./analytics/rs-analytics-chart";
import "./analytics/rs-analytics-rhythm";
import "./analytics/rs-energy-analytics-chart";
import "./analytics/rs-analytics-model";
import "./analytics/rs-analytics-summary";

type ComparisonRoom = Record<string, string | number | null | string[]>;

/** What a room can show: the summary, chart and model card use the same flags (no price here). */
function roomFlags(room: RoomConfig | undefined) {
  // Older stored rooms may still carry the legacy `acs` list instead of `devices`
  const hasAc = (room?.devices ?? []).some((d) => d.type === "ac") || (room?.acs?.length ?? 0) > 0;
  return {
    canHeat: room?.climate_mode !== "cool_only",
    canCool: room?.climate_mode !== "heat_only" && hasAc,
    hasWindowSensor: (room?.window_sensors?.length ?? 0) > 0,
  };
}

/** Sides a room is judged on, same rule as the summary (one-sided rooms on their own side only). */
function bandSides(mode: string | undefined): "both" | "heat" | "cool" {
  if (mode === "heat_only") return "heat";
  if (mode === "cool_only") return "cool";
  return "both";
}

/** The 2.0 chart reads `humidity`; the fork records `current_humidity` (kept for the export). */
function withHumidity(data: AnalyticsData): AnalyticsData {
  const alias = (p: AnalyticsDataPoint) =>
    p.humidity == null && p.current_humidity != null ? { ...p, humidity: p.current_humidity } : p;
  return {
    ...data,
    detail: (data.detail ?? []).map(alias),
    history: (data.history ?? []).map(alias),
  };
}

/**
 * For the chart only: with a backtest (`model.backtest`) the past `predicted_temp` is the
 * model one hour ahead and the chart draws it; without one it may still be the forecast end
 * recorded at the time, so the past points go without it (no line labeled as something it is
 * not). The export keeps what the backend sent.
 */
function forChart(data: AnalyticsData | null): AnalyticsData | null {
  if (!data || data.model?.backtest) return data;
  const past = (p: AnalyticsDataPoint) => ({ ...p, predicted_temp: null });
  return { ...data, detail: data.detail.map(past), history: data.history.map(past) };
}

@customElement("rs-analytics")
export class RsAnalytics extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ type: Object }) public rooms: Record<string, RoomConfig> = {};
  @property() public initialRoom = "";
  @property() public controlMode: "mpc" | "bangbang" = "bangbang";

  @state() private _selectedRoom = "";
  @state() private _rangeStart: number = new Date(new Date().setHours(0, 0, 0, 0)).getTime();
  @state() private _rangeEnd: number = Date.now();
  @state() private _data: AnalyticsData | null = null;
  @state() private _chartAnchor: number = Date.now();
  @state() private _loading = false;
  @state() private _activeQuick: string | null = "24h";
  @state() private _comparison: ComparisonRoom[] = [];
  @state() private _comparisonInfoExpanded = false;
  private _pointsOf: AnalyticsData | null = null;
  private _chartOf: AnalyticsData | null = null;
  private _chartCache: AnalyticsData | null = null;
  private _pointsCache: AnalyticsDataPoint[] = [];
  private _zoneApplied = false;

  private _refreshInterval?: ReturnType<typeof setInterval>;

  private static readonly _comparisonQualityKeys: Record<string, TranslationKey> = {
    insufficient_samples: "analytics.comparison_quality_insufficient_samples",
    no_power_measurements: "analytics.comparison_quality_no_power_measurements",
    history_gaps: "analytics.comparison_quality_history_gaps",
  };

  connectedCallback() {
    super.connectedCallback();
    this._refreshInterval = setInterval(() => this._silentRefresh(), 60_000);
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    if (this._refreshInterval) {
      clearInterval(this._refreshInterval);
      this._refreshInterval = undefined;
    }
  }

  protected willUpdate(changedProps: Map<string, unknown>) {
    // Browser midnight until hass is known, then the quick range in Home Assistant's zone
    if (!this._zoneApplied && this.hass && this._activeQuick) {
      this._zoneApplied = true;
      this._applyQuickRange();
    }
    if (changedProps.has("initialRoom") && this.initialRoom) {
      this._selectedRoom = this.initialRoom;
    }
    let autoSelected = false;
    if (changedProps.has("rooms") && !this._selectedRoom) {
      const configured = Object.keys(this.rooms);
      if (configured.length > 0) {
        this._selectedRoom = configured[0];
        autoSelected = true;
        this.dispatchEvent(
          new CustomEvent("room-selected", {
            detail: { areaId: configured[0] },
            bubbles: true,
            composed: true,
          }),
        );
      }
    }
    if (
      autoSelected ||
      changedProps.has("_selectedRoom") ||
      changedProps.has("_rangeStart") ||
      changedProps.has("_rangeEnd")
    ) {
      if (this._selectedRoom) {
        this._fetchData();
      }
    }
  }

  protected render() {
    const l = this.hass.language;
    const room = this.rooms[this._selectedRoom];
    const flags = roomFlags(room);
    const sides = bandSides(room?.climate_mode);

    return html`
      <header class="analytics-intro">
        <div class="eyebrow">ROOMMIND / ${localize("tabs.analytics", l)}</div>
        <h1>${localize("analytics.overview_title", l)}</h1>
        <p>${localize("analytics.overview_hint", l)}</p>
      </header>
      <rs-analytics-toolbar
        .hass=${this.hass}
        .rooms=${this.rooms}
        .selectedRoom=${this._selectedRoom}
        .rangeStart=${this._rangeStart}
        .rangeEnd=${this._rangeEnd}
        .activeQuick=${this._activeQuick}
        .data=${this._data}
        .language=${l}
        @room-selected=${this._onRoomSelected}
        @range-changed=${this._onRangeChanged}
      ></rs-analytics-toolbar>
      ${this._selectedRoom
        ? this._loading
          ? html`<div class="loading">${localize("panel.loading", l)}</div>`
          : html`
              ${!this.rooms[this._selectedRoom]?.is_outdoor
                ? html`<rs-analytics-summary
                    .hass=${this.hass}
                    .stats=${this._data?.stats ?? null}
                    .occupancy=${this._data?.occupancy ?? null}
                    .points=${this._points()}
                    .rangeStart=${this._rangeStart}
                    .rangeEnd=${this._rangeEnd}
                    .bandSides=${sides}
                    .canHeat=${flags.canHeat}
                    .canCool=${flags.canCool}
                    .hasWindowSensor=${flags.hasWindowSensor}
                    .showPrice=${false}
                    .language=${l}
                  ></rs-analytics-summary>`
                : nothing}
              <rs-analytics-chart
                .hass=${this.hass}
                .data=${this._chartData()}
                .rangeStart=${this._rangeStart}
                .rangeEnd=${this._rangeEnd}
                .chartAnchor=${this._chartAnchor}
                .language=${l}
                .isOutdoor=${this.rooms[this._selectedRoom]?.is_outdoor ?? false}
                .targetBand=${sides}
                .showPrice=${false}
              ></rs-analytics-chart>
              ${!this.rooms[this._selectedRoom]?.is_outdoor && this._data?.rhythm
                ? html`<rs-analytics-rhythm
                    .hass=${this.hass}
                    .rhythm=${this._data.rhythm}
                    .rangeStart=${this._rangeStart}
                    .rangeEnd=${this._rangeEnd}
                    .language=${l}
                    .canHeat=${flags.canHeat}
                    .canCool=${flags.canCool}
                    .hasWindowSensor=${flags.hasWindowSensor}
                    .bandSides=${sides}
                    @day-selected=${this._onDaySelected}
                  ></rs-analytics-rhythm>`
                : nothing}
              ${!this.rooms[this._selectedRoom]?.is_outdoor
                ? html` <rs-energy-analytics-chart
                      .hass=${this.hass}
                      .data=${this._data}
                      .rangeStart=${this._rangeStart}
                      .rangeEnd=${this._rangeEnd}
                      .chartAnchor=${this._chartAnchor}
                      .language=${l}
                    ></rs-energy-analytics-chart>
                    ${this._comparison.length > 1
                      ? html`<ha-card class="comparison">
                          <div class="comparison-header">
                            <h3>${localize("analytics.comparison_title", l)}</h3>
                            <ha-icon
                              class="info-icon ${this._comparisonInfoExpanded ? "info-active" : ""}"
                              icon="mdi:information-outline"
                              @click=${() => {
                                this._comparisonInfoExpanded = !this._comparisonInfoExpanded;
                              }}
                            ></ha-icon>
                          </div>
                          ${this._comparisonInfoExpanded
                            ? html`<div class="info-panel comparison-info-panel">
                                ${localize("analytics.comparison_info", l)}
                              </div>`
                            : nothing}
                          <table>
                            <thead>
                              <tr>
                                <th>${localize("analytics.comparison_room", l)}</th>
                                <th>kWh</th>
                                <th>€</th>
                                <th>${localize("analytics.comparison_active", l)}</th>
                                <th>${localize("analytics.comparison_efficiency", l)}</th>
                                <th>${localize("analytics.comparison_target", l)}</th>
                              </tr>
                            </thead>
                            <tbody>
                              ${this._comparison.map(
                                (room) =>
                                  html`<tr>
                                    <td>
                                      ${room.name}
                                      ${Array.isArray(room.data_quality) && room.data_quality.length
                                        ? html`<div class="comparison-quality">
                                            ${localize("analytics.comparison_data_incomplete", l)}:
                                            ${room.data_quality
                                              .map((issue) =>
                                                localize(
                                                  RsAnalytics._comparisonQualityKeys[issue] ??
                                                    "analytics.comparison_data_incomplete",
                                                  l,
                                                ),
                                              )
                                              .join(", ")}
                                          </div>`
                                        : nothing}
                                    </td>
                                    <td>${room.energy_kwh ?? "—"}</td>
                                    <td>${room.cost_eur ?? "—"}</td>
                                    <td>
                                      ${room.active_minutes != null
                                        ? `${room.active_minutes} min`
                                        : "—"}
                                    </td>
                                    <td>${room.delta_t_per_kwh ?? "—"}</td>
                                    <td>
                                      ${room.target_reach_minutes != null
                                        ? `${room.target_reach_minutes} min`
                                        : "—"}
                                    </td>
                                  </tr>`,
                              )}
                            </tbody>
                          </table>
                        </ha-card>`
                      : nothing}
                    <rs-analytics-model
                      .hass=${this.hass}
                      .data=${this._data}
                      .language=${l}
                      .controlMode=${"mpc"}
                      .managed=${!room?.temperature_sensor}
                      .canHeat=${flags.canHeat}
                      .canCool=${flags.canCool}
                      .boostHours=${null}
                      .areaId=${this._selectedRoom}
                      @source-reset=${() => this._fetchData()}
                    ></rs-analytics-model>`
                : nothing}
            `
        : html`
            <div class="no-data">
              <ha-icon icon="mdi:chart-line" style="--mdc-icon-size: 48px; opacity: 0.4"></ha-icon>
              <p>${localize("analytics.select_room", l)}</p>
            </div>
          `}
    `;
  }

  /** Sides the selected room acts on: one-sided rooms are only judged on their own side. */
  /** History and detail as loaded; one array per answer so the summary does not redraw needlessly. */
  private _points(): AnalyticsDataPoint[] {
    const data = this._data;
    if (!data) return [];
    if (this._pointsOf !== data) {
      this._pointsOf = data;
      this._pointsCache = [...data.history, ...data.detail];
    }
    return this._pointsCache;
  }

  /** The chart's copy of the data, one per answer so the chart does not redraw needlessly. */
  private _chartData(): AnalyticsData | null {
    if (this._chartOf !== this._data) {
      this._chartOf = this._data;
      this._chartCache = forChart(this._data);
    }
    return this._chartCache;
  }

  /** Recompute the active quick range up to now (today moves on, a new day starts at midnight). */
  private _applyQuickRange() {
    const days = this._activeQuick ? QUICK_RANGE_DAYS[this._activeQuick] : undefined;
    if (!days) return;
    const { start, end } = quickRange(days, haTimeZone(this.hass));
    this._rangeStart = start;
    this._rangeEnd = end;
  }

  private _onRoomSelected(e: CustomEvent) {
    const areaId = e.detail.areaId;
    if (areaId && areaId !== this._selectedRoom) {
      this._selectedRoom = areaId;
      this.dispatchEvent(
        new CustomEvent("room-selected", {
          detail: { areaId },
          bubbles: true,
          composed: true,
        }),
      );
    }
  }

  private _onRangeChanged(e: CustomEvent) {
    const { activeQuick, rangeStart, rangeEnd, chartAnchor } = e.detail;
    this._activeQuick = activeQuick;
    this._rangeStart = rangeStart;
    this._rangeEnd = rangeEnd;
    this._chartAnchor = chartAnchor;
  }

  /** A day picked in the rhythm card becomes the chart's range (today: the live 24 h). */
  private _onDaySelected = async (e: CustomEvent<string>) => {
    const now = Date.now();
    const zone = haTimeZone(this.hass);
    const start = startOfDayInZone(e.detail, zone);
    const today = e.detail === isoDateInZone(now, zone);
    this._activeQuick = today ? "24h" : null;
    this._rangeStart = start;
    // The day's last second: midnight of the next day minus one, found via noon (DST)
    const end = startOfDayInZone(isoDateInZone(start + 36 * 3600_000, zone), zone) - 1000;
    this._rangeEnd = today ? now : end;
    this._chartAnchor = this._rangeEnd;
    await this.updateComplete;
    const smooth = !matchMedia("(prefers-reduced-motion: reduce)").matches;
    this.renderRoot
      ?.querySelector("rs-analytics-chart")
      ?.scrollIntoView({ block: "nearest", behavior: smooth ? "smooth" : "auto" });
  };

  private _buildWsParams(): Record<string, unknown> {
    return {
      type: "roommind/analytics/get",
      area_id: this._selectedRoom,
      start_ts: this._rangeStart / 1000,
      end_ts: this._rangeEnd / 1000,
    };
  }

  private async _fetchData() {
    if (!this._selectedRoom) return;
    this._loading = true;
    this._data = null;
    this._chartAnchor = this._rangeEnd;

    try {
      const result = await this.hass.callWS<AnalyticsData>(this._buildWsParams());
      this._data = withHumidity(result);
      try {
        const comparison = await this.hass.callWS<{ rooms: ComparisonRoom[] }>({
          type: "roommind/analytics/compare",
          start_ts: this._rangeStart / 1000,
          end_ts: this._rangeEnd / 1000,
        });
        this._comparison = comparison.rooms;
      } catch (err) {
        // eslint-disable-next-line no-console
        console.debug("[RoomMind] comparison:", err);
      }
    } catch (err) {
      // eslint-disable-next-line no-console
      console.debug("[RoomMind] fetchData:", err);
      this._data = null;
    } finally {
      this._loading = false;
    }
  }

  private async _silentRefresh() {
    if (!this._selectedRoom || this._loading) return;
    try {
      const result = await this.hass.callWS<AnalyticsData>(this._buildWsParams());
      this._data = withHumidity(result);
      try {
        const comparison = await this.hass.callWS<{ rooms: ComparisonRoom[] }>({
          type: "roommind/analytics/compare",
          start_ts: this._rangeStart / 1000,
          end_ts: this._rangeEnd / 1000,
        });
        this._comparison = comparison.rooms;
      } catch (err) {
        // eslint-disable-next-line no-console
        console.debug("[RoomMind] comparison:", err);
      }
      this._chartAnchor = Date.now();
    } catch (err) {
      // eslint-disable-next-line no-console
      console.debug("[RoomMind] silentRefresh:", err);
    }
  }

  static styles = css`
    :host {
      display: block;
    }
    .analytics-intro {
      padding: 8px 2px 24px;
    }
    .analytics-intro .eyebrow {
      font-size: 10px;
      letter-spacing: 0.14em;
      font-weight: 750;
      text-transform: uppercase;
      color: var(--secondary-text-color);
    }
    .analytics-intro h1 {
      margin: 9px 0 7px;
      font-size: clamp(25px, 3vw, 34px);
      line-height: 1.2;
      letter-spacing: -0.04em;
      font-weight: 750;
    }
    .analytics-intro p {
      margin: 0;
      max-width: 650px;
      font-size: 13px;
      line-height: 1.6;
      color: var(--secondary-text-color);
    }

    .no-data {
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      padding: 80px 16px;
      text-align: center;
      color: var(--secondary-text-color);
    }

    .no-data p {
      font-size: 15px;
      max-width: 400px;
      line-height: 1.5;
      margin-top: 16px;
    }

    .loading {
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 80px 16px;
      color: var(--secondary-text-color);
      font-size: 14px;
    }

    .comparison {
      margin: 0 0 16px;
      overflow-x: auto;
      padding: 12px 16px;
    }
    .comparison-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 10px;
    }
    .comparison h3 {
      margin: 0;
      font-size: 16px;
    }
    .comparison-info-panel {
      margin-bottom: 10px;
    }
    .comparison-quality {
      margin-top: 3px;
      color: var(--warning-color, #ff9800);
      font-size: 11px;
      white-space: normal;
    }
    .info-icon {
      --mdc-icon-size: 20px;
      color: var(--secondary-text-color);
      cursor: pointer;
      opacity: 0.5;
    }
    .info-icon.info-active {
      color: var(--primary-color);
      opacity: 1;
    }
    .info-panel {
      padding: 12px;
      border-radius: 8px;
      background: var(--secondary-background-color, rgba(128, 128, 128, 0.06));
      font-size: 13px;
      line-height: 1.6;
      color: var(--secondary-text-color);
    }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 13px;
    }
    th,
    td {
      padding: 8px;
      text-align: right;
      border-top: 1px solid var(--divider-color);
      white-space: nowrap;
    }
    th:first-child,
    td:first-child {
      text-align: left;
    }
  `;
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-analytics": RsAnalytics;
  }
}
