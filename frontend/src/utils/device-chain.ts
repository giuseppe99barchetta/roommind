/** One readable line per climate device: asked, waiting, last sent, reported, delivering. */
import type { DeviceChainEntry, HassEntity, HomeAssistant } from "../types";
import { formatMinutes } from "./format";
import { localize, type TranslationKey } from "./localize";

export interface DeviceChainLine {
  name: string;
  secondary: string;
  value: string;
  /** Held back while RoomMind asks it to run. */
  waiting: boolean;
}

function sentValue(
  hass: HomeAssistant,
  sent: NonNullable<DeviceChainEntry["sent"]>,
  st: HassEntity,
): string {
  const value = sent.value;
  if (value === null) return sent.service;
  if (sent.service === "set_temperature") return `${value}°`;
  if (sent.service === "set_hvac_mode")
    return hass.formatEntityState?.({ ...st, state: String(value) }) ?? String(value);
  const attribute = sent.service.replace(/^set_/, "");
  return hass.formatEntityAttributeValue?.(st, attribute, value) || String(value);
}

export function deviceChainLine(
  entry: DeviceChainEntry,
  hass: HomeAssistant,
  language: string,
  nowSeconds: number,
): DeviceChainLine {
  const st: HassEntity = hass.states[entry.entity_id] ?? {
    entity_id: entry.entity_id,
    state: entry.reported?.state ?? "unavailable",
    attributes: {},
  };
  const name = String(st.attributes?.friendly_name ?? entry.entity_id);
  const parts = [
    localize(`insights.device.requested_${entry.requested}` as TranslationKey, language),
  ];
  if (entry.wait === "boiler_waiting" && entry.wait_detail)
    parts.push(
      localize("insights.device.wait_boiler_detail", language, {
        reason: localize(`insights.boiler.reason_${entry.wait_detail}` as TranslationKey, language),
      }),
    );
  else if (entry.wait)
    parts.push(localize(`insights.device.wait_${entry.wait}` as TranslationKey, language));
  if (entry.retry_in_seconds != null)
    parts.push(
      localize("insights.device.retry_in", language, {
        time: formatMinutes(entry.retry_in_seconds / 60, language),
      }),
    );
  if (entry.opening != null)
    parts.push(localize("insights.device.opening", language, { pct: entry.opening }));
  if (entry.boiler_support) parts.push(localize("insights.device.boiler_support", language));
  if (entry.boiler_valve)
    parts.push(localize(`insights.boiler.valve_${entry.boiler_valve}` as TranslationKey, language));
  parts.push(
    entry.sent
      ? localize("insights.device.sent", language, {
          value: sentValue(hass, entry.sent, st),
          ago: formatMinutes((nowSeconds - entry.sent.changed_at) / 60, language),
        })
      : localize("insights.device.sent_none", language),
  );
  if (entry.reported) {
    const state = hass.formatEntityState?.(st) ?? entry.reported.state;
    const action = entry.reported.hvac_action
      ? hass.formatEntityAttributeValue?.(st, "hvac_action", entry.reported.hvac_action) ||
        entry.reported.hvac_action
      : null;
    parts.push(
      localize("insights.device.reported", language, {
        state: action ? `${state}, ${action}` : state,
      }),
    );
  } else {
    parts.push(localize("insights.device.unavailable", language));
  }
  const kind = entry.type === "thermostat" ? "valve" : "output";
  const status = entry.delivering === null ? "unknown" : entry.delivering ? "yes" : "no";
  return {
    name,
    secondary: parts.join(" · "),
    value: localize(`insights.device.${kind}_${status}` as TranslationKey, language),
    waiting: entry.wait !== null && entry.requested !== "idle",
  };
}
