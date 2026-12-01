/**
 * rs-run-timeline – One day, one row per device: when each was set to heat. Hatched times
 * were not recorded. Hover, tap or the arrow keys read out a single run.
 */
import { LitElement, html, css, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HeatingTimeline, HomeAssistant } from "../../types";
import { formatClock, haTimeZone } from "../../utils/analytics-time";
import { formatMinutes } from "../../utils/format";
import { entityName } from "../../utils/heating-statistics";
import { localize } from "../../utils/localize";
import { tokens } from "../../styles/tokens";

@customElement("rs-run-timeline")
export class RsRunTimeline extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public timeline: HeatingTimeline | null = null;
  @property({ attribute: false }) public units: string[] = [];

  @state() private _index: number | null = null;

  protected willUpdate(changed: Map<string, unknown>) {
    const before = changed.get("timeline") as HeatingTimeline | null | undefined;
    if (before && before.date !== this.timeline?.date) this._index = null;
  }

  /** Percent of the day (23 or 25 hours when the clocks change). */
  private _position(ts: number): number {
    const { start, end } = this.timeline!;
    return (100 * (ts - start)) / (end - start);
  }

  render() {
    const timeline = this.timeline;
    if (!timeline) return nothing;
    const l = this.hass.language;
    const zone = haTimeZone(this.hass);
    const clock = (ts: number) => formatClock(ts * 1000, l, zone);
    const run = this._index === null ? undefined : timeline.runs[this._index];
    const quarter = (timeline.end - timeline.start) / 4;
    return html`
      <div class="readout" aria-live="polite">
        ${run
          ? html`<strong>${entityName(run[0], this.hass)}</strong>
              <span
                >${clock(run[1])} – ${clock(run[2])} ·
                ${formatMinutes((run[2] - run[1]) / 60, l)}</span
              >`
          : html`<span
              >${localize(
                timeline.runs.length ? "statistics.timeline_hint" : "statistics.timeline_empty",
                l,
              )}</span
            >`}
      </div>
      <div
        class="rows"
        role="group"
        tabindex="0"
        aria-label=${localize("statistics.timeline", l)}
        @keydown=${this._onKey}
      >
        ${this.units.map(
          (unit) =>
            html`<span class="name">${entityName(unit, this.hass)}</span>
              <div class="track">
                ${timeline.gaps.map(
                  ([from, to]) =>
                    html`<span
                      class="gap"
                      style="left: ${this._position(from)}%; width: ${this._position(to) -
                      this._position(from)}%"
                    ></span>`,
                )}
                ${timeline.runs.map(([id, from, to], i) =>
                  id === unit
                    ? html`<span
                        class="run ${i === this._index ? "shown" : ""}"
                        style="left: ${this._position(from)}%; width: ${this._position(to) -
                        this._position(from)}%"
                        @pointerenter=${() => (this._index = i)}
                        @click=${() => (this._index = i)}
                      ></span>`
                    : nothing,
                )}
              </div>`,
        )}
        <span></span>
        <div class="hours" aria-hidden="true">
          ${[0, 1, 2, 3].map((n) => html`<span>${clock(timeline.start + n * quarter)}</span>`)}
        </div>
      </div>
      ${timeline.gaps.length
        ? html`<div class="legend">
            <span class="gap key"></span>${localize("statistics.not_recorded", l)}
          </div>`
        : nothing}
    `;
  }

  private _onKey = (e: KeyboardEvent) => {
    const last = (this.timeline?.runs.length ?? 0) - 1;
    if (last < 0) return;
    if (e.key === "ArrowRight") this._index = Math.min(last, (this._index ?? -1) + 1);
    else if (e.key === "ArrowLeft") this._index = Math.max(0, (this._index ?? last + 1) - 1);
    else return;
    e.preventDefault();
  };

  static styles = [
    tokens,
    css`
      :host {
        display: block;
      }

      .readout {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: 2px var(--rs-space-2);
        min-height: 24px;
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
        font-variant-numeric: tabular-nums;
      }

      .readout strong {
        color: var(--primary-text-color);
        font-size: var(--rs-font-md);
      }

      .rows {
        display: grid;
        grid-template-columns: minmax(70px, max-content) minmax(0, 1fr);
        gap: 6px var(--rs-space-3);
        align-items: center;
        margin-top: var(--rs-space-2);
        font-size: var(--rs-font-sm);
        outline: none;
      }

      .rows:focus-visible {
        outline: 2px solid var(--primary-color);
        outline-offset: 4px;
      }

      .name {
        max-width: 34vw;
        overflow-wrap: anywhere;
      }

      .track {
        position: relative;
        height: 28px;
        border-radius: 4px;
        background: var(--rs-fill);
      }

      .run,
      .track .gap {
        position: absolute;
        top: 0;
        bottom: 0;
      }

      .run {
        min-width: 3px;
        border-radius: 3px;
        box-sizing: border-box;
        border-right: 1px solid var(--rs-surface);
        background: var(--rs-heat);
      }

      .run.shown {
        box-shadow: 0 0 0 2px var(--primary-text-color);
        z-index: 1;
      }

      .gap {
        background: repeating-linear-gradient(
          45deg,
          var(--rs-border-strong) 0 2px,
          transparent 2px 6px
        );
      }

      .hours {
        display: grid;
        grid-template-columns: repeat(4, 1fr);
        font-size: var(--rs-font-xs);
        color: var(--secondary-text-color);
        font-variant-numeric: tabular-nums;
      }

      .legend {
        display: flex;
        align-items: center;
        gap: 6px;
        margin-top: var(--rs-space-2);
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
      }

      .key {
        width: 16px;
        height: 12px;
      }
    `,
  ];
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-run-timeline": RsRunTimeline;
  }
}
