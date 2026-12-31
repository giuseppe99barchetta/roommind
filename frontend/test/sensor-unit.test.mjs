// Every place that shows a raw sensor reading converts it to Home Assistant's unit (upstream #726).
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createServer } from "vite";

let server;
const load = async (path, name) => (await server.ssrLoadModule(`/src/components/${path}.ts`))[name];

before(async () => {
  globalThis.window ??= { addEventListener() {}, removeEventListener() {} };
  server = await createServer({ configFile: false, server: { middlewareMode: true } });
});
after(async () => {
  await server?.close();
});

const hass = (system, unit, value) => ({
  language: "en",
  config: { unit_system: { temperature: system } },
  states: {
    "sensor.t": { state: value, attributes: { unit_of_measurement: unit } },
    "climate.c": { state: "heat", attributes: { current_temperature: 21 } },
  },
});

/** All text of a lit template, nested templates and values included. */
function text(value) {
  if (Array.isArray(value)) return value.map(text).join("");
  if (value?.strings) return value.strings.map((s, i) => s + text(value.values[i] ?? "")).join("");
  return typeof value === "string" || typeof value === "number" ? String(value) : "";
}

const CASES = [
  ["°C", "°F", "68", "20.0\u00a0°C"],
  ["°F", "°C", "20", "68.0\u00a0°F"],
  ["°C", "°C", "20", "20.0\u00a0°C"],
];

test("room sensor row converts a sensor's own unit, not a climate reading", async () => {
  const Section = await load("rs-sensor-section", "RsSensorSection");
  for (const [system, unit, value, shown] of CASES) {
    const el = new Section();
    el.hass = hass(system, unit, value);
    assert.equal(el._tempValue("sensor.t"), shown);
    assert.equal(el._tempValue("climate.c"), `21.0\u00a0${system}`);
  }
});

test("outdoor sensor settings and their summary show Home Assistant's unit", async () => {
  const Panel = await load("settings/rs-settings-sensors", "RsSettingsSensors");
  const Settings = await load("rs-settings", "RsSettings");
  for (const [system, unit, value, shown] of CASES) {
    const panel = new Panel();
    panel.hass = hass(system, unit, value);
    panel.outdoorTempSensor = "sensor.t";
    assert.ok(text(panel.render()).includes(shown), `panel ${system}/${unit}`);

    const settings = new Settings();
    settings.hass = panel.hass;
    settings._outdoorTempSensor = "sensor.t";
    const summary = settings._summary("sensors").text;
    assert.ok(summary.replace(/\s/g, " ").includes(shown.replace(".0\u00a0", " ")), summary);
  }
});
