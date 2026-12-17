import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createServer } from "vite";

let server, load, pets;
before(async () => {
  globalThis.window ??= { addEventListener() {}, removeEventListener() {} };
  server = await createServer({ configFile: false, server: { middlewareMode: true } });
  load = (path) => server.ssrLoadModule(`/src/${path}`);
  pets = await load("utils/pet-settings.ts");
});
after(async () => {
  await server?.close();
});

const hass = {
  language: "en",
  areas: { sala: { area_id: "sala", name: "Sala" } },
  states: {},
  entities: {},
  devices: {},
  config: { unit_system: { temperature: "°C" } },
  callWS: async () => ({}),
};

/** Everything a template shows: its strings and text values. */
function flat(v) {
  if (Array.isArray(v)) return v.map(flat).join(" ");
  if (v && typeof v === "object" && v.strings)
    return v.strings.map((s, i) => s + flat(v.values[i] ?? "")).join("");
  if (v && typeof v === "object" && v.label) return v.label; // option of a segmented choice
  return typeof v === "string" || typeof v === "number" ? String(v) : "";
}

async function settingsWith(stored) {
  const { RsSettings } = await load("components/rs-settings.ts");
  const sent = [];
  const s = new RsSettings();
  s.hass = {
    ...hass,
    callWS: async (msg) => {
      sent.push(msg);
      return msg.type === "roommind/settings/get" ? { settings: stored } : {};
    },
  };
  await s._loadSettings();
  s._autoSave = () => {};
  return { s, saves: () => sent.filter((m) => m.type === "roommind/settings/save") };
}

test("loading and saving without a change sends nothing about the pets", async () => {
  const { s, saves } = await settingsWith({ presence_enabled: true });
  await s._doSave();
  assert.deepEqual(saves(), []);
});

test("only the changed pet settings are saved", async () => {
  const { RsSettingsPets } = await load("components/settings/rs-settings-pets.ts");
  const { s, saves } = await settingsWith({ pet_comfort_enabled: true, pet_comfort_heat: 18.5 });
  const panel = new RsSettingsPets();
  panel.hass = hass;
  panel.pets = s._pets;
  panel.dispatchEvent = (e) => s._onSettingChanged(e);
  panel._set("pet_comfort_heat", 19);
  panel._set("pet_comfort_cool", 27); // before the next render: must keep the first one
  await s._doSave();
  assert.deepEqual(saves(), [
    { type: "roommind/settings/save", pet_comfort_heat: 19, pet_comfort_cool: 27 },
  ]);
});

test("the settings show the details only once the mode is on, per detection kind", async () => {
  const { RsSettingsPets } = await load("components/settings/rs-settings-pets.ts");
  const text = (over, ready = true) => {
    const p = new RsSettingsPets();
    p.hass = hass;
    p.presenceReady = ready;
    p.pets = { ...pets.PET_DEFAULTS, ...over };
    return flat(p.render());
  };
  assert.ok(!text({}).includes("Heat to"));
  const on = { pet_comfort_enabled: true };
  assert.ok(text(on).includes("Heat to"));
  assert.ok(!text(on).includes("Presence is off"));
  assert.ok(text(on, false).includes("Presence is off"));
  assert.ok(text({ ...on, pet_presence_mode: "manual" }).includes("Pets are home now"));
  const entity = { entity_id: "binary_sensor.cat", states: ["on", "nap"] };
  const entities = text({
    ...on,
    pet_presence_mode: "entities",
    pet_presence_entities: [entity],
  });
  assert.ok(entities.includes("on, nap"));
  assert.ok(entities.includes("Assume it is home"));
  for (const key of entities.match(/pets\.\w+/g) ?? []) assert.fail(`untranslated ${key}`);
});

test("a room shows its part only with the mode on, and saves its own values", async () => {
  const { RsPetSection } = await load("components/rs-pet-section.ts");
  const house = { enabled: true, heat: 18, cool: null, night_heat: null, night_behavior: "keep" };
  const section = new RsPetSection();
  section.hass = hass;
  assert.equal(flat(section.render()), "");
  section.house = { ...house, enabled: false };
  assert.equal(flat(section.render()), "");
  section.house = house;
  assert.match(flat(section.render()), /Temperature of the house/);
  section.pets = { ...pets.ROOM_PET_DEFAULTS, pet_comfort_heat: 19, pet_priority: true };
  assert.match(flat(section.render()), /Own temperature · Priority/);
  section.editing = true;
  assert.match(flat(section.render()), /Empty: 18\s°C from the settings/);

  const { RsRoomDetail } = await load("components/rs-room-detail.ts");
  const detail = new RsRoomDetail();
  detail.hass = hass;
  detail.area = hass.areas.sala;
  detail.config = { area_id: "sala", devices: [], pet_comfort_heat: 19 };
  detail._initFromConfig();
  detail._autoSave = () => {};
  assert.equal(detail._buildRoomPayload().pet_comfort_heat, 19);
  detail._onPetsChanged({ detail: { ...detail._pets, pet_priority: true } });
  const payload = detail._buildRoomPayload();
  assert.deepEqual(
    [payload.pet_comfort_enabled, payload.pet_comfort_heat, payload.pet_priority],
    [true, 19, true],
  );
});

test("the dashboard says who is at home", async () => {
  const { RsDashboard } = await load("components/dashboard/rs-dashboard.ts");
  const base = {
    mode: "home",
    people: "away",
    pets: true,
    pets_uncertain: false,
    activation_at: null,
    next_mode: "pets_only",
    vacation: false,
    pet_active: false,
  };
  const pills = (occupancy, anyoneHome = false) => {
    const d = new RsDashboard();
    d.hass = hass;
    d.summary = { presenceEnabled: true, anyoneHome, vacationActive: false, occupancy };
    return flat(d._renderPills([]));
  };
  assert.match(pills(null), /Everyone away/);
  assert.equal(pills(null, true), "");
  assert.equal(pills({ ...base, people: "home" }), "");
  assert.match(pills({ ...base, mode: "pets_only" }), /Only pets home/);
  assert.match(pills({ ...base, mode: "pets_only", pets_uncertain: true }), /Pets assumed home/);
  assert.match(pills({ ...base, mode: "away" }), /Everyone away/);
  assert.match(pills({ ...base, mode: "unknown", people: "unknown" }), /Presence unknown/);
  const soon = { ...base, activation_at: Date.now() / 1000 + 12 * 60 };
  assert.match(pills(soon), /pet mode in 1[12]\smin/);
  assert.match(pills({ ...soon, next_mode: "away" }), /away mode in 1[12]\smin/);
});

test("a room names the pets as the reason, also on vacation, but not over an override", async () => {
  const { targetReason, roomHints } = await load("utils/room-state.ts");
  const config = {
    area_id: "sala",
    temperature_sensor: "sensor.t",
    live: { target_reason: "pets_only", presence_away: true, heat_target: 18, cool_target: 27 },
  };
  const ctx = { language: "en", states: {}, vacationActive: true, vacationUntil: null };
  const none = { active: false, type: null, until: null };
  assert.equal(targetReason(config, none, ctx).icon, "mdi:paw");
  const boost = { active: true, type: "boost", until: null };
  assert.notEqual(targetReason(config, boost, ctx).icon, "mdi:paw");
  const ids = roomHints(config, "controlled", {
    climateControlActive: true,
    controlMode: "mpc",
    language: "en",
    displayDelta: (d) => d,
    formatTemp: String,
    unit: "°C",
  }).map((h) => h.id);
  assert.ok(ids.includes("pets_only"));
  assert.ok(!ids.includes("presence_away"));
});

test("the analytics tile shows measured figures only", async () => {
  const { RsAnalyticsSummary } = await load("components/analytics/rs-analytics-summary.ts");
  const s = new RsAnalyticsSummary();
  s.hass = hass;
  s.rangeStart = 0;
  s.rangeEnd = 3_600_000;
  const occupancy = {
    hours: { home: 10, pets_only: 5, away: 2 },
    heating_hours: 1.5,
    cooling_hours: 0,
    below_hours: 0,
    above_hours: 0,
    temp_min: 17.8,
    temp_max: 19.2,
    ac_energy_kwh: null,
  };
  const text = flat(s._petTile(occupancy));
  assert.match(text, /17\.8–19\.2\s°C/);
  assert.match(text, /heated/);
  assert.match(text, /house empty/);
  assert.doesNotMatch(text, /kWh|cooled|too cold/);
  assert.match(flat(s._petTile({ ...occupancy, ac_energy_kwh: 0.4 })), /AC 0\.4\skWh/);
});

test("a group of people is read like the backend reads it", async () => {
  const { RsPresenceSection } = await load("components/rs-presence-section.ts");
  const section = new RsPresenceSection();
  section.hass = { ...hass, states: { "group.all": { state: "home", attributes: {} } } };
  assert.equal(section._state("group.all").home, true);
});

test("every language has the pet texts", async () => {
  const { readFileSync } = await import("node:fs");
  const keys = (l) =>
    Object.keys(JSON.parse(readFileSync(new URL(`../src/locales/${l}.json`, import.meta.url))))
      .filter((k) => k.includes("pets"))
      .sort();
  for (const l of ["it", "de", "fr"]) assert.deepEqual(keys(l), keys("en"), l);
});
