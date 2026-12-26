/** Read-only safety preview. Never sends commands to physical devices. */
import { html, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HomeAssistant } from "../../types";
import { formatMinutes } from "../../utils/format";
import { entityName } from "../../utils/heating-statistics";
import { localize, type TranslationKey } from "../../utils/localize";
import { DECISION_KEYS } from "../rs-room-insights";
import { RsSettingsBase } from "./rs-settings-base";
import "../shared/rs-field";
import "../shared/rs-list-row";
import "../shared/rs-segmented";

/** Boiler states the backend reports (BoilerState). */
const BOILER_STATES = ["off", "preopening", "on", "poststop", "fault"];

interface PreviewRoom {
  watts: number;
  source: "learned" | "fallback" | "unknown";
  samples: number;
  already_running: boolean;
  would_allow: boolean;
  reason:
    | "eligible"
    | "control_disabled"
    | "room_safety"
    | "compressor_protection"
    | "power_budget";
  current_decision_reasons: string[];
}
interface ControlPreview {
  read_only: true;
  mode: string;
  house_available_watts: number | null;
  power_sensor_healthy: boolean;
  power_sensor_age_seconds: number | null;
  boiler_state: string;
  boiler?: {
    wait_reason: string | null;
    fault_reason: string | null;
    start_in_seconds: number | null;
    retry_in_seconds: number | null;
    /** Support valves: open now, every candidate's state, seconds until one may open. */
    support_open?: string[];
    support_candidates?: Record<string, string>;
    support_in_seconds?: number | null;
  };
  bypass_acknowledged: boolean;
  boiler_demand_rooms: string[];
  rooms: Record<string, PreviewRoom>;
}

@customElement("rs-settings-preview")
export class RsSettingsPreview extends RsSettingsBase {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @state() private _mode: "heating" | "cooling" | "dry" = "cooling";
  @state() private _result?: ControlPreview;
  @state() private _loading = false;
  @state() private _error = false;

  static styles = [RsSettingsBase.settingsBaseStyles];

  /** The active fault, why radiators wait for hot water and the next countdown. */
  private _boilerDetail(r: ControlPreview, lang: string): string {
    const b = r.boiler;
    if (!b) return "";
    const parts: string[] = [];
    if (b.fault_reason) parts.push(b.fault_reason);
    else if (b.wait_reason)
      parts.push(localize(`insights.boiler.reason_${b.wait_reason}` as TranslationKey, lang));
    if (b.start_in_seconds != null)
      parts.push(localize("preview.boiler_start_in", lang, { s: b.start_in_seconds }));
    if (b.retry_in_seconds != null)
      parts.push(
        localize("insights.device.retry_in", lang, {
          time: formatMinutes(b.retry_in_seconds / 60, lang),
        }),
      );
    return parts.join(" · ");
  }

  /** The valves the boiler may open: when it would, and each one's state or reason. */
  private _renderSupport(r: ControlPreview, lang: string) {
    const b = r.boiler;
    // An open valve can have left the candidates (limit removed) until the boiler stops
    const states = {
      ...Object.fromEntries((b?.support_open ?? []).map((id) => [id, "open"])),
      ...b?.support_candidates,
    };
    const valves = Object.entries(states);
    if (!valves.length) return nothing;
    return html`<rs-list-row
        wrap
        icon="mdi:valve-open"
        .heading=${localize("settings.boiler.support_valves", lang)}
        .secondary=${b?.support_in_seconds != null
          ? localize("preview.support_in", lang, {
              time: formatMinutes(Math.ceil(b.support_in_seconds / 60), lang),
            })
          : ""}
      ></rs-list-row>
      ${valves.map(
        ([id, state]) =>
          html`<rs-list-row
            wrap
            icon="mdi:radiator"
            .heading=${entityName(id, this.hass)}
            .secondary=${localize(`insights.boiler.valve_${state}` as TranslationKey, lang)}
          ></rs-list-row>`,
      )}`;
  }

  private async _refresh() {
    this._loading = true;
    this._error = false;
    try {
      this._result = await this.hass.callWS<ControlPreview>({
        type: "roommind/control/preview",
        mode: this._mode,
      });
    } catch {
      this._error = true;
    } finally {
      this._loading = false;
    }
  }

  render() {
    const lang = this.hass.language;
    const r = this._result;
    const modes = ["heating", "cooling", "dry"] as const;
    return html`
      <div class="settings-section first stack">
        <rs-field .label=${localize("preview.mode", lang)} .hint=${localize("preview.scope", lang)}>
          <rs-segmented
            wrap
            .label=${localize("preview.mode", lang)}
            .options=${modes.map((mode) => ({
              value: mode,
              label: localize(`heat_source.budget_${mode}`, lang),
            }))}
            .value=${this._mode}
            @value-changed=${(e: CustomEvent<{ value: "heating" | "cooling" | "dry" }>) => {
              e.stopPropagation();
              this._mode = e.detail.value;
              this._result = undefined;
            }}
          ></rs-segmented>
        </rs-field>
        <div>
          <ha-button .disabled=${this._loading} @click=${() => this._refresh()}>
            <ha-icon icon="mdi:play-circle-outline" slot="icon"></ha-icon>
            ${localize("preview.run", lang)}
          </ha-button>
        </div>
        ${this._error
          ? html`<p class="note" role="alert">${localize("preview.error", lang)}</p>`
          : nothing}
      </div>
      ${r
        ? html`<div class="settings-section">
              <rs-list-row
                icon="mdi:flash"
                .heading=${localize("preview.headroom", lang)}
                .value=${r.house_available_watts === null
                  ? "—"
                  : `${Math.round(r.house_available_watts)} W`}
              ></rs-list-row>
              <rs-list-row
                icon="mdi:meter-electric-outline"
                .heading=${localize("preview.meter", lang)}
                .value=${`${
                  r.power_sensor_healthy
                    ? localize("preview.healthy", lang)
                    : localize("preview.unavailable", lang)
                }${r.power_sensor_age_seconds !== null ? ` (${Math.round(r.power_sensor_age_seconds)} s)` : ""}`}
              ></rs-list-row>
              <rs-list-row
                wrap
                icon="mdi:water-boiler"
                .heading=${localize("preview.boiler", lang)}
                .secondary=${this._boilerDetail(r, lang)}
                .value=${BOILER_STATES.includes(r.boiler_state)
                  ? localize(`preview.boiler_${r.boiler_state}` as TranslationKey, lang)
                  : r.boiler_state}
              ></rs-list-row>
              <rs-list-row
                wrap
                icon="mdi:valve"
                .heading=${localize("preview.bypass", lang)}
                .secondary=${r.bypass_acknowledged
                  ? localize("preview.acknowledged", lang)
                  : localize("preview.not_acknowledged", lang)}
              ></rs-list-row>
              ${this._renderSupport(r, lang)}
            </div>
            <div class="settings-section">
              ${Object.entries(r.rooms).map(
                ([areaId, room]) =>
                  html`<rs-list-row
                    wrap
                    icon="mdi:door"
                    .heading=${this.hass.areas?.[areaId]?.name ?? areaId.replaceAll("_", " ")}
                    .secondary=${[
                      // in the wrapping line, not the row's value: a narrow screen would cut it
                      `${room.watts} W · ${localize(`heat_source.budget_${room.source}`, lang)}`,
                      localize(`preview.reason_${room.reason}`, lang),
                      room.current_decision_reasons.length
                        ? `${localize("preview.current_reasons", lang)}: ${room.current_decision_reasons
                            .map((reason) =>
                              DECISION_KEYS[reason]
                                ? localize(DECISION_KEYS[reason], lang)
                                : reason,
                            )
                            .join(" ")}`
                        : "",
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  ></rs-list-row>`,
              )}
            </div>`
        : nothing}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-settings-preview": RsSettingsPreview;
  }
}
