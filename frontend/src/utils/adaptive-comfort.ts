/**
 * Adaptive Thermal Comfort: the house settings, a room's own values (°C, backend keys) and the
 * texts that explain the estimate the backend sends per room (rooms/list `adaptive_comfort`).
 */
import type { GlobalSettings, HomeAssistant, RoomConfig } from "../types";
import { formatNumber } from "./format";
import { localize, type TranslationKey } from "./localize";
import { tempUnit, toDisplayDelta } from "./temperature";

export interface AdaptiveSettings {
  adaptive_comfort_enabled: boolean;
  adaptive_comfort_max_offset: number;
  adaptive_comfort_solar_enabled: boolean;
  adaptive_comfort_radiant_enabled: boolean;
  adaptive_comfort_forecast_enabled: boolean;
  adaptive_comfort_cloud_sensor: string;
  adaptive_comfort_irradiance_sensor: string;
  adaptive_comfort_smoothing_minutes: number;
  adaptive_comfort_deadband: number;
  adaptive_comfort_rate: number;
}

/** Mirrors the backend defaults (const.py, adaptive_comfort_manager). */
export const ADAPTIVE_DEFAULTS: AdaptiveSettings = {
  adaptive_comfort_enabled: false,
  adaptive_comfort_max_offset: 1.0,
  adaptive_comfort_solar_enabled: true,
  adaptive_comfort_radiant_enabled: false,
  adaptive_comfort_forecast_enabled: true,
  adaptive_comfort_cloud_sensor: "",
  adaptive_comfort_irradiance_sensor: "",
  adaptive_comfort_smoothing_minutes: 45,
  adaptive_comfort_deadband: 0.1,
  adaptive_comfort_rate: 0.5,
};

export const EXPOSURES = [
  "north",
  "north_east",
  "east",
  "south_east",
  "south",
  "south_west",
  "west",
  "north_west",
] as const;
export type Exposure = (typeof EXPOSURES)[number];

/** The sides with windows in compass order; [] is auto. Also reads the single value saved before 1.37.2. */
export function exposureList(value: unknown): Exposure[] {
  const chosen = new Set(Array.isArray(value) ? value : [value]);
  return EXPOSURES.filter((exposure) => chosen.has(exposure));
}

/** Auto clears the sides; a side switches on or off, and none left is auto again. */
export const toggleExposure = (sides: Exposure[], picked: Exposure | "auto"): Exposure[] =>
  picked === "auto"
    ? []
    : exposureList(sides.includes(picked) ? sides.filter((s) => s !== picked) : [...sides, picked]);

/** A room's own values; null max: the house's. */
export interface RoomAdaptiveSettings {
  adaptive_comfort_mode: "global" | "on" | "off";
  adaptive_comfort_sensitivity: number;
  adaptive_comfort_max_offset: number | null;
  adaptive_comfort_exposure: Exposure[];
  adaptive_comfort_surface_sensor: string;
}

export const ROOM_ADAPTIVE_DEFAULTS: RoomAdaptiveSettings = {
  adaptive_comfort_mode: "global",
  adaptive_comfort_sensitivity: 1.0,
  adaptive_comfort_max_offset: null,
  adaptive_comfort_exposure: [],
  adaptive_comfort_surface_sensor: "",
};

function pick<T extends object>(defaults: T, source: Partial<T> | null | undefined): T {
  return Object.fromEntries(
    Object.entries(defaults).map(([key, value]) => [key, source?.[key as keyof T] ?? value]),
  ) as T;
}

export const adaptiveSettings = (s: GlobalSettings): AdaptiveSettings =>
  pick(ADAPTIVE_DEFAULTS, s as Partial<AdaptiveSettings>);

export const roomAdaptiveSettings = (r: RoomConfig | null | undefined): RoomAdaptiveSettings => ({
  ...pick(ROOM_ADAPTIVE_DEFAULTS, r as Partial<RoomAdaptiveSettings> | null),
  // null is a value here (the house's maximum), not a missing key
  adaptive_comfort_max_offset: r?.adaptive_comfort_max_offset ?? null,
  adaptive_comfort_exposure: exposureList(r?.adaptive_comfort_exposure),
});

/** The backend's estimate for a room (adaptive_comfort_manager.RoomComfort.describe). */
export interface AdaptiveEstimate {
  active: boolean;
  offset: number;
  available_offset: number;
  base_heat_target: number | null;
  effective_heat_target: number | null;
  max_offset: number;
  solar_offset: number;
  radiant_offset: number;
  cause: "solar" | "radiant" | null;
  suppressed_by: string | null;
  confidence: "high" | "medium" | "low" | "none";
  sky_source: "irradiance_sensor" | "cloud_sensor" | "weather" | "condition" | "none";
  sky_stale: boolean;
  cloud_coverage: number | null;
  clear_sky_irradiance: number | null;
  actual_irradiance: number | null;
  solar_deficit: number | null;
  exposure_known: boolean;
  outdoor_smoothed: number | null;
  surface_measured: boolean;
  operative_estimate: number | null;
}

const SUPPRESSIONS = new Set([
  "control_off",
  "cool_only",
  "mold_prevention",
  "manual_mode",
  "away",
  "window_open",
  "mild_weather",
  "off",
  "override",
  "vacation",
  "night",
  "not_comfort",
  "pets_only",
]);

/** "+0.4 °C" in the user's unit. */
export function signedDelta(kelvin: number, hass: HomeAssistant): string {
  const value = formatNumber(toDisplayDelta(kelvin, hass), hass, 1, 1);
  return `${kelvin > 0 ? "+" : ""}${value}\u00a0${tempUnit(hass)}`;
}

/** Why no offset applies now, as a sentence; "" while it applies or nothing is wanted. */
export function suppressionText(estimate: AdaptiveEstimate, language: string): string {
  const reason = estimate.suppressed_by;
  if (!reason) return "";
  const key = SUPPRESSIONS.has(reason) ? reason : "other";
  return localize(`adaptive.why.${key}` as TranslationKey, language);
}

/** One line for the room's state: what was added and why, what waits, or that nothing is needed. */
export function adaptiveStatus(estimate: AdaptiveEstimate, hass: HomeAssistant): string {
  const l = hass.language;
  if (estimate.active && estimate.cause) {
    return localize(`adaptive.raised.${estimate.cause}`, l, {
      offset: signedDelta(estimate.offset, hass),
    });
  }
  if (estimate.available_offset > 0 && estimate.suppressed_by) {
    return localize("adaptive.held", l, {
      offset: signedDelta(estimate.available_offset, hass),
      reason: suppressionText(estimate, l),
    });
  }
  if (estimate.confidence === "none") return localize("adaptive.no_data", l);
  return localize("adaptive.not_needed", l);
}
