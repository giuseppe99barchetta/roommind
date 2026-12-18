import { describe, expect, test } from "vitest";
import type { GlobalSettings, HomeAssistant, RoomConfig, RoomLiveData } from "../types";
import {
  adaptiveSettings,
  adaptiveStatus,
  roomAdaptiveSettings,
  signedDelta,
  toggleExposure,
  type AdaptiveEstimate,
} from "./adaptive-comfort";
import { buildCsvString } from "./analytics-export";
import { buildChartSeries } from "./chart-builder";
import { roomHints, hintText } from "./room-state";

const hass = (unit = "°C", language = "en") =>
  ({ language, config: { unit_system: { temperature: unit } } }) as unknown as HomeAssistant;

const estimate = (e: Partial<AdaptiveEstimate> = {}): AdaptiveEstimate => ({
  active: true,
  offset: 0.4,
  available_offset: 0.4,
  base_heat_target: 20,
  effective_heat_target: 20.4,
  max_offset: 1,
  solar_offset: 0.45,
  radiant_offset: 0,
  cause: "solar",
  suppressed_by: null,
  confidence: "medium",
  sky_source: "weather",
  sky_stale: false,
  cloud_coverage: 100,
  clear_sky_irradiance: 265,
  actual_irradiance: 66,
  solar_deficit: 199,
  exposure_known: false,
  outdoor_smoothed: 9.5,
  surface_measured: false,
  operative_estimate: 20.6,
  ...e,
});

describe("adaptive comfort settings", () => {
  test("old installs get the backend defaults, off", () => {
    const s = adaptiveSettings({} as GlobalSettings);
    expect(s.adaptive_comfort_enabled).toBe(false);
    expect(s.adaptive_comfort_max_offset).toBe(1);
    expect(roomAdaptiveSettings({} as RoomConfig).adaptive_comfort_mode).toBe("global");
  });

  test("a room's empty maximum stays empty (the house's value)", () => {
    const room = { adaptive_comfort_max_offset: null, adaptive_comfort_mode: "on" } as RoomConfig;
    expect(roomAdaptiveSettings(room)).toMatchObject({
      adaptive_comfort_mode: "on",
      adaptive_comfort_max_offset: null,
    });
  });

  test("window sides: a list, also from the single value saved before", () => {
    const sides = (value: unknown) =>
      roomAdaptiveSettings({ adaptive_comfort_exposure: value } as unknown as RoomConfig)
        .adaptive_comfort_exposure;
    expect(sides(undefined)).toEqual([]);
    expect(sides("auto")).toEqual([]);
    expect(sides("south")).toEqual(["south"]);
    expect(sides(["west", "up", "east"])).toEqual(["east", "west"]);
  });

  test("picking sides: on and off, auto clears them, none left is auto", () => {
    expect(toggleExposure([], "west")).toEqual(["west"]);
    expect(toggleExposure(["west"], "east")).toEqual(["east", "west"]);
    expect(toggleExposure(["east", "west"], "west")).toEqual(["east"]);
    expect(toggleExposure(["east"], "east")).toEqual([]);
    expect(toggleExposure(["east", "west"], "auto")).toEqual([]);
  });
});

describe("adaptive comfort texts", () => {
  test("the offset in the user's unit", () => {
    expect(signedDelta(0.4, hass())).toBe("+0.4\u00a0°C");
    expect(signedDelta(0.5, hass("°F"))).toBe("+0.9\u00a0°F");
  });

  test("says what was added and why, or why it waits", () => {
    expect(adaptiveStatus(estimate(), hass())).toBe("+0.4\u00a0°C for the missing sun");
    const held = estimate({ active: false, offset: 0, suppressed_by: "pets_only" });
    expect(adaptiveStatus(held, hass())).toContain("only the pets are home");
    const unknown = estimate({ active: false, offset: 0, suppressed_by: "new_reason" });
    expect(adaptiveStatus(unknown, hass())).toContain("another rule");
    const none = estimate({ active: false, offset: 0, available_offset: 0, cause: null });
    expect(adaptiveStatus(none, hass())).toBe("No increase needed now");
  });
});

describe("room card hint", () => {
  const ctx = {
    climateControlActive: true,
    controlMode: "mpc" as const,
    language: "en",
    displayDelta: (d: number) => d,
    formatTemp: (c: number) => c.toFixed(1),
    unit: "°C",
  };
  const room = (live: Partial<RoomLiveData>) =>
    ({
      temperature_sensor: "sensor.t",
      live: { mode: "idle", mpc_active: true, mold_risk_level: "ok", ...live },
    }) as RoomConfig;

  test("only while the target is raised", () => {
    const hint = roomHints(room({ adaptive_comfort: estimate() }), "controlled", ctx).find(
      (h) => h.id === "adaptive_comfort",
    );
    expect(hint && hintText(hint, "en")).toBe("+0.4\u00a0°C little sun");
    for (const live of [
      { adaptive_comfort: null },
      { adaptive_comfort: estimate({ active: false }) },
    ]) {
      const ids = roomHints(room(live), "controlled", ctx).map((h) => h.id);
      expect(ids).not.toContain("adaptive_comfort");
    }
  });
});

describe("analytics", () => {
  const point = (ts: number, extra: object = {}) => ({
    ts,
    room_temp: 20,
    outdoor_temp: 9,
    target_temp: 20.4,
    heat_target: 20.4,
    mode: "idle",
    predicted_temp: null,
    window_open: false,
    heating_power: null,
    solar_irradiance: null,
    ...extra,
  });

  test("the user's own target and the clouds are drawn where the offset applied", () => {
    const points = [
      point(1000, { comfort_offset: 0.4, cloud_coverage: 100 }),
      point(1180, { comfort_offset: 0, cloud_coverage: 20, target_temp: 20, heat_target: 20 }),
    ];
    const series = buildChartSeries(points, {
      hass: hass(),
      language: "en",
      chartAnchor: 1180_000,
      rangeStart: 1000_000,
      rangeEnd: 1180_000,
    });
    const own = series.find((s) => s.id === "base_target");
    expect((own?.data as Array<[number, number | null]>)[0]).toEqual([1000_000, 20]);
    expect(series.find((s) => s.id === "cloud_coverage")?.panel).toBe("clouds");
  });

  test("no extra series for rooms without the feature", () => {
    const series = buildChartSeries([point(1000)], {
      hass: hass(),
      language: "en",
      chartAnchor: 1000_000,
      rangeStart: 1000_000,
      rangeEnd: 1000_000,
    });
    expect(series.map((s) => s.id)).not.toContain("base_target");
    expect(series.map((s) => s.id)).not.toContain("cloud_coverage");
  });

  test("the export keeps the offset and the clouds", () => {
    const csv = buildCsvString({
      detail: [point(1000, { comfort_offset: 0.4, cloud_coverage: 100 })],
      history: [],
    } as never)!;
    expect(csv.split("\n")[0].endsWith("comfort_offset,cloud_coverage")).toBe(true);
    expect(csv.split("\n")[1].endsWith(",0.4,100")).toBe(true);
  });
});
