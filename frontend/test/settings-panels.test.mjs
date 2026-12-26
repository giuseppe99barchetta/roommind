import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createServer } from "vite";

let server, Settings;
const panels = {};
const NAMES = [
  "general",
  "sensors",
  "control",
  "presence",
  "vacation",
  "valve",
  "compressor",
  "mold",
  "notifications",
  "learning",
  "head-offset",
  "heating-system",
  "adaptive-comfort",
];
before(async () => {
  globalThis.window ??= { addEventListener() {}, removeEventListener() {} };
  server = await createServer({ configFile: false, server: { middlewareMode: true } });
  ({ RsSettings: Settings } = await server.ssrLoadModule("/src/components/rs-settings.ts"));
  for (const name of NAMES) {
    const mod = await server.ssrLoadModule(`/src/components/settings/rs-settings-${name}.ts`);
    panels[name] = Object.values(mod).find((v) => typeof v === "function" && v.prototype?.render);
  }
});
after(async () => {
  await server?.close();
});

const hass = {
  language: "en",
  areas: { sala: { area_id: "sala", name: "Sala" } },
  floors: { f: { floor_id: "f", name: "F" } },
  states: {},
  entities: {},
  devices: {},
  config: { unit_system: { temperature: "°C" } },
  callWS: async () => ({}),
};

function handlers(value, out = []) {
  if (typeof value === "function") out.push(value);
  else if (Array.isArray(value)) value.forEach((v) => handlers(v, out));
  else if (value && typeof value === "object" && value.strings) handlers(value.values, out);
  return out;
}

/** Every toggle / field / choice of every panel, fired; what each panel emits as settings. */
function touchEveryPanel() {
  const emitted = [];
  const props = {
    general: {},
    sensors: { outdoorTempSensor: "sensor.out" },
    control: {},
    presence: { presenceEnabled: true, presencePersons: ["person.a"] },
    vacation: { vacationActive: true },
    valve: { valveProtectionEnabled: true },
    compressor: {
      compressorGroups: [
        {
          id: "g",
          name: "G",
          members: ["climate.a"],
          min_run_minutes: 5,
          min_off_minutes: 3,
          master_entity: "",
          conflict_resolution: "heating_priority",
          action_script: "",
          enforce_uniform_mode: false,
        },
      ],
    },
    mold: {
      moldDetectionEnabled: true,
      moldPreventionEnabled: true,
      moldPreventionDehumidificationEnabled: true,
    },
    notifications: { notificationsEnabled: true, moldPreventionEnabled: true },
    learning: { rooms: { sala: { area_id: "sala", devices: [{}], temperature_sensor: "s" } } },
    "head-offset": {},
    "heating-system": {
      budgetEnabled: true,
      boilerEntity: "climate.boiler",
      bypassEntities: ["switch.b"],
    },
    "adaptive-comfort": { settings: { adaptive_comfort_enabled: true }, weatherEntity: "weather.home" },
  };
  for (const name of NAMES) {
    const p = new panels[name]();
    p.hass = hass;
    Object.assign(p, props[name]);
    p.dispatchEvent = (e) => {
      if (e.type === "setting-changed") emitted.push({ panel: name, ...e.detail });
      return true;
    };
    for (const fn of handlers(p.render())) {
      for (const detail of [true, false, { value: 7 }, { value: "off" }]) {
        try {
          fn({
            detail,
            target: { value: "5", checked: true },
            currentTarget: { value: "5" },
            stopPropagation() {},
            preventDefault() {},
          });
        } catch {
          /* handlers that need a real DOM event */
        }
      }
    }
  }
  return emitted;
}

const FORBIDDEN = [
  "price_entity",
  "coil_dry_enabled",
  "coil_dry_minutes",
  "coil_dry_mode",
  "coil_dry_fan_mode",
  "coil_dry_min_cooling_minutes",
  "coil_dry_drain_minutes",
  "mold_f_rsi",
  "control_mode",
  "mold_prevention_intensity",
  "mold_prevention_reheat_enabled",
];

test("touching every settings panel saves no key the fork's backend rejects or drops", () => {
  const emitted = touchEveryPanel();
  const keys = new Set(emitted.map((e) => e.key));
  for (const bad of ["controlMode", "moldFRsi", "moldPreventionIntensity", "priceEntity"])
    assert.equal(keys.has(bad), false, bad);
  const s = new Settings();
  s.hass = hass;
  s._autoSave = () => {};
  for (const e of emitted) s._onSettingChanged({ detail: { key: e.key, value: e.value } });
  const payload = s._buildPayload();
  for (const bad of FORBIDDEN) assert.equal(bad in payload, false, bad);
});

test("the fork's own settings are reachable from their panels and land in the payload", () => {
  const emitted = touchEveryPanel();
  const s = new Settings();
  s.hass = hass;
  s._autoSave = () => {};
  for (const e of emitted) s._onSettingChanged({ detail: { key: e.key, value: e.value } });
  const keys = new Set(emitted.map((e) => e.key));
  for (const [field, payloadKey] of [
    ["temperatureRoundingMode", "temperature_rounding_mode"],
    ["acHeadOffsetEnabled", "ac_head_offset_enabled"],
    ["moldPreventionSustainedMinutes", "mold_prevention_sustained_minutes"],
    ["moldPreventionDehumidificationEnabled", "mold_prevention_dehumidification_enabled"],
    ["moldPreventionDryMinTemperature", "mold_prevention_dry_min_temperature"],
    ["windowOpenNotificationMinutes", "window_open_notification_minutes"],
    ["bypassChildLock", "hydraulic_bypass_child_lock"],
    ["budgetEnabled", "power_budget_enabled"],
    ["minRadiatorWatts", "boiler_min_radiator_watts"],
    ["boilerAlertMinutes", "boiler_alert_minutes"],
    ["vacationTemp", "vacation_temp"],
    ["vacationCool", "vacation_cool"],
    ["vacationCoolingEnabled", "vacation_cooling_enabled"],
    ["vacationMoldBoost", "vacation_mold_boost"],
    ["gasPricePerM3", "gas_price_per_m3"],
    ["gasKwhPerM3", "gas_kwh_per_m3"],
    ["boilerEfficiency", "boiler_efficiency_percent"],
    ["copWarm", "heat_pump_cop_warm"],
    ["copCold", "heat_pump_cop_cold"],
    ["powerWaitMinutes", "power_wait_radiator_minutes"],
    ["overloadShedding", "power_overload_shedding"],
    ["adaptiveComfort", "adaptive_comfort_enabled"],
  ]) {
    assert.ok(keys.has(field), `${field} emitted (got ${[...keys].join(",")})`);
    assert.ok(payloadKey in s._buildPayload(), payloadKey);
  }
});

test("the pre-heat line: up to the horizon from the default weight, a limit below it", async () => {
  const { preheatLeadHours } = await server.ssrLoadModule("/src/utils/constants.ts");
  assert.equal(preheatLeadHours(70), null);
  assert.equal(preheatLeadHours(100), null);
  assert.equal(preheatLeadHours(35), 6);
  assert.equal(preheatLeadHours(0), 0);
});

test("learn faster stays available while a learned room waits (outdoor sensor gone) or is paused", () => {
  const room = {
    area_id: "sala",
    devices: [{}],
    temperature_sensor: "sensor.t",
    live: { n_observations: 400, learning_paused_reason: "outdoor_unavailable", confidence: 0.5 },
  };
  for (const disabled of [[], ["sala"]]) {
    const p = new panels.learning();
    p.hass = hass;
    p.rooms = { sala: room };
    p.learningDisabledRooms = disabled;
    const disabledBindings = [];
    (function walk(v) {
      if (Array.isArray(v)) return v.forEach(walk);
      if (!v || typeof v !== "object" || !v.strings) return;
      v.strings.forEach((s, i) => {
        if (v.strings.join("").includes("<rs-icon-button") && s.trimEnd().endsWith(".disabled="))
          disabledBindings.push(v.values[i]);
      });
      v.values.forEach(walk);
    })(p._renderRoom("sala", "Sala", room));
    assert.deepEqual(disabledBindings, [false], `paused=${disabled.length > 0}`);
  }
});

test("learn faster is not offered before the room has a model", () => {
  const room = { area_id: "sala", devices: [{}], temperature_sensor: "sensor.t", live: {} };
  const p = new panels.learning();
  p.hass = hass;
  p.rooms = { sala: room };
  const tpl = p._renderRoom("sala", "Sala", room);
  const found = [];
  (function walk(v) {
    if (Array.isArray(v)) return v.forEach(walk);
    if (!v || typeof v !== "object" || !v.strings) return;
    v.strings.forEach((s, i) => {
      if (v.strings.join("").includes("<rs-icon-button") && s.trimEnd().endsWith(".disabled="))
        found.push(v.values[i]);
    });
    v.values.forEach(walk);
  })(tpl);
  assert.deepEqual(found, [true]);
});

// ── Safety preview in the 2.0 controls: same request, mode change clears the result ──
test("safety preview: segmented mode, a button that runs the same read-only request, rows", async () => {
  const mod = await server.ssrLoadModule("/src/components/settings/rs-settings-preview.ts");
  const p = new mod.RsSettingsPreview();
  const calls = [];
  p.hass = {
    ...hass,
    callWS: async (msg) => {
      calls.push(msg);
      return {
        read_only: true,
        mode: msg.mode,
        house_available_watts: 1234.4,
        power_sensor_healthy: true,
        power_sensor_age_seconds: 12,
        boiler_state: "idle",
        bypass_acknowledged: false,
        boiler_demand_rooms: [],
        rooms: {
          living_room: {
            watts: 800,
            source: "learned",
            samples: 3,
            already_running: false,
            would_allow: true,
            reason: "eligible",
            current_decision_reasons: ["window_open"],
          },
        },
      };
    },
  };
  const view = p.render();
  const text = JSON.stringify(view.strings);
  assert.ok(!text.includes("<select") && !text.includes("<button"), "no native select/button");
  const [pick] = handlers(view).filter((fn) => String(fn).includes("_mode"));
  pick({ detail: { value: "heating" }, stopPropagation() {} });
  assert.equal(p._mode, "heating");
  await p._refresh();
  assert.deepEqual(calls, [{ type: "roommind/control/preview", mode: "heating" }]);
  const rows = JSON.stringify(p.render(), (k, v) => (typeof v === "function" ? undefined : v));
  assert.ok(rows.includes("1234 W"), rows);
  assert.ok(rows.includes("living room"), rows);
  assert.ok(rows.includes("800 W"), rows);
  // a new mode drops the old result, as the select did
  handlers(p.render()).filter((fn) => String(fn).includes("_mode"))[0]({
    detail: { value: "dry" },
    stopPropagation() {},
  });
  assert.equal(p._result, undefined);
});

// ── Heating system: every number is an rs-number-field with the backend's range ──
function ownBindings(value, tag, name, out = []) {
  if (Array.isArray(value)) value.forEach((v) => ownBindings(v, tag, name, out));
  else if (value && typeof value === "object" && value.strings) {
    value.values.forEach((v, i) => {
      const before = value.strings.slice(0, i + 1).join("\u0000");
      if (
        before.trimEnd().endsWith(name + "=") &&
        before.lastIndexOf("<") === before.lastIndexOf(tag)
      )
        out.push(v);
      ownBindings(v, tag, name, out);
    });
  }
  return out;
}

test("heating system: number fields keep the backend ranges, keys and fractional values", async () => {
  const p = new panels["heating-system"]();
  Object.assign(p, {
    hass,
    boilerEntity: "climate.boiler",
    bypassEntities: ["switch.b"],
    budgetEnabled: true,
  });
  const events = [];
  p.dispatchEvent = (e) => {
    events.push(e.detail);
    return true;
  };
  const view = p.render();
  assert.equal(ownBindings(view, "<ha-textfield", ".value").length, 0, "no raw text fields");
  const at = (name) => ownBindings(view, "<rs-number-field", name);
  assert.deepEqual(
    at(".min"),
    [0, 0, 5, 1, 1, 0, 0, 0, 0, 1, 0, 0, 0.3, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0],
  );
  assert.deepEqual(
    at(".max"),
    [
      3600, 3600, 50, 20, 20, 100000, 1440, 120, 120, 240, 1440, 10080, 5, 240, 240, 100, 100, 50,
      110, 10, 10, 100000, 100000,
    ],
  );
  assert.deepEqual(
    at(".step"),
    [
      0.1, 0.1, 0.1, 1, 1, 50, 0.1, 0.1, 0.1, 0.1, 1, 15, 0.1, 1, 1, 0.0001, 0.0001, 0.01, 0.1,
      0.01, 0.01, 1, 1,
    ],
  );
  const typed = [
    12.5, 60, 28.5, 2, 3, 2500, 30, 2.5, 3, 5, 240, 90, 1.5, 30, 45, 0.2857, 1.15, 10.69, 92.5, 3.8, 2.4,
    3300, 200,
  ];
  at("@value-changed").forEach((fn, i) => fn({ detail: { value: typed[i] } }));
  assert.deepEqual(
    events.map((e) => e.key),
    [
      "startupDelay",
      "shutdownDelay",
      "bypassTemperature",
      "minDemandRooms",
      "minOpenValves",
      "minRadiatorWatts",
      "maxWaitMinutes",
      "minRunMinutes",
      "minOffMinutes",
      "faultRetryMinutes",
      "boilerAlertMinutes",
      "heatSourceChoiceMinutes",
      "outdoorHysteresis",
      "minSwitchMinutes",
      "powerWaitMinutes",
      "energyPricePerKwh",
      "gasPricePerM3",
      "gasKwhPerM3",
      "boilerEfficiency",
      "copWarm",
      "copCold",
      "maxPower",
      "reserve",
    ],
  );
  assert.deepEqual(
    events.map((e) => e.value),
    typed,
  );
  // what the field itself commits for typed fractions, and an emptied field sends nothing
  const { RsNumberField } = await server.ssrLoadModule("/src/components/shared/rs-number-field.ts");
  const commit = (props, text) => {
    const f = new RsNumberField();
    Object.assign(f, { value: 1 }, props);
    const out = [];
    f.dispatchEvent = (e) => {
      out.push(e.detail.value);
      return true;
    };
    f._onChange({ stopPropagation() {}, target: { value: text } });
    return out;
  };
  assert.deepEqual(commit({ min: 0, max: 100, step: 0.0001 }, "0.2857"), [0.2857]);
  assert.deepEqual(commit({ min: 0, max: 120, step: 0.1 }, "2.5"), [2.5]);
  assert.deepEqual(commit({ min: 0, max: 3600, step: 0.1 }, "12.5"), [12.5]);
  assert.deepEqual(commit({ min: 1, max: 240, step: 0.1 }, ""), []);
});

test("heating system: both boiler menus list labelled options and send their keys", () => {
  const p = new panels["heating-system"]();
  Object.assign(p, { hass, boilerEntity: "climate.boiler", bypassEntities: ["switch.b"] });
  const events = [];
  p.dispatchEvent = (e) => {
    events.push(e.detail);
    return true;
  };
  const view = p.render();
  const options = ownBindings(view, "<ha-select", ".options");
  const values = options.map((o) => o.map((x) => x.value).join(","));
  assert.ok(values.includes("climate,switch"), values.join("|"));
  assert.ok(values.includes("valves,rooms"), values.join("|"));
  for (const o of options) for (const x of o) assert.ok(x.label && x.label !== x.value, x.value);
  for (const fn of ownBindings(view, "<ha-select", "@selected"))
    (fn({ detail: { value: "switch" } }), fn({ detail: { value: "rooms" } }));
  assert.deepEqual(
    events.filter((e) => e.key === "boilerControlType" || e.key === "demandUnit"),
    [
      { key: "boilerControlType", value: "switch" },
      { key: "demandUnit", value: "rooms" },
    ],
  );
});

test("safety preview: boiler state and current reasons are words, not backend codes", async () => {
  const mod = await server.ssrLoadModule("/src/components/settings/rs-settings-preview.ts");
  const p = new mod.RsSettingsPreview();
  p.hass = hass;
  p._result = {
    read_only: true,
    mode: "heating",
    house_available_watts: 1000,
    power_sensor_healthy: true,
    power_sensor_age_seconds: 3,
    boiler_state: "preopening",
    bypass_acknowledged: true,
    boiler_demand_rooms: [],
    rooms: {
      sala: {
        watts: 800,
        source: "learned",
        samples: 2,
        already_running: false,
        would_allow: true,
        reason: "eligible",
        current_decision_reasons: ["mode_idle"],
      },
    },
  };
  const view = p.render();
  const values = ownBindings(view, "<rs-list-row", ".value");
  assert.ok(!values.includes("preopening"), values.join("|"));
  const secondary = ownBindings(view, "<rs-list-row", ".secondary").join("|");
  assert.ok(!secondary.includes("mode_idle"), secondary);
});

test("narrow screens: preview rooms keep wattage and source in the wrapping line, heating pairs stack", async () => {
  const mod = await server.ssrLoadModule("/src/components/settings/rs-settings-preview.ts");
  const p = new mod.RsSettingsPreview();
  p.hass = hass;
  p._result = {
    read_only: true,
    mode: "cooling",
    house_available_watts: null,
    power_sensor_healthy: false,
    power_sensor_age_seconds: null,
    boiler_state: "off",
    bypass_acknowledged: true,
    boiler_demand_rooms: [],
    rooms: {
      sala: {
        watts: 800,
        source: "fallback",
        samples: 0,
        already_running: false,
        would_allow: false,
        reason: "power_budget",
        current_decision_reasons: [],
      },
    },
  };
  const view = p.render();
  const secondary = ownBindings(view, "<rs-list-row", ".secondary");
  assert.ok(
    secondary.some((t) => t.startsWith("800 W · ")),
    secondary.join("|"),
  );
  assert.ok(!ownBindings(view, "<rs-list-row", ".value").some((v) => String(v).includes("800 W")));
  // the room's Home Assistant name, and the long bypass text wraps instead of being cut
  p.hass = { ...hass, areas: { sala: { area_id: "sala", name: "Sala grande" } } };
  const named = p.render();
  assert.ok(ownBindings(named, "<rs-list-row", ".heading").includes("Sala grande"));
  // headroom, meter and boiler keep a value; the bypass text is in the wrapping line
  assert.equal(ownBindings(named, "<rs-list-row", ".value").length, 3);
  const css = panels["heating-system"].styles.cssText;
  assert.match(css, /container-type:\s*inline-size/);
  assert.match(
    css,
    /@container \(max-width: 520px\)\s*\{\s*\.grid\s*\{\s*grid-template-columns: 1fr/,
  );
});

test("running on near the target is off for older groups and can be set", () => {
  const changes = touchEveryPanel()
    .filter((e) => e.key === "compressorGroups")
    .flatMap((e) => e.value);
  assert.ok(changes.some((group) => group.modulate_minutes === 7));
});

test("the outdoor unit's power is set per group and off for older groups", () => {
  const groups = touchEveryPanel()
    .filter((e) => e.key === "compressorGroups")
    .flatMap((e) => e.value);
  assert.ok(groups.some((group) => group.max_power_watts === 7));
});

test("the most heads running together is set per group", () => {
  const groups = touchEveryPanel()
    .filter((e) => e.key === "compressorGroups")
    .flatMap((e) => e.value);
  assert.ok(groups.some((group) => group.max_active_members === 7));
});

test("the stopped-boiler alert loads, defaults to 360, saves 0 and counts as a notice", async () => {
  const load = async (stored) => {
    const s = new Settings();
    s.hass = {
      ...hass,
      callWS: async () => ({ settings: { boiler_entity: "climate.boiler", ...stored } }),
    };
    s._autoSave = () => {};
    await s._loadSettings();
    return s;
  };
  assert.equal((await load({}))._buildPayload().boiler_alert_minutes, 360);
  const s = await load({ boiler_alert_minutes: 90 });
  assert.equal(s._buildPayload().boiler_alert_minutes, 90);
  assert.equal(s._summary("notifications").on, true);
  s._onSettingChanged({ detail: { key: "boilerAlertMinutes", value: 0 } });
  assert.equal(s._buildPayload().boiler_alert_minutes, 0);
  assert.equal(s._summary("notifications").on, false);
});

test("heating system: the support valves and their limits, without bypasses, inactive at wait 0", () => {
  const p = new panels["heating-system"]();
  const trv = (entity_id, boiler_support_max_temp) => ({
    entity_id,
    type: "trv",
    role: "auto",
    boiler_support_max_temp,
  });
  Object.assign(p, {
    hass: {
      ...hass,
      states: { "climate.studio": { state: "heat", attributes: { friendly_name: "Studio" } } },
    },
    boilerEntity: "climate.boiler",
    bypassEntities: ["climate.bagno"],
    rooms: {
      studio: { devices: [trv("climate.studio", 20.5), trv("climate.other")] },
      bagno: { devices: [trv("climate.bagno", 22)] },
      empty: {},
    },
  });
  const line = () => ownBindings(p._renderSupportValves(), "<rs-list-row", ".secondary")[0];
  assert.equal(line(), "Studio: 20.5 °C");
  p.maxWaitMinutes = 0;
  assert.equal(line(), "Studio: 20.5 °C · inactive: maximum wait is\u00a00");
  p.hass = { ...p.hass, config: { unit_system: { temperature: "°F" } } };
  assert.ok(line().startsWith("Studio: 68.9 °F"), line());
  p.rooms = { bagno: p.rooms.bagno };
  assert.equal(line(), undefined, "only a bypass: no row");
});

test("safety preview: support valves show the countdown and every candidate's reason", async () => {
  const mod = await server.ssrLoadModule("/src/components/settings/rs-settings-preview.ts");
  const p = new mod.RsSettingsPreview();
  p.hass = hass;
  const lines = (boiler) =>
    ownBindings(p._renderSupport({ boiler }, "en"), "<rs-list-row", ".secondary");
  assert.deepEqual(lines(undefined), []);
  assert.deepEqual(lines({ wait_reason: null }), [], "older backend");
  assert.deepEqual(
    lines({
      support_open: ["climate.left"],
      support_candidates: { "climate.a": "window_open", "climate.b": "position_unknown" },
      support_in_seconds: 700,
    }),
    [
      "opens in 12\u00a0min",
      "boiler: open confirmed",
      "boiler: window open",
      "boiler: position unknown",
    ],
  );
  const states =
    "ready opening open closing room_off window_open no_temperature too_warm suspended cycling paused unavailable opening_limited position_unknown no_feedback smart_control smart_control_unknown off not_heating";
  for (const state of states.split(" ")) {
    const [, text] = lines({ support_candidates: { "climate.a": state } });
    assert.ok(text.startsWith("boiler: "), `${state}: ${text}`);
  }
});
