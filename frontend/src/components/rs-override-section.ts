import { LitElement, html, css, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HomeAssistant, RoomConfig, RoomLiveData, ClimateMode, OverrideType } from "../types";
import { localize } from "../utils/localize";
import { errorText } from "../utils/errors";
import { tokens } from "../styles/tokens";
import { tempRowStyles } from "../styles/temp-row-styles";
import { tempRow } from "./shared/temp-row";
import {
  NO_OVERRIDE,
  OVERRIDE_DURATIONS_H,
  OVERRIDE_PERMANENT_H,
  isInvalidBand,
  liveOverride,
  overrideBand,
  overrideSetMessage,
  type EffectiveOverride,
} from "../utils/override";
import { formatHours } from "../utils/format";
import { serverNow } from "../utils/server-clock";
import type { RsSegmentOption } from "./shared/rs-segmented";
import "./shared/rs-segmented";

type Choice = "schedule" | OverrideType;
const PERMANENT = "perm";
/** How long an optimistic state waits for the poll to confirm it. */
const OPTIMISTIC_TIMEOUT_MS = 15000;

/**
 * Temporary override of a room: schedule (no override), comfort, eco or a custom band, then
 * how long. Picking a type only arms it; the duration sends it. Tapping the type of a running
 * override arms it again (new duration), tapping the armed type again puts it away. Shows the user's choice at
 * once (optimistic) and fires `override-state` with the effective override whenever that
 * changes, so the hero can show it before the poll confirms.
 */
/**
 * Whether the server's override is the one just sent: same type and end, and for a custom one
 * the same band (comfort/eco bands come from the server's own temps). Type alone would let a poll
 * still carrying the old override of that type undo a changed duration or band.
 */
function overrideMatches(live: RoomLiveData, sent: Omit<EffectiveOverride, "active">): boolean {
  const near = (a: number | null | undefined, b: number | null | undefined, tol: number) =>
    a == null || b == null ? a == null && b == null : Math.abs(a - b) <= tol;
  return (
    !!live.override_active &&
    live.override_type === sent.type &&
    (sent.type !== "custom" ||
      (near(live.override_heat, sent.heat, 0.05) && near(live.override_cool, sent.cool, 0.05))) &&
    // The server stamps the end with its own clock
    near(live.override_until, sent.until, 120)
  );
}

@customElement("rs-override-section")
export class RsOverrideSection extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public config!: RoomConfig;
  @property() public climateMode: ClimateMode = "auto";
  @property({ type: Number }) public comfortHeat = 21.0;
  @property({ type: Number }) public comfortCool = 24.0;
  @property({ type: Number }) public ecoHeat = 17.0;
  @property({ type: Number }) public ecoCool = 27.0;
  @property() public language = "en";
  /** Climate control is off for this room: RoomMind sends nothing, an override would not act. */
  @property({ type: Boolean }) public disabled = false;

  @state() private _overridePending: OverrideType | null = null;
  @state() private _overrideCustomHeat = 21;
  @state() private _overrideCustomCool = 24;
  @state() private _overrideError = "";
  @state() private _optimisticOverride: Omit<EffectiveOverride, "active"> | null = null;
  @state() private _optimisticClear = false;
  private _optimisticSince = 0;
  // A failure rolls back only while its request is still the latest set/clear
  private _opRevision = 0;
  private _lastFired = "";

  static styles = [
    tokens,
    tempRowStyles,
    css`
      :host {
        display: block;
      }

      .qlabel {
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
        margin: var(--rs-space-4) 0 6px;
      }

      .qlabel:first-child {
        margin-top: 0;
      }

      .running {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: var(--rs-space-3);
        margin-top: var(--rs-space-2);
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
      }

      .cancel {
        min-height: var(--rs-touch);
        padding: 0 var(--rs-space-4);
        border: 1px solid var(--rs-border-strong);
        border-radius: 10px;
        background: none;
        color: var(--primary-text-color);
        font: inherit;
        font-size: var(--rs-font-md);
        font-weight: 500;
        cursor: pointer;
      }

      .cancel:focus-visible {
        outline: 2px solid var(--primary-color);
        outline-offset: 2px;
      }

      .custom {
        margin-top: var(--rs-space-1);
      }

      .note {
        margin-top: var(--rs-space-2);
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
      }

      .error {
        color: var(--rs-err-text);
        font-size: var(--rs-font-sm);
        margin-top: var(--rs-space-2);
      }
    `,
  ];

  willUpdate(changedProps: Map<string, unknown>) {
    // Control turned off while a choice is open: the choice must not send an override anymore.
    if (changedProps.has("disabled") && this.disabled) this._overridePending = null;
  }

  updated(changedProps: Map<string, unknown>) {
    // Clear optimistic state once server data catches up (or never will).
    if (changedProps.has("config") && this.config?.live) {
      const live = this.config.live;
      const expired = Date.now() - this._optimisticSince > OPTIMISTIC_TIMEOUT_MS;
      if (
        this._optimisticOverride &&
        (overrideMatches(live, this._optimisticOverride) || expired)
      ) {
        this._optimisticOverride = null;
      }
      if (this._optimisticClear && (!live.override_active || expired)) {
        this._optimisticClear = false;
      }
    }
    const effective = this.getEffectiveOverride();
    const key = JSON.stringify(effective);
    if (key !== this._lastFired) {
      this._lastFired = key;
      this.dispatchEvent(
        new CustomEvent<EffectiveOverride>("override-state", {
          detail: effective,
          bubbles: true,
          composed: true,
        }),
      );
    }
  }

  /** Effective override state: optimistic clear > optimistic set > server data. */
  getEffectiveOverride(): EffectiveOverride {
    if (this._optimisticClear) return NO_OVERRIDE;
    if (this._optimisticOverride) return { active: true, ...this._optimisticOverride };
    return liveOverride(this.config?.live);
  }

  render() {
    const l = this.language;
    const ov = this.getEffectiveOverride();
    const value: Choice = this._overridePending ?? (ov.active && ov.type ? ov.type : "schedule");
    const hasSchedule = (this.config?.schedules ?? []).some((s) => !!s.entity_id);
    const disabled = this.disabled && !this._overridePending;
    // With control off a running override must still be endable: "schedule" stays usable
    const locked = (v: string) => disabled && (v !== "schedule" || !ov.active);
    const options: RsSegmentOption[] = [
      {
        value: "schedule",
        label: localize(hasSchedule ? "card.quick.schedule" : "card.quick.normal", l),
        icon: hasSchedule ? "mdi:calendar-clock" : "mdi:home-thermometer-outline",
      },
      { value: "boost", label: localize("override.comfort", l), icon: "mdi:sofa" },
      { value: "eco", label: localize("override.eco", l), icon: "mdi:leaf" },
      { value: "custom", label: localize("override.custom", l), icon: "mdi:thermometer" },
    ].map((o) => ({ ...o, disabled: locked(o.value) }));

    return html`
      <div class="qlabel">${localize("detail.override.label", l)}</div>
      <rs-segmented
        class="pairs"
        reselect
        .label=${localize("detail.override.label", l)}
        .options=${options}
        .value=${value}
        @value-changed=${this._onChoice}
      ></rs-segmented>
      ${disabled
        ? html`<div class="note">${localize("detail.override.control_off", l)}</div>`
        : nothing}
      ${this._overridePending ? this._renderPending(this._overridePending) : nothing}
      ${ov.active ? this._renderRunning(ov) : nothing}
      <div class="error" role="alert">${this._overrideError}</div>
    `;
  }

  /** A running override: when it ends, and the way out. */
  private _renderRunning(ov: EffectiveOverride) {
    const l = this.language;
    const time = ov.until
      ? new Intl.DateTimeFormat(l, {
          hour: "2-digit",
          minute: "2-digit",
          timeZone: this.hass.config?.time_zone,
        }).format(new Date(ov.until * 1000))
      : "";
    return html`<div class="running">
      <span
        >${time
          ? localize("override.until", l, { time })
          : localize("override.until_changed", l)}</span
      >
      <button type="button" class="cancel" @click=${this._onClearOverride}>
        ${localize("override.cancel", l)}
      </button>
    </div>`;
  }

  private _renderPending(type: OverrideType) {
    const l = this.language;
    const options: RsSegmentOption[] = OVERRIDE_DURATIONS_H.map((h) => ({
      value: String(h),
      label: formatHours(h, l),
    }));
    // No "until the next schedule change": the fork's override/set has no such field
    options.push({ value: PERMANENT, label: localize("hero.permanent", l) });
    return html`
      ${type === "custom" ? this._renderCustomInputs() : nothing}
      <div class="qlabel">${localize("detail.override.duration", l)}</div>
      <rs-segmented
        size="sm"
        wrap
        .label=${localize("detail.override.duration", l)}
        .options=${options}
        .value=${null}
        @value-changed=${this._onDuration}
      ></rs-segmented>
    `;
  }

  private _renderCustomInputs() {
    const row = (
      labelKey: "override.heat_to" | "override.cool_above" | "override.target",
      heat: boolean,
    ) =>
      tempRow({
        hass: this.hass,
        side: heat ? "heat" : "cool",
        label: localize(labelKey, this.language),
        celsius: heat ? this._overrideCustomHeat : this._overrideCustomCool,
        onChange: (c) => {
          if (heat) this._overrideCustomHeat = c;
          else this._overrideCustomCool = c;
        },
      });
    if (this.climateMode === "heat_only")
      return html`<div class="custom">${row("override.target", true)}</div>`;
    if (this.climateMode === "cool_only")
      return html`<div class="custom">${row("override.target", false)}</div>`;
    return html`<div class="custom">
      ${row("override.heat_to", true)} ${row("override.cool_above", false)}
    </div>`;
  }

  private _onChoice(e: CustomEvent<{ value: Choice }>): void {
    e.stopPropagation();
    const choice = e.detail.value;
    this._overrideError = "";
    // A second tap on the armed type puts it away again
    if (choice !== "schedule" && choice === this._overridePending) {
      this._overridePending = null;
      return;
    }
    if (choice === "schedule") {
      this._overridePending = null;
      if (this.getEffectiveOverride().active) this._onClearOverride();
      return;
    }
    this._overridePending = choice;
    if (choice === "custom") {
      const ov = this.getEffectiveOverride();
      this._overrideCustomHeat =
        ov.type === "custom" && ov.heat != null ? ov.heat : this.comfortHeat;
      this._overrideCustomCool =
        ov.type === "custom" && ov.cool != null ? ov.cool : this.comfortCool;
    }
  }

  private _onDuration(e: CustomEvent<{ value: string }>): void {
    e.stopPropagation();
    const v = e.detail.value;
    if (v === PERMANENT) this._onOverrideActivate(OVERRIDE_PERMANENT_H);
    else this._onOverrideActivate(Number(v));
  }

  private async _onOverrideActivate(hours: number): Promise<void> {
    if (!this._overridePending || !this.config || this.disabled) return;

    const pendingType = this._overridePending;
    const custom = { heat: this._overrideCustomHeat, cool: this._overrideCustomCool };
    const { heat, cool } = overrideBand(
      pendingType,
      this.climateMode,
      {
        comfortHeat: this.comfortHeat,
        comfortCool: this.comfortCool,
        ecoHeat: this.ecoHeat,
        ecoCool: this.ecoCool,
      },
      custom,
    );
    if (isInvalidBand(heat, cool)) {
      this._overrideError = localize("override.invalid_band", this.language);
      return;
    }
    const nowS = serverNow() / 1000;
    const until = hours > 0 ? nowS + hours * 3600 : null;
    const previous = this._optimisticOverride;
    const revision = ++this._opRevision;
    this._optimisticOverride = { type: pendingType, heat, cool, until };
    this._optimisticSince = Date.now();
    this._optimisticClear = false;
    this._overridePending = null;
    this._overrideError = "";
    const msg = overrideSetMessage(
      this.config.area_id,
      pendingType,
      hours,
      this.climateMode,
      custom,
    );
    try {
      await this.hass.callWS(msg);
      this._fireRoomUpdated();
    } catch (err) {
      if (revision !== this._opRevision) return;
      this._optimisticOverride = previous;
      this._overrideError = errorText(
        err,
        localize("override.error_set", this.language),
        this.language,
      );
      // eslint-disable-next-line no-console
      console.error("Override set failed:", err);
    }
  }

  private async _onClearOverride(): Promise<void> {
    if (!this.config) return;

    const revision = ++this._opRevision;
    this._optimisticClear = true;
    this._optimisticSince = Date.now();
    this._optimisticOverride = null;
    this._overrideError = "";

    try {
      await this.hass.callWS({
        type: "roommind/override/clear",
        area_id: this.config.area_id,
      });
      this._fireRoomUpdated();
    } catch (err) {
      if (revision !== this._opRevision) return;
      this._optimisticClear = false;
      this._overrideError = errorText(
        err,
        localize("override.error_clear", this.language),
        this.language,
      );
      // eslint-disable-next-line no-console
      console.error("Override clear failed:", err);
    }
  }

  private _fireRoomUpdated(): void {
    this.dispatchEvent(new CustomEvent("room-updated", { bubbles: true, composed: true }));
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-override-section": RsOverrideSection;
  }
}
