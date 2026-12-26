import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createServer } from "vite";

let server, Section, RoomDetail, Sensors, Devices;
before(async () => {
  server = await createServer({ configFile: false, server: { middlewareMode: true } });
  ({ RsDehumidifierSection: Section } = await server.ssrLoadModule("/src/components/rs-dehumidifier-section.ts"));
  ({ RsRoomDetail: RoomDetail } = await server.ssrLoadModule("/src/components/rs-room-detail.ts"));
  ({ RsSensorSection: Sensors } = await server.ssrLoadModule("/src/components/rs-sensor-section.ts"));
  ({ RsDeviceSection: Devices } = await server.ssrLoadModule("/src/components/rs-device-section.ts"));
});
after(async () => { await server?.close(); });

const config = {
  entity_id: "humidifier.bed", served_area_ids: ["bath", "office"], mode: "manual",
  min_run_minutes: 7, min_off_minutes: 9, power_watts: 230,
};

test("unrelated room saves preserve shared registration and humidity settings", async () => {
  const detail = new RoomDetail();
  const writes = [];
  detail.hass = { language: "en", callWS: async (payload) => { writes.push(payload); } };
  detail.area = { area_id: "bed" };
  detail.config = {
    area_id: "bed", devices: [], dehumidifier: config, humidity_comfort_enabled: false,
    humidity_target: 58, humidity_tolerance: 6, humidity_priority: "energy",
  };
  detail.dispatchEvent = () => true;
  detail._initFromConfig();
  detail._displayName = "Bedroom";
  await detail._doSave();
  assert.equal(writes.length, 1);
  // Only the edit is sent: the stored registration and humidity settings stay as they are.
  assert.equal(writes[0].display_name, "Bedroom");
  for (const key of ["dehumidifier", "humidity_comfort_enabled", "humidity_target", "humidity_tolerance", "humidity_priority"]) {
    assert.equal(key in writes[0], false, key);
  }
});

test("a changed dehumidifier is sent with the room save", async () => {
  const detail = new RoomDetail();
  const writes = [];
  detail.hass = { language: "en", callWS: async (payload) => { writes.push(payload); } };
  detail.area = { area_id: "bed" };
  detail.config = { area_id: "bed", devices: [], dehumidifier: config };
  detail.dispatchEvent = () => true;
  detail._initFromConfig();
  detail._dehumidifier = { ...config, min_run_minutes: 12 };
  await detail._doSave();
  assert.deepEqual(writes[0].dehumidifier, { ...config, min_run_minutes: 12 });
  assert.equal("devices" in writes[0], false);
});

test("selecting a physical device neither enables comfort nor changes served rooms", () => {
  const section = new Section();
  section.config = config;
  const events = [];
  section.dispatchEvent = (event) => { events.push(event); return true; };
  section._selectDevice({ detail: "switch.new", stopPropagation() {} });
  assert.equal(events.length, 1);
  assert.equal(events[0].type, "dehumidifier-changed");
  assert.deepEqual(events[0].detail, { ...config, entity_id: "switch.new" });
  section._selectDevice({ detail: "", stopPropagation() {} });
  assert.equal(events[1].detail, null);
});

test("new registrations default to automatic control with five minute protections", () => {
  const section = new Section();
  let change;
  section.dispatchEvent = (event) => { change = event.detail; return true; };
  section._selectDevice({ detail: "switch.new", stopPropagation() {} });
  assert.deepEqual(change, {
    entity_id: "switch.new", served_area_ids: [], mode: "auto", min_run_minutes: 5, min_off_minutes: 5, power_watts: 0,
  });
});

function renderedText(value) {
  if (value == null || typeof value === "symbol" || typeof value === "function") return "";
  if (Array.isArray(value)) return value.map(renderedText).join(" ");
  if (value.strings) return `${value.strings.join(" ")} ${value.values.map(renderedText).join(" ")}`;
  return String(value);
}

test("an unassigned device has a visible action that opens the humidity editor", () => {
  const section = new Section();
  section.hass = { language: "it", states: {}, areas: {} };
  section.humidity = { humidity_comfort_enabled: false, humidity_target: 55 };
  const detail = new RoomDetail();
  detail.hass = section.hass;
  detail.area = { area_id: "bed" };
  const events = [];
  section.dispatchEvent = (event) => {
    events.push(event);
    detail._openEdit("dehumidifier")();
    return true;
  };

  const view = section.render();
  assert.ok(renderedText(view).includes("Aggiungi deumidificatore"));
  const click = view.values.find((_, i) => view.strings[i].trimEnd().endsWith("@click="));
  assert.equal(typeof click, "function");
  click();
  assert.equal(events[0].type, "edit-click");
  assert.equal(events[0].bubbles, true);
  assert.equal(events[0].composed, true);
  assert.equal(detail._editing, "dehumidifier");
  assert.ok(renderedText(detail._renderEditDialog()).includes("rs-dehumidifier-section"));
  assert.equal(section.config, null);
  assert.equal(section.humidity.humidity_comfort_enabled, false);
});

test("local and shared devices offer configuration even with humidity comfort disabled", () => {
  const section = new Section();
  section.hass = { language: "en", states: {}, areas: {} };
  section.humidity = { humidity_comfort_enabled: false, humidity_target: 55 };
  section.config = config;
  assert.ok(renderedText(section.render()).includes("Configure dehumidifier"));
  section.config = null;
  section.live = { devices: [{
    entity_id: "switch.hall", owner_area_id: "hall", served_area_ids: ["bed"],
    state: "off", action: null, available: true, commanded: null, pending_rooms: [],
  }] };
  assert.ok(renderedText(section.render()).includes("Configure dehumidifier"));
  section.editing = true;
  const editor = renderedText(section.render());
  assert.ok(editor.includes("rs-entity-picker-field"));
  assert.ok(!editor.includes('class="configure"'));
});

test("observed switch on is distinct from drying and host constraints remain visible", () => {
  const section = new Section();
  section.hass = { language: "en", states: {}, areas: {} };
  section.humidity = { humidity_comfort_enabled: true, humidity_target: 55 };
  section.live = {
    request: "comfort", assigned_entity_id: null, devices: [{
      entity_id: "switch.bed", owner_area_id: "bed", served_area_ids: ["bed", "bath"],
      state: "on", action: null, available: true, reason: "humidity_floor", commanded: false,
      requesting_rooms: [], pending_rooms: ["bath"], target_humidity: 45, humidity_floor: 45,
    }],
  };
  const text = renderedText(section.render());
  assert.ok(text.includes("Host humidity limit reached"));
  assert.ok(text.includes("Turn-off command sent"));
  assert.ok(text.includes("Requests from"));
  assert.ok(text.includes("bath"));
  assert.ok(!text.includes("Dehumidifying"));
  section.live.devices[0].action = "drying";
  assert.ok(renderedText(section.render()).includes("Dehumidifying"));
});

test("editing presents indoor beneficiary choices and preserves an independent comfort opt-in", () => {
  const section = new Section();
  section.hass = { language: "en", states: {}, areas: {} };
  section.config = config;
  section.areaId = "bed";
  section.editing = true;
  section.humidity = { humidity_comfort_enabled: false, humidity_target: 55, humidity_tolerance: 5, humidity_priority: "balanced" };
  section.rooms = { bed: {}, bath: { display_name: "Bathroom" }, garden: { display_name: "Garden", is_outdoor: true } };
  const text = renderedText(section.render());
  assert.ok(text.includes("Bathroom"));
  assert.ok(!text.includes("Garden"));
  assert.ok(text.includes("Adding a device does not enable comfort automatically"));
});

function templates(value) {
  if (Array.isArray(value)) return value.flatMap(templates);
  if (!value?.strings) return [];
  return [value, ...value.values.flatMap(templates)];
}

function clickChoice(view, label) {
  const at = (t, name) => t.values.find((_, i) => t.strings[i].trimEnd().endsWith(name));
  const group = templates(view).find(t =>
    t.strings.join("").includes("<rs-segmented") && at(t, ".options=")?.some(o => o.label === label));
  assert.ok(group, `Missing choice: ${label}`);
  const option = at(group, ".options=").find(o => o.label === label);
  at(group, "@value-changed=")({ detail: { value: option.value }, stopPropagation() {} });
}

test("automatic and manual choices preserve device protections and do not opt into comfort", () => {
  const section = new Section();
  section.hass = { language: "it", states: {}, areas: {} };
  section.areaId = "bed";
  section.config = config;
  section.editing = true;
  section.humidity = { humidity_comfort_enabled: false, humidity_target: 55, humidity_tolerance: 5, humidity_priority: "balanced" };
  const events = [];
  section.dispatchEvent = event => { events.push(event); return true; };
  clickChoice(section.render(), "Automatico");
  assert.equal(events[0].type, "dehumidifier-changed");
  assert.deepEqual(events[0].detail, { ...config, mode: "auto" });
  clickChoice(section.render(), "Manuale");
  assert.deepEqual(events[1].detail, config);
  clickChoice(section.render(), "Risparmio energetico");
  assert.equal(events[2].type, "humidity-changed");
  assert.deepEqual(events[2].detail, { humidity_priority: "energy" });
  assert.equal(section.humidity.humidity_comfort_enabled, false);
});

test("disabled automation explains both climate switches and identifies the host room", () => {
  const section = new Section();
  section.hass = { language: "it", states: {}, areas: {} };
  section.humidity = { humidity_comfort_enabled: true, humidity_target: 55 };
  section.currentHumidity = 61;
  section.rooms = { hall: { display_name: "Corridoio" } };
  section.live = { devices: [{
    entity_id: "humidifier.hall", owner_area_id: "hall", served_area_ids: ["hall", "bed"],
    state: "off", action: null, available: true, reason: "disabled", commanded: null,
    target_humidity: 45, humidity_floor: 45, pending_rooms: [],
  }] };
  const text = renderedText(section.render());
  assert.ok(text.includes("Comfort attivo"));
  assert.ok(text.includes("impostazioni generali e nella stanza ospitante, Corridoio"));
  assert.ok(text.includes("61") && text.includes("55") && text.includes("45"));
  assert.ok(text.includes("Può essere diverso dal target comfort"));

  section.editing = true;
  section.live = undefined;
  section.config = config;
  for (const [global, room] of [[false, true], [true, false], [true, true]]) {
    section.climateControlActive = global;
    section.roomControlEnabled = room;
    const view = renderedText(section.render());
    assert.equal(view.includes("Controllo automatico disabilitato"), !global || !room);
  }
});

test("shared-only rooms explain where to manage sharing without creating a local registration", () => {
  const section = new Section();
  section.hass = { language: "en", states: {}, areas: {} };
  section.areaId = "bed";
  section.editing = true;
  section.humidity = { humidity_comfort_enabled: false, humidity_target: 55 };
  section.rooms = { hall: { display_name: "Hall" } };
  section.live = { devices: [{ owner_area_id: "hall" }] };
  const text = renderedText(section.render());
  assert.ok(text.includes("A shared appliance already serves this room"));
  assert.ok(text.includes("Change sharing in the host room"));
  assert.ok(text.includes("Hall"));
  assert.equal(section.config, null);
});

test("a registered device waiting for live data is not shown as unassigned", () => {
  const section = new Section();
  section.hass = { language: "en", states: {}, areas: {} };
  section.config = config;
  section.humidity = { humidity_comfort_enabled: false, humidity_target: 55 };
  const text = renderedText(section.render());
  assert.ok(text.includes("Appliance registered"));
  assert.ok(!text.includes("No dedicated or shared device assigned"));
  assert.ok(text.includes("Mold prevention still follows its own settings"));
});

test("equipment cards remain actionable without any configured entities", () => {
  for (const [Component, action] of [
    // 2.0 cards: an "add" row that opens the section's dialog
    [Sensors, "Aggiungi sensore"],
    [Devices, "Aggiungi dispositivo"],
  ]) {
    const section = new Component();
    section.hass = { language: "it", states: {}, areas: {} };
    const text = renderedText(section.render());
    assert.ok(text.includes(action), action);
  }
  const sensors = new Sensors();
  sensors.hass = { language: "it", states: { "binary_sensor.window": { state: "unavailable", attributes: {} } } };
  sensors.windowSensors = new Set(["binary_sensor.window"]);
  const text = renderedText(sensors._renderControlRows([]));
  assert.ok(text.includes("Non disponibile"));
  assert.ok(!text.includes("Chiusa"));
});

test("seasonal targets start from the room target and can be cleared", () => {
  const section = new Section();
  section.hass = { language: "en", states: {} };
  section.humidity = {
    humidity_comfort_enabled: true, humidity_target: 55, humidity_tolerance: 5,
    humidity_priority: "balanced", humidity_season_targets: {},
  };
  const events = [];
  section.dispatchEvent = (event) => { events.push(event.detail); return true; };
  assert.equal(section._seasonTargetsEnabled(), false);
  section._toggleSeasonTargets(true);
  assert.deepEqual(events[0], {
    humidity_season_targets: { winter: 55, spring: 55, summer: 55, autumn: 55 },
  });
  section.humidity = { ...section.humidity, ...events[0] };
  section._seasonTarget("winter", 20);
  assert.equal(events[1].humidity_season_targets.winter, 30);
  section._toggleSeasonTargets(false);
  assert.deepEqual(events[2], { humidity_season_targets: {} });
});

test("start mode choices come from the native humidifier only", () => {
  const section = new Section();
  section.hass = {
    language: "en",
    states: { "humidifier.bed": { attributes: { available_modes: ["auto", "clothes_dry"] } } },
  };
  section.config = { ...config, mode: "auto" };
  assert.deepEqual(section._availableModes(), ["auto", "clothes_dry"]);
  section.config = { ...config, entity_id: "switch.plug", mode: "auto" };
  assert.deepEqual(section._availableModes(), []);
});

test("room saves keep seasonal humidity targets", async () => {
  const detail = new RoomDetail();
  const writes = [];
  detail.hass = { language: "en", callWS: async (payload) => { writes.push(payload); } };
  detail.area = { area_id: "bed" };
  detail.config = {
    area_id: "bed", devices: [], dehumidifier: { ...config, start_mode: "auto" },
    humidity_comfort_enabled: true, humidity_target: 55, humidity_tolerance: 5,
    humidity_priority: "balanced", humidity_season_targets: { winter: 48 },
  };
  detail.dispatchEvent = () => true;
  detail._initFromConfig();
  await detail._doSave();
  // Nothing changed: nothing is written, the stored seasonal targets are kept.
  assert.equal(writes.length, 0);
  detail._humidity = { ...detail._humidity, humidity_target: 52 };
  await detail._doSave();
  assert.equal(writes[0].humidity_target, 52);
  assert.equal("humidity_season_targets" in writes[0], false);
  assert.equal("dehumidifier" in writes[0], false);
});

test("forecast shows minutes per room, power, heat and the estimate hint until learned", () => {
  const section = new Section();
  section.hass = { language: "en", states: {}, areas: {} };
  section.humidity = { humidity_comfort_enabled: true, humidity_target: 55 };
  section.live = {
    request: "comfort", assigned_entity_id: null, devices: [{
      entity_id: "switch.bed", owner_area_id: "bed", served_area_ids: ["bed", "bath"],
      state: "on", action: "drying", available: true, reason: null, commanded: true,
      requesting_rooms: ["bath"], pending_rooms: ["bath"], target_humidity: 55, humidity_floor: null,
      forecast_minutes: { bed: 0, bath: 90 }, forecast_power_w: 200, forecast_heat_c: 1.4, forecast_learned: false,
    }],
  };
  const text = renderedText(section.render());
  assert.ok(text.includes("Forecast to target"));
  assert.ok(text.includes("90 min"));
  assert.ok(text.includes("200 W"));
  assert.ok(text.includes("+1.4 °C"));
  assert.ok(text.includes("improves as the unit runs"));
  section.live.devices[0].forecast_learned = true;
  assert.ok(!renderedText(section.render()).includes("improves as the unit runs"));
});

test("forecast flags unreachable targets, shows last run and unbounded ETA", () => {
  const section = new Section();
  section.hass = { language: "en", states: {}, areas: {} };
  section.humidity = { humidity_comfort_enabled: true, humidity_target: 55 };
  section.live = {
    request: "comfort", assigned_entity_id: null, devices: [{
      entity_id: "switch.bed", owner_area_id: "bed", served_area_ids: ["bed"],
      state: "on", action: "drying", available: true, reason: null, commanded: true,
      requesting_rooms: ["bed"], pending_rooms: [], target_humidity: 55, humidity_floor: null,
      forecast_minutes: { bed: null }, forecast_unreachable: true, forecast_learned: true,
      last_run: { predicted: 62.4, actual: 80 },
    }],
  };
  const text = renderedText(section.render());
  assert.ok(text.includes("> 12 h"));
  assert.ok(text.includes("not reachable within 12 hours"));
  assert.ok(text.replace(/\s+/g, " ").includes("62 80"), text);
});

test("power sensor is kept across other edits and removed when cleared", () => {
  const section = new Section();
  section.config = { ...config, power_entity: "sensor.dryer_power" };
  const events = [];
  section.dispatchEvent = (event) => { events.push(event); return true; };
  section._deviceChanged({ ...section.config, min_run_minutes: 11 });
  assert.equal(events[0].detail.power_entity, "sensor.dryer_power");
  section._deviceChanged({ ...section.config, power_entity: undefined });
  assert.equal("power_entity" in JSON.parse(JSON.stringify(events[1].detail)), false);
});

test("measured power is labelled and the picker only offers power sensors", () => {
  const section = new Section();
  section.hass = { language: "en", states: {}, areas: {} };
  section.humidity = { humidity_comfort_enabled: true, humidity_target: 55 };
  section.live = {
    request: "comfort", assigned_entity_id: null, devices: [{
      entity_id: "switch.bed", owner_area_id: "bed", served_area_ids: ["bed"],
      state: "on", action: "drying", available: true, reason: null, commanded: true,
      requesting_rooms: ["bed"], pending_rooms: [], target_humidity: 55, humidity_floor: null,
      forecast_minutes: { bed: 30 }, forecast_power_w: 150, measured_power_w: 150, forecast_learned: true,
    }],
  };
  assert.ok(renderedText(section.render()).includes("measured"));
  section.live.devices[0].measured_power_w = null;
  assert.ok(!renderedText(section.render()).includes("measured"));
});

// ── 2.0 controls in the editor: same events and details as the old controls ──
function editor(humidity = {}) {
  const section = new Section();
  section.hass = { language: "en", states: {}, areas: {} };
  section.areaId = "bed";
  section.config = config;
  section.editing = true;
  section.rooms = { bed: {}, bath: { display_name: "Bathroom" }, office: { display_name: "Office" }, hall: { display_name: "Hall" } };
  section.humidity = { humidity_comfort_enabled: false, humidity_target: 55, humidity_tolerance: 5, humidity_priority: "balanced", ...humidity };
  const events = [];
  section.dispatchEvent = event => { events.push({ type: event.type, detail: event.detail }); return true; };
  return { section, events };
}

// Values bound to `name` on the element `tag` itself (the binding's open tag is that element)
function bound(view, tag, name) {
  return templates(view).flatMap(t => t.values.filter((_, i) => {
    const before = t.strings.slice(0, i + 1).join(" ");
    return before.trimEnd().endsWith(name + "=") && before.lastIndexOf("<") === before.lastIndexOf(tag);
  }));
}

function row(view, heading) {
  const t = templates(view).find(t => t.strings.join("").includes("<rs-list-row") && t.values.includes(heading));
  assert.ok(t, `Missing row: ${heading}`);
  return t.values.find((_, i) => t.strings[i].trimEnd().endsWith("@toggle-changed="));
}

test("served rooms are switch rows that add and remove the room like the old checkboxes", () => {
  const { section, events } = editor();
  row(section.render(), "Hall")({ detail: true });
  row(section.render(), "Bathroom")({ detail: false });
  assert.deepEqual(events.map(e => e.type), ["dehumidifier-changed", "dehumidifier-changed"]);
  assert.deepEqual(events[0].detail, { ...config, served_area_ids: ["bath", "office", "hall"] });
  assert.deepEqual(events[1].detail, { ...config, served_area_ids: ["office"] });
});

test("comfort and seasonal switches send the same humidity changes", () => {
  const { section, events } = editor();
  row(section.render(), "Humidity comfort")({ detail: true });
  row(section.render(), "Different target per season")({ detail: true });
  assert.deepEqual(events[0], { type: "humidity-changed", detail: { humidity_comfort_enabled: true } });
  assert.equal(events[1].type, "humidity-changed");
  assert.deepEqual(Object.values(events[1].detail.humidity_season_targets), [55, 55, 55, 55]);
});

test("every humidity and protection number is an rs-number-field with the old range and step", () => {
  const { section, events } = editor({ humidity_season_targets: { winter: 50, spring: 50, summer: 60, autumn: 50 } });
  const view = section.render();
  assert.equal(bound(view, "<rs-threshold-field", ".value").length, 0);
  assert.equal(bound(view, "<rs-number-field", "@input").length, 0, "no event on input alone");
  assert.deepEqual(bound(view, "<rs-number-field", ".min"), [30, 0, 30, 30, 30, 30, 0, 0, 0, 65, 45, 0, 20, 1]);
  assert.deepEqual(bound(view, "<rs-number-field", ".max"), [80, 20, 80, 80, 80, 80, 1440, 1440, 100000, 90, 89, 1440, 1440, 1440]);
  assert.deepEqual(bound(view, "<rs-number-field", ".step"), [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 15]);
  const handlers = bound(view, "<rs-number-field", "@value-changed");
  [60, 8, 45, 50, 65, 50, 10, 12, 300, 75, 60, 120, 45, 0].forEach((value, i) => handlers[i]({ detail: { value }, currentTarget: { requestUpdate() {} } }));
  assert.deepEqual(events.map(e => e.detail), [
    { humidity_target: 60 },
    { humidity_tolerance: 8 },
    { humidity_season_targets: { winter: 45, spring: 50, summer: 60, autumn: 50 } },
    { humidity_season_targets: { winter: 50, spring: 50, summer: 60, autumn: 50 } },
    { humidity_season_targets: { winter: 50, spring: 50, summer: 65, autumn: 50 } },
    { humidity_season_targets: { winter: 50, spring: 50, summer: 60, autumn: 50 } },
    { ...config, min_run_minutes: 10 },
    { ...config, min_off_minutes: 12 },
    { ...config, power_watts: 300 },
    { ...config, vacation_start_rh: 75 },
    { ...config, vacation_stop_rh: 60 },
    { ...config, vacation_max_minutes: 120 },
    { ...config, vacation_cycle_minutes: 45 },
    { ...config, laundry_minutes: 1 }, // clamped: a laundry run lasts at least a minute
  ]);
});

test("the humidity number field commits a rounded value on change only (55.4 → 55)", async () => {
  const { RsNumberField } = await server.ssrLoadModule("/src/components/shared/rs-number-field.ts");
  const field = new RsNumberField();
  Object.assign(field, { value: 50, min: 30, max: 80, step: 1 });
  const out = [];
  field.dispatchEvent = e => { out.push(e.detail.value); return true; };
  field._onChange({ stopPropagation() {}, target: { value: "55.4" } });
  assert.deepEqual(out, [55]);
});

test("the device panel names the device once (field label, no repeated heading)", () => {
  const { section } = editor();
  const values = templates(section.render()).flatMap(t => t.values);
  assert.equal(values.filter(v => v === "Physical device").length, 1);
});

function liveSection(device) {
  const section = new Section();
  const calls = [];
  section.hass = { language: "en", states: {}, areas: {}, callWS: async (msg) => { calls.push(msg); return {}; } };
  section.humidity = { humidity_comfort_enabled: true, humidity_target: 56 };
  section.live = {
    request: null, assigned_entity_id: null, devices: [{
      entity_id: "humidifier.bed", owner_area_id: "bed", served_area_ids: ["bed"],
      state: "off", action: null, available: true, reason: null, commanded: false,
      requesting_rooms: [], pending_rooms: [], target_humidity: 45, humidity_floor: null, ...device,
    }],
  };
  return { section, calls };
}

function clickable(view, label) {
  const t = templates(view).find(t => t.strings.join("").includes("<button") && t.values.includes(label));
  assert.ok(t, `Missing button: ${label}`);
  const at = t.values.indexOf(label);
  return t.values.findLast((_, i) => i < at && t.strings[i].trimEnd().endsWith("@click="));
}

test("laundry can be started, extended and stopped from the device card", async () => {
  const { section, calls } = liveSection({});
  await clickable(section.render(), "Dry laundry")();
  section.live.devices[0].laundry_until = 1_800_000_000;
  section.live.devices[0].state = "on";
  const text = renderedText(section.render());
  assert.ok(text.includes("Drying laundry until"));
  assert.ok(text.includes("not judged from the room humidity"));
  await clickable(section.render(), "+1 h")();
  await clickable(section.render(), "Stop")();
  assert.deepEqual(calls.map(c => [c.action, c.minutes]), [["start", undefined], ["start", 60], ["stop", undefined]]);
});

test("over-dry wait, last decisions and today's usage are explained", () => {
  const { section } = liveSection({
    reason: "overdry", overdry_until: 1_800_000_000, start_reason: "mold", stop_reason: "overdry",
    today: { date: "2026-12-18", run_min: 90, night_min: 0, cycles: 3, energy_wh: 375, energy: "estimated" },
    yesterday: { date: "2026-12-17", run_min: 600, night_min: 240, cycles: 18, energy_wh: 2500, energy: "estimated" },
  });
  const text = renderedText(section.render()).replace(/\s+/g, " ");
  assert.ok(text.includes("Waiting: the air is already dry enough"));
  assert.ok(text.includes("A new mold run would barely help"));
  assert.ok(text.includes("Mold prevention"));
  assert.ok(text.includes("Air already dry enough"));
  assert.ok(text.includes("1.5 h"));
  assert.ok(text.includes("0.38") && text.includes("estimated from nominal power"));
  assert.ok(text.includes("10.0 h 18 starts"));
});

test("laundry settings offer the native modes and a fan speed", () => {
  const { section, events } = editor();
  section.config = { ...config, mode: "auto", entity_id: "humidifier.bed", fan_entity: "select.fan" };
  section.hass.states["humidifier.bed"] = { attributes: { available_modes: ["auto", "clothes_dry"] } };
  const view = section.render();
  const text = renderedText(view);
  assert.ok(text.includes("Laundry drying"));
  assert.ok(text.includes("roommind.start_laundry"));
  const selects = templates(view).filter(t => t.strings.join("").includes("<ha-select") && t.values.includes("Laundry mode"));
  assert.equal(selects.length, 1);
  assert.deepEqual(events, []);
});

/** The first number field with this label in a rendered template: its bindings by name. */
function numberField(value, label) {
  if (Array.isArray(value)) return value.map((v) => numberField(v, label)).find(Boolean);
  if (!value?.strings) return undefined;
  if (value.values.includes(label) && value.strings.join("").includes("rs-number-field")) {
    const at = value.values.indexOf(label);
    const fields = {};
    for (let i = at; i < value.values.length && !(i > at && value.strings[i].includes("</rs-number-field>")); i++)
      fields[value.strings[i].match(/[.@]?([\w-]+)=$/)?.[1]] = value.values[i];
    return fields;
  }
  return value.values.map((v) => numberField(v, label)).find(Boolean);
}

function vacationSection(changes, live) {
  const section = new Section();
  section.hass = { language: "en", states: {}, areas: {} };
  section.areaId = "bed";
  section.humidity = { humidity_comfort_enabled: false, humidity_target: 55, humidity_priority: "balanced" };
  section.config = { ...config, mode: "auto", ...changes };
  section.editing = true;
  section.live = live;
  const events = [];
  section.dispatchEvent = (event) => { events.push(event.detail); return true; };
  return { section, events };
}

test("vacation limits are optional: an emptied field leaves nothing behind", () => {
  const { section, events } = vacationSection({ vacation_start_rh: 75, vacation_max_minutes: 120 });
  const view = section.render();
  const start = numberField(view, "Start: wall humidity");
  const minutes = numberField(view, "Max minutes per day");
  assert.deepEqual([start.value, start.min, start.max], [75, 65, 90]);
  assert.deepEqual([minutes.value, minutes.min, minutes.max], [120, 0, 1440]);
  start["value-changed"]({ detail: { value: null }, currentTarget: { requestUpdate() {} } });
  minutes["value-changed"]({ detail: { value: null }, currentTarget: { requestUpdate() {} } });
  const sent = events.map((e) => JSON.parse(JSON.stringify(e)));
  assert.equal("vacation_start_rh" in sent[0], false);
  assert.equal(sent[0].vacation_max_minutes, 120);
  assert.equal("vacation_max_minutes" in sent[1], false);
});

test("daily vacation minutes are 0 or fit a minimum run, whichever field changes", () => {
  const { section, events } = vacationSection({ min_run_minutes: 30, vacation_max_minutes: 30 });
  const enter = (label, value) => {
    const field = { value: section.config.vacation_max_minutes, requestUpdate: (name, old) => { field.redrawn = [name, old]; } };
    numberField(section.render(), label)["value-changed"]({ detail: { value }, currentTarget: field });
    assert.deepEqual(field.redrawn, ["value", value]); // also when its value stays the same
    return [events.at(-1).vacation_max_minutes, field.value];
  };
  assert.deepEqual(enter("Max minutes per day", 10), [30, 30]); // the field shows it too
  assert.deepEqual(enter("Max minutes per day", 0), [0, 0]);
  section._number("min_run_minutes", 45);
  assert.equal(events.at(-1).vacation_max_minutes, 45);
  section.config = { ...section.config, min_run_minutes: 5 };
  assert.deepEqual(enter("Max minutes per day", 10), [20, 20]);
});

test("the vacation minutes used today show while the limits apply, a note in manual control", () => {
  const live = (vacation) => ({ request: null, assigned_entity_id: null, devices: [{
    entity_id: "humidifier.bed", owner_area_id: "bed", served_area_ids: ["bed"], state: "off", available: true,
    reason: "vacation_limit", commanded: false, requesting_rooms: [], pending_rooms: [], mode: "auto",
    today: { run_min: 40, night_min: 0, cycles: 1, energy: null, energy_wh: null }, vacation,
  }] });
  const text = (changes, vacation, editing) => {
    const { section } = vacationSection(changes, live(vacation));
    section.editing = editing;
    return renderedText(section.render());
  };
  const limits = { start_rh: 75, max_minutes: 120 };
  for (const editing of [true, false])
    assert.ok(text({}, limits, editing).includes("Vacation: 40 of 120 min today"));
  assert.ok(text({}, limits, false).includes("no more automatic runs today"));
  assert.ok(!text({}, null, true).includes("of 120 min today"));
  assert.ok(!text({}, { start_rh: null, max_minutes: 0 }, false).includes("min today"));
  assert.ok(text({ mode: "manual" }, null, true).includes("these limits do not apply"));
  assert.ok(!text({}, null, true).includes("these limits do not apply"));
});

test("the vacation stop stays below the start and a cycle fits a minimum run", () => {
  const { section, events } = vacationSection({ min_run_minutes: 30, vacation_start_rh: 68, vacation_stop_rh: 65 });
  const enter = (label, value) => {
    numberField(section.render(), label)["value-changed"]({ detail: { value }, currentTarget: { requestUpdate() {} } });
    return JSON.parse(JSON.stringify(events.at(-1)));
  };
  assert.equal(enter("Stop: wall humidity", 70).vacation_stop_rh, 67);
  assert.equal(enter("Start: wall humidity", 65).vacation_stop_rh, 64);
  assert.equal(enter("Start: wall humidity", null).vacation_stop_rh, 64); // empty = 65
  assert.equal("vacation_stop_rh" in enter("Stop: wall humidity", null), false);
  assert.equal(enter("Longest cycle", 20).vacation_cycle_minutes, 30);
  assert.equal("vacation_cycle_minutes" in enter("Longest cycle", null), false);
});

/** The time fields of a rendered template: value, label and change handler. */
function timeFields(value) {
  if (Array.isArray(value)) return value.flatMap(timeFields);
  if (!value?.strings) return [];
  if (value.strings.join("").includes('type="time"')) return [value.values];
  return value.values.flatMap(timeFields);
}

test("start times: one field each and an empty one to add the next, an emptied one goes away", () => {
  const { section, events } = vacationSection({});
  const enter = (index, value) => {
    const field = { value };
    timeFields(section.render())[index][2]({ target: field });
    section.config = JSON.parse(JSON.stringify(events.at(-1)));
    return [section.config.vacation_times, field.value];
  };
  assert.deepEqual(timeFields(section.render()).map((f) => f.slice(0, 2)), [["Add a start time", ""]]);
  assert.deepEqual(enter(0, "09:00"), [["09:00"], "09:00"]);
  assert.deepEqual(enter(1, "18:00:00"), [["09:00", "18:00"], "18:00"]);
  assert.deepEqual(timeFields(section.render()).map((f) => f.slice(0, 2)),
    [["Start time 1", "09:00"], ["Start time 2", "18:00"], ["Add a start time", ""]]);
  assert.deepEqual(enter(1, "19:30"), [["09:00", "19:30"], "19:30"]);
  assert.deepEqual(enter(0, ""), [["19:30"], "19:30"]);
  enter(0, "");
  assert.equal("vacation_times" in section.config, false);
  section.config = { ...section.config, vacation_times: Array(24).fill("09:00") };
  assert.equal(timeFields(section.render()).length, 24);
});

test("between start times the device says what it waits for", () => {
  const { section } = vacationSection({}, { request: null, assigned_entity_id: null, devices: [{
    entity_id: "humidifier.bed", owner_area_id: "bed", served_area_ids: ["bed"], state: "off", available: true,
    reason: "vacation_schedule", commanded: false, requesting_rooms: [], pending_rooms: [], mode: "auto",
    stop_reason: "vacation_schedule",
    today: { run_min: 60, night_min: 0, cycles: 1, energy: null, energy_wh: null },
    vacation: { start_rh: 68, stop_rh: 65, max_minutes: 120, times: ["09:00", "18:00"] },
  }] });
  section.editing = false;
  const text = renderedText(section.render());
  assert.ok(text.includes("starts only at the set times"));
  assert.ok(text.includes("End of the vacation cycle"));
  assert.ok(text.includes("Vacation: 60 of 120 min today"));
});
