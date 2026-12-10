/**
 * rs-statistics – How the heating runs over time: blocks of the shared outdoor unit, energy,
 * comfort, waits, the boiler, and the settings that changed meanwhile.
 */
import { LitElement, html, css, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HeatingGroupStats, HeatingStatistics, HomeAssistant } from "../types";
import { formatDayTime, formatIsoDay, haTimeZone, isoDateInZone } from "../utils/analytics-time";
import { formatHours, formatMinutes, formatNumber, formatPercent } from "../utils/format";
import {
  areaName,
  entityName,
  metricsFor,
  metricValue,
  settingLabel,
  settingValue,
  shiftDay,
  waitTotal,
  type StatMetric,
} from "../utils/heating-statistics";
import { localize, type TranslationKey } from "../utils/localize";
import { tempUnit, toDisplayDelta } from "../utils/temperature";
import { alertStyles, tokens } from "../styles/tokens";
import "./shared/rs-list-card";
import "./shared/rs-segmented";
import "./shared/rs-stat-tile";
import "./statistics/rs-day-bars";
import "./statistics/rs-run-timeline";

const PERIODS = [7, 14, 30, 90];
const BACK = "M15.41,16.58L10.83,12L15.41,7.41L14,6L8,12L14,18L15.41,16.58Z";
const FORWARD = "M8.59,16.58L13.17,12L8.59,7.41L10,6L16,12L10,18L8.59,16.58Z";

type Format = (value: number) => string;

@customElement("rs-statistics")
export class RsStatistics extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;

  @state() private _data: HeatingStatistics | null = null;
  @state() private _days = 7;
  /** Day of the timeline, null for today (it keeps updating past midnight). */
  @state() private _day: string | null = null;
  @state() private _group = "";
  @state() private _metric: StatMetric = "blocks";
  @state() private _failed = false;
  @state() private _loading = false;

  private _request = 0;
  private _timer?: ReturnType<typeof setInterval>;

  connectedCallback() {
    super.connectedCallback();
    this._timer = setInterval(() => this._load(), 60_000);
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    clearInterval(this._timer);
  }

  protected firstUpdated() {
    this._load();
  }

  private async _load(): Promise<void> {
    const request = ++this._request;
    this._loading = true;
    try {
      const data = await this.hass.callWS<HeatingStatistics>({
        type: "roommind/statistics/get",
        days: this._days,
        ...(this._day ? { timeline_day: this._day } : {}),
      });
      if (request !== this._request) return;
      this._data = data;
      this._failed = false;
    } catch (err) {
      if (request !== this._request) return;
      // eslint-disable-next-line no-console
      console.debug("[RoomMind] statistics:", err);
      this._failed = true;
    }
    this._loading = false;
  }

  render() {
    const l = this.hass.language;
    const data = this._data;
    return html`
      <header>
        <h1>${localize("statistics.title", l)}</h1>
        <p>${localize("statistics.intro", l)}</p>
      </header>
      ${this._failed
        ? html`<div class="rs-alert" role="alert">
            ${localize("statistics.load_failed", l)}
            <button class="link" @click=${this._load}>${localize("common.retry", l)}</button>
          </div>`
        : nothing}
      ${data
        ? html`<div class="page ${this._loading ? "loading" : ""}">${this._renderPage(data)}</div>`
        : this._failed
          ? nothing
          : html`<div>${localize("panel.loading", l)}</div>`}
    `;
  }

  private _renderPage(data: HeatingStatistics) {
    const l = this.hass.language;
    const group = data.groups.find((g) => g.id === this._group) ?? data.groups[0];
    return html`
      <div class="filters">
        <rs-segmented
          size="sm"
          wrap
          .label=${localize("analytics.range", l)}
          .options=${PERIODS.map((days) => ({
            value: String(days),
            label: localize("statistics.days", l, { n: days }),
          }))}
          .value=${String(this._days)}
          @value-changed=${(e: CustomEvent<{ value: string }>) => {
            this._days = Number(e.detail.value);
            this._load();
          }}
        ></rs-segmented>
        ${data.groups.length > 1
          ? html`<rs-segmented
              size="sm"
              wrap
              .label=${localize("statistics.group", l)}
              .options=${data.groups.map((g) => ({ value: g.id, label: this._groupName(g) }))}
              .value=${group.id}
              @value-changed=${(e: CustomEvent<{ value: string }>) => {
                this._group = e.detail.value;
              }}
            ></rs-segmented>`
          : nothing}
      </div>
      ${data.since
        ? html`<p class="note">
            ${localize("statistics.since", l, {
              date: formatIsoDay(data.since, l, { dateStyle: "medium" }),
              hours: formatHours(data.system.current.observed_hours, l),
            })}
            ${data.system.previous ? nothing : localize("statistics.no_previous", l)}
          </p>`
        : html`<p class="note">${localize("statistics.empty", l)}</p>`}
      ${data.outdoor_check.suspect ? this._renderSensorWarning(data) : nothing}
      ${group ? this._renderGroup(group) : nothing} ${this._renderHome(data)}
      ${this._renderDays(data, group)} ${this._renderTimeline(data, group)}
      ${this._renderRooms(data)} ${this._renderCosts(data)} ${this._renderChanges(data)}
      <rs-list-card .heading=${localize("statistics.how_title", l)}>
        <ul class="body">
          ${(["blocks", "energy", "compare", "boiler"] as const).map(
            (part) => html`<li>${localize(`statistics.how_${part}`, l)}</li>`,
          )}
        </ul>
      </rs-list-card>
    `;
  }

  private _groupName(group: HeatingGroupStats): string {
    return group.name || group.members.map((id) => entityName(id, this.hass)).join(", ");
  }

  private _renderSensorWarning(data: HeatingStatistics) {
    const check = data.outdoor_check;
    return html`<div class="warning" role="status">
      ${localize("statistics.sensor_warning", this.hass.language, {
        sensor: check.entity_id
          ? entityName(check.entity_id, this.hass)
          : localize("statistics.setting.outdoor_temp_sensor", this.hass.language),
        n: check.suspicious,
        total: check.total,
      })}
    </div>`;
  }

  /** A figure, its details, and the same figure of the period before. */
  private _tile(
    icon: string,
    key: string,
    format: Format,
    value: number | null,
    previous: number | null | undefined,
    detail = "",
  ) {
    const l = this.hass.language;
    const before =
      previous == null ? "" : localize("statistics.before", l, { value: format(previous) });
    return html`<rs-stat-tile
      .icon=${icon}
      .label=${localize(`statistics.${key}` as TranslationKey, l)}
      .info=${localize(`statistics.${key}_info` as TranslationKey, l)}
      .value=${value === null ? "—" : format(value)}
      .sub=${[detail, before].filter(Boolean).join(" · ")}
      ?pending=${value === null}
    ></rs-stat-tile>`;
  }

  private _minutes: Format = (value) => formatMinutes(value, this.hass.language);
  private _hours: Format = (value) => formatHours(value, this.hass.language);
  private _percent: Format = (value) => formatPercent(value, this.hass);
  private _count: Format = (value) => formatNumber(value, this.hass, 0, 1);
  private _kwh: Format = (value) => `${formatNumber(value, this.hass, 2)} kWh`;
  // Fixed decimals so a column of gaps lines up ("0,20", not "0,2" under "0,58")
  private _gap = (value: number, decimals = 2) =>
    `${formatNumber(toDisplayDelta(value, this.hass), this.hass, decimals)} ${tempUnit(this.hass)}`;

  private _renderGroup(group: HeatingGroupStats) {
    const l = this.hass.language;
    const now = group.current;
    const before = group.previous;
    const under20 = (n: number, total: number) =>
      total ? localize("statistics.under_20", l, { n, total }) : "";
    return html`
      <h2>${this._groupName(group)}</h2>
      <div class="tiles">
        ${this._tile(
          "mdi:restart",
          "blocks_per_day",
          this._count,
          now.blocks_per_day,
          before?.blocks_per_day,
          localize("statistics.total", l, { n: now.blocks }),
        )}
        ${this._tile(
          "mdi:timer-outline",
          "median_minutes",
          this._minutes,
          now.median_minutes,
          before?.median_minutes,
          under20(now.short_blocks, now.timed_blocks),
        )}
        ${this._tile(
          "mdi:timer-sand",
          "median_pause",
          this._minutes,
          now.median_pause,
          before?.median_pause,
          under20(now.short_pauses, now.pauses),
        )}
        ${group.members.length > 1
          ? this._tile(
              "mdi:layers-outline",
              "overlap_share",
              this._percent,
              now.overlap_share,
              before?.overlap_share,
              now.single_share === null
                ? ""
                : localize("statistics.single", l, { share: this._percent(now.single_share) }),
            )
          : nothing}
        ${this._tile(
          "mdi:scale-balance",
          "kwh_per_degree_day",
          this._kwh,
          now.kwh_per_degree_day,
          before?.kwh_per_degree_day,
          localize("statistics.energy_days", l, { n: now.energy_days }),
        )}
        ${this._tile(
          "mdi:lightning-bolt-outline",
          "kwh",
          this._kwh,
          now.kwh,
          before?.kwh,
          now.cost === null ? "" : `${formatNumber(now.cost, this.hass, 2)} €`,
        )}
      </div>
    `;
  }

  private _renderHome(data: HeatingStatistics) {
    const l = this.hass.language;
    const now = data.system.current;
    const before = data.system.previous;
    return html`
      <h2>${localize("statistics.home", l)}</h2>
      <div class="tiles">
        ${this._tile(
          "mdi:thermometer-low",
          "shortfall",
          this._gap,
          now.shortfall,
          before?.shortfall,
        )}
        ${this._tile(
          "mdi:pause-circle-outline",
          "waits",
          this._hours,
          now.observed_hours ? waitTotal(now.wait_hours) : null,
          before ? waitTotal(before.wait_hours) : null,
          localize("statistics.waits_detail", l, {
            power: this._hours(now.wait_hours.power),
            pause: this._hours(now.wait_hours.min_off),
            margin: this._hours(now.wait_hours.start_margin),
            slots: this._hours(now.wait_hours.max_active ?? 0),
          }),
        )}
        ${this._tile(
          "mdi:swap-horizontal",
          "switches",
          this._count,
          now.observed_hours ? now.switches : null,
          before?.switches,
          now.observed_hours
            ? localize("statistics.per_day", l, {
                n: this._count((now.switches * 24) / now.observed_hours),
              })
            : "",
        )}
        ${now.boiler_hours === null
          ? nothing
          : this._tile(
              "mdi:fire",
              "boiler_hours",
              this._hours,
              now.observed_hours ? now.boiler_hours : null,
              before?.boiler_hours,
              localize("statistics.total_starts", l, { n: now.boiler_starts ?? 0 }),
            )}
        ${this._tile(
          "mdi:snowflake-thermometer",
          "degree_days",
          this._count,
          now.degree_days,
          before?.degree_days,
          now.outdoor === null
            ? ""
            : localize("statistics.outdoor_mean", l, {
                temp: `${formatNumber(
                  this._outdoor(now.outdoor),
                  this.hass,
                  0,
                  1,
                )} ${tempUnit(this.hass)}`,
              }),
        )}
      </div>
    `;
  }

  /** The estimated cost of heat from both sources. It never changes the control. */
  private _renderCosts(data: HeatingStatistics) {
    const l = this.hass.language;
    const costs = data.costs;
    const price: Format = (value) => `${formatNumber(value, this.hass, 3)} €/kWh`;
    const temp = (value: number) =>
      `${formatNumber(this._outdoor(value), this.hass, 0, 1)} ${tempUnit(this.hass)}`;
    const verdict = costs.cheaper
      ? localize(`statistics.cost_cheaper_${costs.cheaper}` as TranslationKey, l)
      : costs.missing.length
        ? localize("statistics.cost_missing", l, {
            values: costs.missing
              .map((key) =>
                localize(
                  (key === "energy_price_per_kwh"
                    ? "settings.energy_price"
                    : `settings.costs.${key}`) as TranslationKey,
                  l,
                ),
              )
              .join(", "),
          })
        : localize("statistics.cost_no_outdoor", l);
    return html`
      <h2>${localize("statistics.costs", l)}</h2>
      <p class="note">${verdict}</p>
      <div class="tiles">
        ${this._tile("mdi:fire", "boiler_cost", price, costs.boiler_cost, null)}
        ${this._tile(
          "mdi:heat-pump-outline",
          "ac_cost",
          price,
          costs.ac_cost,
          null,
          costs.cop === null || costs.outdoor === null
            ? ""
            : localize("statistics.cost_cop_now", l, {
                cop: formatNumber(costs.cop, this.hass, 0, 2),
                temp: temp(costs.outdoor),
              }),
        )}
        ${this._tile(
          "mdi:scale-balance",
          "break_even_cop",
          (value) => formatNumber(value, this.hass, 0, 2),
          costs.break_even_cop,
          null,
          costs.break_even_outdoor === null
            ? ""
            : localize("statistics.cost_equal_at", l, { temp: temp(costs.break_even_outdoor) }),
        )}
      </div>
      <p class="note">${localize("statistics.cost_note", l)}</p>
    `;
  }

  /** An absolute temperature in the user's unit. */
  private _outdoor(celsius: number): number {
    return tempUnit(this.hass) === "°F" ? (celsius * 9) / 5 + 32 : celsius;
  }

  private _metricFormat(metric: StatMetric): Format {
    const formats: Record<StatMetric, Format> = {
      blocks: this._count,
      median_minutes: this._minutes,
      overlap_share: this._percent,
      kwh_per_degree_day: this._kwh,
      shortfall: this._gap,
      power_wait: this._hours,
      boiler_hours: this._hours,
    };
    return formats[metric];
  }

  private _metricLabel(metric: StatMetric): string {
    return localize(`statistics.metric.${metric}` as TranslationKey, this.hass.language);
  }

  private _renderDays(data: HeatingStatistics, group: HeatingGroupStats | undefined) {
    const l = this.hass.language;
    const zone = haTimeZone(this.hass);
    const metrics = metricsFor(!!group, !!data.boiler_entity);
    const metric = metrics.includes(this._metric) ? this._metric : metrics[0];
    const notes: Record<string, string> = {};
    for (const change of data.changes) {
      const date = isoDateInZone(change.ts * 1000, zone);
      const label = settingLabel(change.key, data, this.hass);
      notes[date] = notes[date] ? `${notes[date]}, ${label}` : label;
    }
    const days = data.system.days.map((day, i) => ({
      date: day.date,
      value: metricValue(data, group?.id ?? "", metric, i),
      note: notes[day.date],
    }));
    return html`<rs-list-card .heading=${localize("statistics.by_day", l)}>
      <div class="body">
        <rs-segmented
          size="sm"
          wrap
          .label=${localize("statistics.figure", l)}
          .options=${metrics.map((m) => ({ value: m, label: this._metricLabel(m) }))}
          .value=${metric}
          @value-changed=${(e: CustomEvent<{ value: StatMetric }>) => {
            this._metric = e.detail.value;
          }}
        ></rs-segmented>
        <rs-day-bars
          .hass=${this.hass}
          .days=${days}
          .format=${this._metricFormat(metric)}
          .label=${this._metricLabel(metric)}
          .today=${days[days.length - 1]?.date ?? ""}
          @day-selected=${(e: CustomEvent<{ date: string }>) => this._showDay(e.detail.date)}
        ></rs-day-bars>
        ${data.changes.length
          ? html`<div class="legend">
              <span class="dot"></span>${localize("statistics.change_mark", l)}
            </div>`
          : nothing}
        <details>
          <summary>${localize("statistics.as_table", l)}</summary>
          <div class="scroll">
            <table>
              <thead>
                <tr>
                  <th>${localize("statistics.day", l)}</th>
                  ${metrics.map((m) => html`<th>${this._metricLabel(m)}</th>`)}
                </tr>
              </thead>
              <tbody>
                ${days
                  .map((day, i) => ({ day, i }))
                  .reverse()
                  .map(
                    ({ day, i }) =>
                      html`<tr>
                        <td>${day.date}</td>
                        ${metrics.map((m) => {
                          const value = metricValue(data, group?.id ?? "", m, i);
                          return html`<td>
                            ${value === null ? "—" : this._metricFormat(m)(value)}
                          </td>`;
                        })}
                      </tr>`,
                  )}
              </tbody>
            </table>
          </div>
        </details>
      </div>
    </rs-list-card>`;
  }

  private _today(): string {
    const days = this._data?.system.days ?? [];
    return days[days.length - 1]?.date ?? "";
  }

  private _showDay(date: string) {
    this._day = date >= this._today() ? null : date;
    this._load();
  }

  private _moveDay(by: number) {
    const date = shiftDay(this._day ?? this._today(), by);
    if (date > this._today() || date < (this._data?.since ?? this._today())) return;
    this._showDay(date);
  }

  private _renderTimeline(data: HeatingStatistics, group: HeatingGroupStats | undefined) {
    const l = this.hass.language;
    const timeline = data.timeline;
    const units = [...(group?.members ?? []), ...(data.boiler_entity ? [data.boiler_entity] : [])];
    if (!units.length) return nothing;
    const shown = { ...timeline, runs: timeline.runs.filter(([id]) => units.includes(id)) };
    return html`<rs-list-card .heading=${localize("statistics.timeline", l)}>
      <div class="body">
        <div class="day-nav">
          <ha-icon-button
            .path=${BACK}
            .label=${localize("statistics.previous_day", l)}
            ?disabled=${timeline.date <= (data.since ?? timeline.date)}
            @click=${() => this._moveDay(-1)}
          ></ha-icon-button>
          <span>${formatIsoDay(timeline.date, l, { dateStyle: "medium" })}</span>
          <ha-icon-button
            .path=${FORWARD}
            .label=${localize("statistics.next_day", l)}
            ?disabled=${timeline.date >= this._today()}
            @click=${() => this._moveDay(1)}
          ></ha-icon-button>
        </div>
        <rs-run-timeline .hass=${this.hass} .timeline=${shown} .units=${units}></rs-run-timeline>
      </div>
    </rs-list-card>`;
  }

  private _renderRooms(data: HeatingStatistics) {
    const l = this.hass.language;
    const rooms = Object.entries(data.system.current.rooms);
    if (!rooms.length) return nothing;
    const before = data.system.previous?.rooms ?? {};
    return html`<rs-list-card
      .heading=${localize("statistics.rooms", l)}
      .info=${localize("statistics.rooms_info", l)}
    >
      <div class="body scroll">
        <table>
          <thead>
            <tr>
              <th>${localize("statistics.room", l)}</th>
              <th>${localize("statistics.shortfall", l)}</th>
              <th>${localize("statistics.below", l, { gap: this._gap(0.5, 1) })}</th>
            </tr>
          </thead>
          <tbody>
            ${rooms.map(([id, room]) => {
              const old = before[id];
              const cell = (value: string, previous: string | undefined) =>
                html`<td>
                  ${value}
                  ${previous === undefined
                    ? nothing
                    : html`<span class="old"
                        >${localize("statistics.before", l, { value: previous })}</span
                      >`}
                </td>`;
              return html`<tr>
                <td>${areaName(id, this.hass)}</td>
                ${cell(this._gap(room.shortfall), old && this._gap(old.shortfall))}
                ${cell(this._percent(room.below_share), old && this._percent(old.below_share))}
              </tr>`;
            })}
          </tbody>
        </table>
      </div>
    </rs-list-card>`;
  }

  private _renderChanges(data: HeatingStatistics) {
    if (!data.changes.length) return nothing;
    const l = this.hass.language;
    const zone = haTimeZone(this.hass);
    return html`<rs-list-card
      .heading=${localize("statistics.changes", l)}
      .info=${localize("statistics.changes_info", l)}
    >
      <ul class="body">
        ${[...data.changes].reverse().map(
          (change) =>
            html`<li>
              ${formatDayTime(change.ts * 1000, l, zone)} ·
              ${settingLabel(change.key, data, this.hass)}:
              ${localize("statistics.from_to", l, {
                old: settingValue(change.old, this.hass),
                new: settingValue(change.new, this.hass),
              })}
            </li>`,
        )}
      </ul>
    </rs-list-card>`;
  }

  static styles = [
    tokens,
    alertStyles,
    css`
      :host {
        display: block;
      }

      h1 {
        margin: 0;
        font-size: 24px;
        font-weight: 500;
      }

      h2 {
        margin: 0;
        font-size: var(--rs-font-lg);
        font-weight: 500;
      }

      header p,
      .note {
        margin: var(--rs-space-1) 0 0;
        color: var(--secondary-text-color);
        line-height: 1.5;
      }

      header {
        margin-bottom: var(--rs-space-4);
      }

      .page {
        display: flex;
        flex-direction: column;
        gap: var(--rs-space-4);
        transition: opacity 0.15s;
      }

      .page.loading {
        opacity: 0.75;
      }

      .warning {
        padding: var(--rs-space-3) var(--rs-space-4);
        border-radius: var(--rs-radius-sm);
        background: color-mix(in srgb, var(--rs-warn) 14%, transparent);
        color: var(--rs-warn-text);
        line-height: 1.5;
      }

      .filters {
        display: flex;
        flex-wrap: wrap;
        gap: var(--rs-space-2);
      }

      .filters rs-segmented {
        max-width: 100%;
      }

      .tiles {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(min(100%, 160px), 1fr));
        gap: var(--rs-space-3);
      }

      .tiles rs-stat-tile {
        background: var(--rs-surface);
        border-radius: var(--rs-radius);
      }

      .body {
        padding: var(--rs-space-2) var(--rs-space-4);
        margin: 0;
      }

      ul.body {
        padding-left: 36px;
        line-height: 1.6;
      }

      rs-day-bars,
      details {
        margin-top: var(--rs-space-4);
      }

      summary {
        cursor: pointer;
        min-height: 32px;
      }

      .scroll {
        overflow-x: auto;
      }

      table {
        width: 100%;
        border-collapse: collapse;
        font-size: 13px;
        font-variant-numeric: tabular-nums;
      }

      th,
      td {
        padding: var(--rs-space-2);
        text-align: right;
        vertical-align: top;
        border-bottom: 1px solid var(--rs-border);
      }

      th {
        font-weight: 500;
        color: var(--secondary-text-color);
      }

      th:first-child,
      td:first-child {
        text-align: left;
      }

      .old {
        display: block;
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
      }

      .legend {
        display: flex;
        align-items: center;
        gap: 6px;
        margin-top: var(--rs-space-2);
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
      }

      .dot {
        width: 8px;
        height: 8px;
        border-radius: 50%;
        background: var(--primary-text-color);
      }

      .day-nav {
        display: flex;
        align-items: center;
        gap: var(--rs-space-2);
      }

      .link {
        border: none;
        background: none;
        color: inherit;
        font: inherit;
        text-decoration: underline;
        cursor: pointer;
      }
    `,
  ];
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-statistics": RsStatistics;
  }
}
