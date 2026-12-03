/** Pure helpers of the statistics page. */
import type { HeatingStatistics, HomeAssistant, WaitHours } from "../types";
import { formatNumber } from "./format";
import { localize, type TranslationKey } from "./localize";

/** Figures of a compressor group, and of the whole home. */
const GROUP_METRICS = ["blocks", "median_minutes", "overlap_share", "kwh_per_degree_day"] as const;
const HOME_METRICS = ["shortfall", "power_wait", "boiler_hours"] as const;
export type StatMetric = (typeof GROUP_METRICS)[number] | (typeof HOME_METRICS)[number];

export function metricsFor(hasGroup: boolean, hasBoiler: boolean): StatMetric[] {
  return [
    ...(hasGroup ? GROUP_METRICS : []),
    ...HOME_METRICS.filter((metric) => hasBoiler || metric !== "boiler_hours"),
  ];
}

/** A day's value, null when it is not known (never 0 instead). */
export function metricValue(
  data: HeatingStatistics,
  groupId: string,
  metric: StatMetric,
  index: number,
): number | null {
  const home = data.system.days[index];
  if (metric === "shortfall" || metric === "boiler_hours") {
    return home?.observed_hours ? (home[metric] ?? null) : null;
  }
  if (metric === "power_wait") return home?.observed_hours ? home.wait_hours.power : null;
  return data.groups.find((group) => group.id === groupId)?.days[index]?.[metric] ?? null;
}

export function waitTotal(waits: WaitHours): number {
  return waits.power + waits.min_off + waits.start_margin + (waits.max_active ?? 0);
}

/** The next clean number (1, 2 or 5 times a power of ten). */
export function axisMax(value: number): number {
  if (!(value > 0)) return 1;
  const power = 10 ** Math.floor(Math.log10(value));
  const step = [1, 2, 5, 10].find((s) => value <= s * power * (1 + 1e-9)) ?? 10;
  return Number((step * power).toPrecision(3));
}

/** The date *by* days later, independent of any time zone. */
export function shiftDay(isoDate: string, by: number): string {
  const [y, m, d] = isoDate.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d + by)).toISOString().slice(0, 10);
}

export function entityName(entityId: string, hass: HomeAssistant): string {
  return (hass.states[entityId]?.attributes?.friendly_name as string) || entityId;
}

export function areaName(areaId: string, hass: HomeAssistant): string {
  return hass.areas?.[areaId]?.name || areaId;
}

/** "Outdoor unit: Minimum off time" for "group:<id>|min_off_minutes". */
export function settingLabel(key: string, data: HeatingStatistics, hass: HomeAssistant): string {
  const [scope, name] = key.includes("|") ? key.split("|") : ["", key];
  const translationKey = `statistics.setting.${name}`;
  const translated = localize(translationKey as TranslationKey, hass.language);
  const label = translated === translationKey ? name : translated;
  const id = scope.slice(scope.indexOf(":") + 1);
  if (scope.startsWith("group:")) {
    return `${data.groups.find((group) => group.id === id)?.name || id}: ${label}`;
  }
  return scope.startsWith("room:") ? `${areaName(id, hass)}: ${label}` : label;
}

export function settingValue(value: unknown, hass: HomeAssistant): string {
  if (value == null || value === "") return "—";
  if (typeof value === "boolean") {
    return localize(value ? "statistics.on" : "statistics.off", hass.language);
  }
  if (typeof value === "number") return formatNumber(value, hass, 0, 2);
  return hass.states[String(value)] ? entityName(String(value), hass) : String(value);
}
