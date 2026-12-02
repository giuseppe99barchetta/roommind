import { LitElement, html, css, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HeatSourceChoice, HomeAssistant } from "../../types";
import { localize, type TranslationKey } from "../../utils/localize";
import { tokens } from "../../styles/tokens";
import "./rs-segmented";

type Option = HeatSourceChoice["mode"];

/**
 * A person's heat source choice for the whole house (no areaId) or one room, with how long it
 * lasts. Saved at once through roommind/heat_source/set; the boiler's own rules still apply.
 */
@customElement("rs-heat-source-choice")
export class RsHeatSourceChoice extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ type: String }) public areaId = "";
  @property({ attribute: false }) public choice?: HeatSourceChoice;
  /** Default length (min) of a new choice, 0 = until changed. */
  @property({ type: Number }) public defaultMinutes = 120;
  @state() private _minutes: number | null = null;
  @state() private _saving = false;
  @state() private _error = "";

  static styles = [
    tokens,
    css`
      :host {
        display: flex;
        flex-direction: column;
        gap: var(--rs-space-2);
      }
      .note {
        margin: 0;
        color: var(--secondary-text-color);
        font-size: 13px;
      }
      .error {
        color: var(--error-color);
      }
    `,
  ];

  /** The choice now: an ended one is back to automatic (house) or to the house (room). */
  private _current(): Option {
    const fallback: Option = this.areaId ? "house" : "auto";
    const choice = this.choice;
    if (!choice || (choice.until != null && choice.until * 1000 <= Date.now())) return fallback;
    return choice.mode;
  }

  render() {
    const l = this.hass.language;
    const modes: Option[] = [
      ...(this.areaId ? (["house"] as Option[]) : []),
      "auto",
      "radiators",
      "ac",
      "both",
    ];
    const current = this._current();
    const minutes = this._minutes ?? this.defaultMinutes;
    const until = this.choice?.until && current === this.choice.mode ? this.choice.until : null;
    return html`
      <rs-segmented
        wrap
        .label=${localize("heat_choice.label", l)}
        .options=${modes.map((m) => ({
          value: m,
          label: localize(`heat_choice.${m}` as TranslationKey, l),
        }))}
        .value=${current}
        ?disabled=${this._saving}
        @value-changed=${(e: CustomEvent<{ value: Option }>) => this._set(e.detail.value)}
      ></rs-segmented>
      <rs-segmented
        wrap
        size="sm"
        .label=${localize("heat_choice.duration", l)}
        .options=${[60, 120, 240, 0].map((m) => ({
          value: String(m),
          label: m
            ? localize("heat_choice.hours", l, { n: m / 60 })
            : localize("heat_choice.until_changed", l),
        }))}
        .value=${String(minutes)}
        @value-changed=${(e: CustomEvent<{ value: string }>) => {
          this._minutes = Number(e.detail.value);
        }}
      ></rs-segmented>
      <p class="note">
        ${until
          ? localize("heat_choice.until", l, {
              time: new Intl.DateTimeFormat(l, { hour: "2-digit", minute: "2-digit" }).format(
                new Date(until * 1000),
              ),
            })
          : nothing}
        ${localize("heat_choice.hint", l)}
      </p>
      ${this._error ? html`<p class="note error" role="alert">${this._error}</p>` : nothing}
    `;
  }

  private async _set(mode: Option) {
    this._saving = true;
    this._error = "";
    try {
      const result = await this.hass.callWS<HeatSourceChoice>({
        type: "roommind/heat_source/set",
        mode,
        ...(this.areaId ? { area_id: this.areaId } : {}),
        minutes: this._minutes ?? this.defaultMinutes,
      });
      this.choice = result;
      this.dispatchEvent(
        new CustomEvent("heat-source-choice-changed", {
          detail: result,
          bubbles: true,
          composed: true,
        }),
      );
    } catch (err) {
      this._error = (err as { message?: string })?.message ?? String(err);
    } finally {
      this._saving = false;
    }
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-heat-source-choice": RsHeatSourceChoice;
  }
}
