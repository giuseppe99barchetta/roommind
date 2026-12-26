import { describe, expect, test } from "vitest";
import type { DeviceChainEntry, HomeAssistant } from "../types";
import { deviceChainLine } from "./device-chain";
import { heatSourceStatus } from "./heat-source-status";

const hass = {
  states: {
    "climate.ac": {
      entity_id: "climate.ac",
      state: "heat",
      attributes: { friendly_name: "Bedroom AC" },
    },
  },
} as unknown as HomeAssistant;

const entry = (over: Partial<DeviceChainEntry>): DeviceChainEntry => ({
  entity_id: "climate.ac",
  type: "ac",
  requested: "heat",
  wait: null,
  sent: null,
  reported: { state: "heat", hvac_action: null, setpoint: 24 },
  delivering: null,
  ...over,
});

describe("deviceChainLine", () => {
  test("says what is asked, why it waits, what was set and how long ago", () => {
    const line = deviceChainLine(
      entry({
        wait: "power_budget",
        sent: { service: "set_temperature", value: 24, sent_at: 1000, changed_at: 400 },
        delivering: false,
      }),
      hass,
      "en",
      1000,
    );
    expect(line.name).toBe("Bedroom AC");
    expect(line.secondary).toBe(
      "Asked to heat · waits for power · set to 24° 10 min ago · device: heat",
    );
    expect(line.value).toBe("Not running");
    expect(line.waiting).toBe(true);
  });

  test("a thermostat shows its valve, an unknown output and a missing device say so", () => {
    const trv = deviceChainLine(
      entry({
        entity_id: "climate.trv",
        type: "thermostat",
        requested: "idle",
        reported: null,
        delivering: true,
      }),
      hass,
      "en",
      0,
    );
    expect(trv.value).toBe("Valve open");
    expect(trv.secondary).toBe("Not asked to run · nothing sent since start · device unavailable");
    expect(trv.waiting).toBe(false);
    expect(deviceChainLine(entry({}), hass, "en", 0).value).toBe("Unknown");
  });
});

describe("heatSourceStatus", () => {
  test("auto strategy shows the reason, and since when", () => {
    const at = new Date(2026, 11, 3, 18, 5).getTime() / 1000;
    expect(
      heatSourceStatus(
        { heat_source_reason: "outdoor_too_cold", heat_source_changed_at: at },
        "it",
        at * 1000,
      ),
    ).toBe("termosifoni: fuori fa troppo freddo per l'AC · dalle 18:05");
  });

  test("a window block names itself without the last source switch time", () => {
    const at = new Date(2026, 11, 3, 18, 5).getTime() / 1000;
    expect(
      heatSourceStatus(
        { heat_source_reason: "window_open", heat_source_changed_at: at },
        "it",
        at * 1000,
      ),
    ).toBe("bloccato da una finestra aperta");
    expect(heatSourceStatus({ heat_source_reason: "window_pending" }, "en")).toBe(
      "waiting for a window sensor",
    );
  });

  test("nothing for an idle room or a free-text legacy reason", () => {
    expect(heatSourceStatus({ heat_source_reason: "target_reached" }, "en")).toBeNull();
    expect(heatSourceStatus({ heat_source_reason: "delta_t <= 0" }, "en")).toBeNull();
    expect(
      heatSourceStatus({ heat_source_reason: "boiler preferred (3.0°C gap)" }, "en"),
    ).toBeNull();
    expect(heatSourceStatus({ heat_source_reason: "manual_choice" }, "en")).toBe(
      "manual source choice",
    );
  });

  test("a strategy keeps its label", () => {
    expect(
      heatSourceStatus({ heat_source_strategy: "prefer_ac", heat_source_reason: "inactive" }, "en"),
    ).toMatch(/^Source strategy: /);
  });
});

describe("deviceChainLine and the boiler", () => {
  test("a waiting radiator says why the boiler gives no water, the opening and the boiler's verdict", () => {
    const line = deviceChainLine(
      entry({
        entity_id: "climate.trv",
        type: "thermostat",
        wait: "boiler_waiting",
        wait_detail: "fault",
        retry_in_seconds: 240,
        opening: null,
        boiler_valve: "opening_limited",
        reported: { state: "off", hvac_action: "idle", setpoint: 7 },
        delivering: false,
      }),
      hass,
      "en",
      0,
    );
    expect(line.secondary).toContain("waits for the boiler: fault");
    expect(line.secondary).toMatch(/retry in 4\s?min/);
    expect(line.secondary).toContain("boiler: opening below 10%");
    expect(line.waiting).toBe(true);
  });

  test("a held valve shows its opening and the confirmation", () => {
    const line = deviceChainLine(
      entry({
        entity_id: "climate.trv",
        type: "thermostat",
        opening: 15,
        boiler_valve: "open",
        delivering: true,
      }),
      hass,
      "it",
      0,
    );
    expect(line.secondary).toContain("valvola tenuta al 15%");
    expect(line.secondary).toContain("caldaia: apertura confermata");
  });

  test("a valve opened for the boiler says so, only then", () => {
    const text = (over: Partial<DeviceChainEntry>) =>
      deviceChainLine(entry({ type: "thermostat", requested: "idle", ...over }), hass, "it", 0)
        .secondary;
    expect(text({ boiler_support: true })).toContain("aperta per la caldaia");
    expect(text({ boiler_support: false })).not.toContain("aperta per la caldaia");
    expect(text({})).not.toContain("aperta per la caldaia");
  });
});
