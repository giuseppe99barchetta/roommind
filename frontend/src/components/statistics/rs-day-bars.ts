/**
 * rs-day-bars – One value per day as columns. The line above reads out the chosen day:
 * hover, tap or the arrow keys choose one, a click or Enter opens it (`day-selected`).
 */
import { LitElement, html, css, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HomeAssistant } from "../../types";
import { formatIsoDay } from "../../utils/analytics-time";
import { axisMax } from "../../utils/heating-statistics";
import { localize } from "../../utils/localize";
import { tokens } from "../../styles/tokens";

export interface DayBar {
  date: string;
  /** null: not known, the column stays empty. */
  value: number | null;
  /** What happened that day, e.g. a changed setting. */
  note?: string;
}

@customElement("rs-day-bars")
export class RsDayBars extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public days: DayBar[] = [];
  @property({ attribute: false }) public format: (value: number) => string = String;
  @property({ type: String }) public label = "";
  /** Not over yet: drawn lighter. */
  @property({ type: String }) public today = "";

  @state() private _index: number | null = null;

  /** The chosen day, else the last one with a value. */
  private _shown(): number {
    if (this._index !== null && this._index < this.days.length) return this._index;
    for (let i = this.days.length - 1; i >= 0; i--) if (this.days[i].value !== null) return i;
    return this.days.length - 1;
  }

  render() {
    const day = this.days[this._shown()];
    if (!day) return nothing;
    const l = this.hass.language;
    const max = axisMax(Math.max(0, ...this.days.map((d) => d.value ?? 0)));
    const shown = this._shown();
    const middle = Math.floor((this.days.length - 1) / 2);
    return html`
      <div class="readout" aria-live="polite">
        <strong
          >${day.value === null
            ? localize("statistics.no_value", l)
            : this.format(day.value)}</strong
        >
        <span
          >${formatIsoDay(day.date, l, {
            weekday: "short",
            day: "numeric",
            month: "short",
          })}${day.date === this.today
            ? ` (${localize("statistics.today_partial", l)})`
            : ""}${day.note ? ` · ${day.note}` : ""}</span
        >
      </div>
      <div class="chart">
        <div class="axis" aria-hidden="true">
          <span>${this.format(max)}</span><span>${this.format(max / 2)}</span
          ><span>${this.format(0)}</span>
        </div>
        <div
          class="plot"
          role="group"
          tabindex="0"
          aria-label=${`${this.label}. ${localize("statistics.bars_hint", l)}`}
          @keydown=${this._onKey}
          @pointerleave=${(e: PointerEvent) => {
            if (e.pointerType === "mouse") this._index = null;
          }}
        >
          ${this.days.map(
            (d, i) =>
              html`<div
                class="slot ${i === shown ? "shown" : ""}"
                @pointerenter=${() => (this._index = i)}
                @click=${() => this._pick(i)}
              >
                ${d.note ? html`<span class="mark"></span>` : nothing}
                ${d.value === null
                  ? nothing
                  : html`<span
                      class="bar ${d.date === this.today ? "partial" : ""}"
                      style="height: ${Math.min(100, (100 * d.value) / max)}%"
                    ></span>`}
              </div>`,
          )}
        </div>
        <div class="dates" aria-hidden="true">
          ${[0, middle, this.days.length - 1]
            .filter((i, n, all) => all.indexOf(i) === n)
            .map((i) => html`<span>${formatIsoDay(this.days[i].date, l)}</span>`)}
        </div>
      </div>
    `;
  }

  private _pick(index: number) {
    this._index = index;
    this.dispatchEvent(
      new CustomEvent("day-selected", {
        detail: { date: this.days[index].date },
        bubbles: true,
        composed: true,
      }),
    );
  }

  private _onKey = (e: KeyboardEvent) => {
    const shown = this._shown();
    if (e.key === "ArrowLeft") this._index = Math.max(0, shown - 1);
    else if (e.key === "ArrowRight") this._index = Math.min(this.days.length - 1, shown + 1);
    else if (e.key === "Enter" || e.key === " ") this._pick(shown);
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
        min-height: 28px;
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
      }

      .readout strong {
        font-size: var(--rs-font-lg);
        color: var(--primary-text-color);
        font-variant-numeric: tabular-nums;
      }

      .chart {
        display: grid;
        grid-template-columns: max-content minmax(0, 1fr);
        gap: var(--rs-space-1) var(--rs-space-2);
        margin-top: var(--rs-space-5);
        font-size: var(--rs-font-xs);
        color: var(--secondary-text-color);
        font-variant-numeric: tabular-nums;
      }

      .axis {
        display: flex;
        flex-direction: column;
        justify-content: space-between;
        margin: -6px 0;
        text-align: right;
      }

      .plot {
        display: flex;
        height: 160px;
        border-bottom: 1px solid var(--rs-border-strong);
        background:
          linear-gradient(var(--rs-border), var(--rs-border)) 0 0 / 100% 1px no-repeat,
          linear-gradient(var(--rs-border), var(--rs-border)) 0 50% / 100% 1px no-repeat;
        outline: none;
      }

      .plot:focus-visible {
        outline: 2px solid var(--primary-color);
        outline-offset: 2px;
      }

      .slot {
        position: relative;
        flex: 1 1 0;
        min-width: 0;
        display: flex;
        align-items: flex-end;
        justify-content: center;
        padding: 0 1px;
        cursor: pointer;
      }

      .slot.shown {
        background: var(--rs-fill);
      }

      .bar {
        width: 100%;
        max-width: 24px;
        min-height: 2px;
        border-radius: 4px 4px 0 0;
        background: var(--primary-color);
      }

      .bar.partial {
        opacity: 0.5;
      }

      .mark {
        position: absolute;
        top: -12px;
        left: calc(50% - 4px);
        width: 8px;
        height: 8px;
        border-radius: 50%;
        background: var(--primary-text-color);
      }

      .dates {
        grid-column: 2;
        display: flex;
        justify-content: space-between;
      }
    `,
  ];
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-day-bars": RsDayBars;
  }
}
