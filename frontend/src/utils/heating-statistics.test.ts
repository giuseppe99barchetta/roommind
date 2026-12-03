import { describe, expect, it } from "vitest";
import {
  axisMax,
  metricValue,
  settingLabel,
  settingValue,
  shiftDay,
  waitTotal,
} from "./heating-statistics";
import type { HeatingStatistics, HomeAssistant } from "../types";

const hass = {
  language: "en",
  states: { "sensor.a": { attributes: { friendly_name: "Terrace" } } },
  areas: { sala: { area_id: "sala", name: "Living room" } },
} as unknown as HomeAssistant;

const data = {
  groups: [
    {
      id: "g",
      name: "Outdoor unit",
      members: [],
      days: [{ date: "2026-12-01", blocks: 4, median_minutes: 21, kwh_per_degree_day: null }],
    },
  ],
  system: { days: [{ date: "2026-12-01", shortfall: 0.2, boiler_hours: 1.5, observed_hours: 24 }] },
} as unknown as HeatingStatistics;

describe("axisMax", () => {
  it.each([
    [0, 1],
    [0.13, 0.2],
    [0.9, 1],
    [7, 10],
    [21, 50],
    [100, 100],
  ])("rounds %d up to %d", (value, expected) => {
    expect(axisMax(value)).toBe(expected);
  });
});

describe("metricValue", () => {
  it("reads group and home figures of a day", () => {
    expect(metricValue(data, "g", "blocks", 0)).toBe(4);
    expect(metricValue(data, "g", "boiler_hours", 0)).toBe(1.5);
  });
  it("keeps missing values missing", () => {
    expect(metricValue(data, "g", "kwh_per_degree_day", 0)).toBeNull();
    expect(metricValue(data, "other", "blocks", 0)).toBeNull();
    expect(metricValue(data, "g", "blocks", 5)).toBeNull();
  });
});

it("adds up the waits", () => {
  expect(waitTotal({ power: 1, min_off: 0.5, start_margin: 0.25 })).toBe(1.75);
  expect(waitTotal({ power: 1, min_off: 0.5, start_margin: 0.25, max_active: 2 })).toBe(3.75);
});

describe("shiftDay", () => {
  it("moves over months and clock changes", () => {
    expect(shiftDay("2026-12-01", -1)).toBe("2026-11-30");
    expect(shiftDay("2026-10-24", 1)).toBe("2026-10-25");
    expect(shiftDay("2026-10-25", 1)).toBe("2026-10-26");
  });
});

describe("changed settings", () => {
  it("name their group or room", () => {
    expect(settingLabel("group:g|min_off_minutes", data, hass)).toBe(
      "Outdoor unit: Minimum off time (min)",
    );
    expect(settingLabel("room:sala|comfort_heat", data, hass)).toMatch(/^Living room: /);
    expect(settingLabel("group:gone|start_margin", data, hass)).toMatch(/^gone: /);
  });
  it("fall back to the raw name when it is unknown", () => {
    expect(settingLabel("something_new", data, hass)).toBe("something_new");
  });
  it("show values people can read", () => {
    expect(settingValue("sensor.a", hass)).toBe("Terrace");
    expect(settingValue(0.5, hass)).toBe("0.5");
    expect(settingValue(true, hass)).toBe("On");
    expect(settingValue(null, hass)).toBe("—");
    expect(settingValue("", hass)).toBe("—");
    expect(settingValue("1.21.0", hass)).toBe("1.21.0");
  });
});
