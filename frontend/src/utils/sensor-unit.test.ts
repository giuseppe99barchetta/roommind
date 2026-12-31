// A sensor reports in its own unit, which may differ from Home Assistant's (upstream #726).
import { describe, expect, it } from "vitest";
import { sensorToCelsius } from "./temperature";
import type { HomeAssistant } from "../types";

const hass = (system: string, unit?: string) =>
  ({
    config: { unit_system: { temperature: system } },
    states: { "sensor.t": { state: "68", attributes: { unit_of_measurement: unit } } },
  }) as unknown as HomeAssistant;

describe("sensorToCelsius", () => {
  it("converts a °F sensor on a °C install", () => {
    expect(sensorToCelsius(68, "sensor.t", hass("°C", "°F"))).toBe(20);
  });
  it("keeps a °C sensor on a °F install", () => {
    expect(sensorToCelsius(20, "sensor.t", hass("°F", "°C"))).toBe(20);
  });
  it("falls back to Home Assistant's unit", () => {
    expect(sensorToCelsius(68, "sensor.t", hass("°F"))).toBe(20);
    expect(sensorToCelsius(20, "sensor.missing", hass("°C"))).toBe(20);
  });
});
