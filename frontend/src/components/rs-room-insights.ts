/** Room readiness checklist and plain-language explanation of current control. */
import { LitElement, html, css, nothing } from "lit";
import { customElement, property } from "lit/decorators.js";
import type { DeviceChainEntry, HomeAssistant, RoomLiveData, RoomReadiness } from "../types";
import { localize, type TranslationKey } from "../utils/localize";
import { deviceChainLine } from "../utils/device-chain";
import { formatNumber } from "../utils/format";
import { tempUnit, toDisplay, toDisplayDelta } from "../utils/temperature";
import "./shared/rs-list-card";
import "./shared/rs-list-row";

export const DECISION_KEYS: Record<string, TranslationKey> = {
  window_open: "insights.decision.window_open",
  window_pending: "insights.decision.window_pending",
  power_budget: "insights.decision.power_budget",
  compressor_min_off: "insights.decision.compressor_min_off",
  compressor_max_active: "insights.decision.compressor_max_active",
  compressor_min_run: "insights.decision.compressor_min_run",
  compressor_start_margin: "insights.decision.compressor_start_margin",
  compressor_modulating: "insights.decision.compressor_modulating",
  override_boost: "insights.decision.override_boost",
  override_eco: "insights.decision.override_eco",
  override_custom: "insights.decision.override_custom",
  override_active: "insights.decision.override_active",
  presence_away: "insights.decision.presence_away",
  pets_only: "insights.decision.pets_only",
  mold_prevention: "insights.decision.mold_prevention",
  humidity_comfort: "insights.decision.humidity_comfort",
  smart_ventilation: "insights.decision.smart_ventilation",
  preconditioning: "insights.decision.preconditioning",
  heat_source: "insights.decision.heat_source",
  mode_heating: "insights.decision.mode_heating",
  mode_cooling: "insights.decision.mode_cooling",
  mode_idle: "insights.decision.mode_idle",
};

/** Icon of each comfort factor the backend scores. */
const FACTOR_ICONS: Record<string, string> = {
  temperature: "mdi:thermometer",
  humidity: "mdi:water-percent",
  window: "mdi:window-closed-variant",
  air_quality: "mdi:air-filter",
  anomalies: "mdi:alert-circle-outline",
  below_target: "mdi:history",
  stability: "mdi:chart-bell-curve",
};

@customElement("rs-room-insights")
export class RsRoomInsights extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public readiness?: RoomReadiness;
  @property({ type: Array }) public decisionReasons: string[] = [];
  @property({ attribute: false }) public comfortScore?: RoomLiveData["comfort_score"];
  @property({ attribute: false }) public deviceChain: DeviceChainEntry[] = [];

  static styles = css`
    :host {
      display: flex;
      flex-direction: column;
      gap: 16px;
    }
    details summary {
      cursor: pointer;
      padding: 8px 16px;
      color: var(--secondary-text-color);
    }
  `;

  private _renderDevices(language: string) {
    if (!this.deviceChain.length) return nothing;
    const now = Date.now() / 1000;
    const lines = this.deviceChain.map((entry) => deviceChainLine(entry, this.hass, language, now));
    return html`<rs-list-card .heading=${localize("insights.device.title", language)}>
      <details>
        <summary>${localize("insights.device.summary", language, { n: lines.length })}</summary>
        ${lines.map(
          (line) =>
            html`<rs-list-row
              wrap
              icon=${line.waiting ? "mdi:timer-sand" : "mdi:thermostat"}
              .iconColor=${line.waiting ? "var(--warning-color, #ff9800)" : ""}
              .heading=${line.name}
              .secondary=${line.secondary}
              .value=${line.value}
            ></rs-list-row>`,
        )}
      </details>
    </rs-list-card>`;
  }

  private _scoreColor(label: string): string {
    if (label === "fair") return "var(--warning-color, #ff9800)";
    if (label === "poor") return "var(--error-color, #db4437)";
    return "var(--success-color, #4caf50)";
  }

  private _renderTarget(target: NonNullable<RoomLiveData["comfort_score"]>["target"]) {
    if (!target) return nothing;
    const distance =
      target.distance === null
        ? ""
        : `${formatNumber(toDisplayDelta(target.distance, this.hass), { language: this.hass.language })} ${tempUnit(this.hass)}`;
    return html`<rs-list-row
      icon="mdi:target"
      .iconColor=${target.status === "reached" ? "var(--success-color, #4caf50)" : ""}
      .heading=${localize(
        `insights.comfort.target.${target.status}` as TranslationKey,
        this.hass.language,
        {
          distance,
        },
      )}
    ></rs-list-row>`;
  }

  /** The user's own target beside the raised one; the felt temperature only as an estimate. */
  private _renderAdaptive(adaptive: NonNullable<RoomLiveData["comfort_score"]>["adaptive"]) {
    if (!adaptive) return nothing;
    const l = this.hass.language;
    const delta = (k: number) =>
      `+${formatNumber(toDisplayDelta(k, this.hass), { language: l }, 1, 1)} ${tempUnit(this.hass)}`;
    const operative =
      adaptive.operative_estimate == null
        ? ""
        : localize("insights.comfort.adaptive_operative", l, {
            value: `${formatNumber(toDisplay(adaptive.operative_estimate, this.hass), { language: l }, 1, 1)} ${tempUnit(this.hass)}`,
          });
    return html`<rs-list-row
      wrap
      icon="mdi:weather-cloudy-arrow-right"
      .iconColor=${adaptive.base_target_reached ? "var(--success-color, #4caf50)" : ""}
      .heading=${localize(
        adaptive.base_target_reached
          ? "insights.comfort.adaptive_base_reached"
          : "insights.comfort.adaptive_base_below",
        l,
      )}
      .secondary=${[
        localize("insights.comfort.adaptive_offset", l, { offset: delta(adaptive.offset) }),
        operative,
      ]
        .filter(Boolean)
        .join(" · ")}
    ></rs-list-row>`;
  }

  /** A high score on thin data must not read as certainty. */
  private _renderQuality(quality: NonNullable<RoomLiveData["comfort_score"]>["data_quality"]) {
    if (!quality) return nothing;
    const language = this.hass.language;
    return html`<rs-list-row
      wrap
      icon=${quality.level === "good" ? "mdi:database-check" : "mdi:database-alert"}
      .iconColor=${quality.level === "poor"
        ? "var(--error-color, #db4437)"
        : quality.level === "limited"
          ? "var(--warning-color, #ff9800)"
          : ""}
      .heading=${localize(`insights.comfort.quality.${quality.level}` as TranslationKey, language)}
      .secondary=${quality.reasons
        .map((reason) =>
          localize(`insights.comfort.quality.reason.${reason}` as TranslationKey, language),
        )
        .join(" · ")}
    ></rs-list-row>`;
  }

  render() {
    const language = this.hass.language;
    const reasons = this.decisionReasons.length ? this.decisionReasons : ["mode_idle"];
    const score = this.comfortScore;
    const readiness = this.readiness;
    return html`
      <rs-list-card .heading=${localize("insights.decision.title", language)}>
        ${score
          ? html`<rs-list-row
              icon="mdi:heart"
              .iconColor=${this._scoreColor(score.label)}
              .heading=${localize("card.comfort_score", language, { score: score.score })}
            ></rs-list-row>`
          : nothing}
        ${reasons
          .slice(0, 3)
          .map(
            (reason) =>
              html`<rs-list-row
                wrap
                icon="mdi:information-outline"
                icon-color="var(--primary-color)"
                .heading=${localize(
                  DECISION_KEYS[reason] ?? "insights.decision.mode_idle",
                  language,
                )}
              ></rs-list-row>`,
          )}
      </rs-list-card>
      ${this._renderDevices(language)}
      ${readiness
        ? html`<rs-list-card .heading=${localize("insights.readiness.title", language)}>
            <rs-list-row
              wrap
              icon="mdi:clipboard-check-outline"
              .heading=${localize(
                `insights.readiness.${readiness.level}` as TranslationKey,
                language,
                { ready: readiness.ready_count, total: readiness.total_count },
              )}
            ></rs-list-row>
            ${readiness.items.map(
              (item) =>
                html`<rs-list-row
                  wrap
                  .icon=${item.status === "ready"
                    ? "mdi:check-circle"
                    : item.status === "missing"
                      ? "mdi:alert-circle"
                      : "mdi:information-outline"}
                  .iconColor=${item.status === "ready"
                    ? "var(--success-color, #4caf50)"
                    : item.status === "missing"
                      ? "var(--error-color, #db4437)"
                      : "var(--warning-color, #ff9800)"}
                  .heading=${localize(
                    `insights.readiness.item.${item.key}.${item.status}` as TranslationKey,
                    language,
                  )}
                ></rs-list-row>`,
            )}
          </rs-list-card>`
        : nothing}
      ${score?.breakdown
        ? html`<rs-list-card .heading=${localize("insights.comfort.title", language)}>
            <rs-list-row
              wrap
              icon="mdi:numeric"
              .heading=${localize("insights.comfort.base", language)}
              .secondary=${localize("insights.comfort.summary", language)}
              value="100"
            ></rs-list-row>
            ${Object.entries(score.breakdown).map(
              ([factor, detail]) =>
                html`<rs-list-row
                  wrap
                  .icon=${factor === "window" && detail.status === "open"
                    ? "mdi:window-open-variant"
                    : (FACTOR_ICONS[factor] ?? "mdi:information-outline")}
                  .iconColor=${detail.penalty ? "var(--warning-color, #ff9800)" : ""}
                  .heading=${localize(
                    `insights.comfort.factor.${factor}.${detail.status}` as TranslationKey,
                    language,
                  )}
                  .value=${detail.penalty
                    ? `−${detail.penalty}`
                    : localize("insights.comfort.no_penalty", language)}
                ></rs-list-row>`,
            )}
            <rs-list-row
              icon="mdi:heart"
              .iconColor=${this._scoreColor(score.label)}
              .heading=${localize("insights.comfort.total", language)}
              .value=${`${score.score}/100`}
            ></rs-list-row>
            ${this._renderTarget(score.target)} ${this._renderAdaptive(score.adaptive)}
            ${this._renderQuality(score.data_quality)}
          </rs-list-card>`
        : nothing}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-room-insights": RsRoomInsights;
  }
}
