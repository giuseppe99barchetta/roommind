import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createServer } from "vite";

let server, load;
before(async () => {
  globalThis.window ??= { addEventListener() {}, removeEventListener() {} };
  server = await createServer({ configFile: false, server: { middlewareMode: true } });
  load = (path) => server.ssrLoadModule(`/src/${path}`);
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
  return typeof v === "string" || typeof v === "number" ? String(v) : "";
}

test("only the changed vacation settings are saved, a cleared one as null", async () => {
  const { RsSettings } = await load("components/rs-settings.ts");
  const sent = [];
  const s = new RsSettings();
  s.hass = {
    ...hass,
    callWS: async (msg) => {
      sent.push(msg);
      return { settings: { vacation_temp: 16, vacation_cool: 30, vacation_mold_boost: 2 } };
    },
  };
  await s._loadSettings();
  s._autoSave = () => {};
  await s._doSave();
  assert.equal(sent.length, 1); // the load only
  s._onSettingChanged({ detail: { key: "vacationCool", value: null } });
  s._onSettingChanged({ detail: { key: "vacationCoolingEnabled", value: false } });
  await s._doSave();
  assert.deepEqual(sent[1], {
    type: "roommind/settings/save",
    vacation_cool: null,
    vacation_cooling_enabled: false,
  });
});

/** The settings page on a backend that stores what it gets; `fail` makes the next save fail. */
async function pageOn(stored) {
  const { RsSettings } = await load("components/rs-settings.ts");
  const backend = { stored: { ...stored }, saves: [], fail: false };
  const open = async () => {
    const s = new RsSettings();
    s.hass = {
      ...hass,
      callWS: async ({ type, ...values }) => {
        if (type !== "roommind/settings/save") return { settings: { ...backend.stored } };
        if (backend.fail) throw new Error("offline");
        backend.saves.push(values);
        Object.assign(backend.stored, values);
        return {};
      },
    };
    await s._loadSettings();
    s._autoSave = () => {};
    return s;
  };
  const change = async (s, key, value) => {
    s._onSettingChanged({ detail: { key, value } });
    await s._doSave();
  };
  return { backend, open, change };
}

test("the first vacation stores the temperature the page shows", async () => {
  const { backend, open, change } = await pageOn({});
  const s = await open();
  await change(s, "vacationCoolingEnabled", false); // alone it starts nothing
  assert.deepEqual(backend.saves, [{ vacation_cooling_enabled: false }]);
  backend.fail = true;
  await change(s, "vacationActive", true);
  backend.fail = false;
  await s._doSave(); // a failed save does not lose it
  assert.equal(backend.stored.vacation_temp, 15);
  assert.ok(backend.stored.vacation_until > 0);

  const again = await open();
  assert.equal(again._vacationActive, true);
  assert.equal(again._vacationTemp, 15);
  await change(again, "vacationActive", false);
  await change(again, "vacationActive", true);
  assert.deepEqual(
    backend.saves.slice(2).map((v) => Object.keys(v)),
    [["vacation_until"], ["vacation_until"]],
  );
});

test("a stored temperature is not sent again, nor does another change start a vacation", async () => {
  const kept = await pageOn({ vacation_temp: 16 });
  await kept.change(await kept.open(), "vacationActive", true);
  assert.deepEqual(Object.keys(kept.backend.saves[0]), ["vacation_until"]);

  // An end without a temperature: the backend runs no vacation, and an unrelated change must not
  const idle = await pageOn({ vacation_until: 4102444800 });
  await idle.change(await idle.open(), "comfortWeight", 50);
  assert.deepEqual(idle.backend.saves, [{ comfort_weight: 50 }]);
});

test("the vacation page can be prepared while no vacation runs", async () => {
  const { RsSettingsVacation } = await load("components/settings/rs-settings-vacation.ts");
  const p = new RsSettingsVacation();
  p.hass = hass;
  assert.match(flat(p.render()), /Maximum temperature.*Raise|Raise.*Maximum temperature/s);
  assert.match(flat(p.render()), /Needs mold risk detection/);
  assert.doesNotMatch(flat(p.render()), /End date/);
  p.moldEstimate = true;
  p.coolingEnabled = false;
  p.vacationActive = true;
  assert.match(flat(p.render()), /End date/);
  assert.doesNotMatch(flat(p.render()), /Maximum temperature|Needs mold/);
});

test("a room shows and saves its own vacation temperatures", async () => {
  const { RsVacationSection } = await load("components/rs-vacation-section.ts");
  const house = { heat: 16, cool: null, cooling_enabled: true };
  const section = new RsVacationSection();
  section.hass = hass;
  assert.equal(flat(section.render()), ""); // outdoor
  section.house = house;
  assert.match(flat(section.render()), /Temperature of the house/);
  section.vacation = { vacation_heat: 17, vacation_cool: null };
  assert.match(flat(section.render()), /Own temperature/);
  section.editing = true;
  assert.match(flat(section.render()), /Empty: 16\s°C from the settings/);
  assert.match(flat(section.render()), /the room's eco cooling/);
  section.house = { heat: null, cool: 30, cooling_enabled: false };
  assert.match(flat(section.render()), /the house's vacation temperature.*No effect now/s);

  const { RsRoomDetail } = await load("components/rs-room-detail.ts");
  const detail = new RsRoomDetail();
  detail.hass = hass;
  detail.area = hass.areas.sala;
  detail.config = { area_id: "sala", devices: [], vacation_heat: 17 };
  detail._initFromConfig();
  detail._autoSave = () => {};
  const own = ({ vacation_heat, vacation_cool }) => [vacation_heat, vacation_cool];
  assert.deepEqual(own(detail._buildRoomPayload()), [17, null]);
  detail._onVacationChanged({ detail: { vacation_heat: null, vacation_cool: 29 } });
  assert.deepEqual(own(detail._buildRoomPayload()), [null, 29]);
});

test("the room names the raise against mold", async () => {
  const { targetReason } = await load("utils/room-state.ts");
  const ctx = { language: "it", states: {}, vacationActive: true, vacationUntil: null };
  const why = (live, unit = "°C") =>
    targetReason(
      { area_id: "sala", live },
      { active: false },
      {
        ...ctx,
        hass: { language: "it", config: { unit_system: { temperature: unit } } },
      },
    );
  assert.equal(why({ vacation_mold_boost: 2 }).label, "Vacanza");
  assert.match(why({ vacation_mold_boost: 2 }).detail, /^\+2\s°C contro la muffa · /);
  assert.match(why({ vacation_mold_boost: 1.5 }, "°F").detail, /^\+2,7\s°F/);
  assert.doesNotMatch(why({ vacation_mold_boost: 0 }).detail, /muffa/);
});

test("every language has the vacation texts", async () => {
  const { readFileSync } = await import("node:fs");
  const keys = (l) =>
    Object.keys(JSON.parse(readFileSync(new URL(`../src/locales/${l}.json`, import.meta.url))))
      .filter((k) => k.includes("vacation"))
      .sort();
  for (const l of ["it", "de", "fr"]) assert.deepEqual(keys(l), keys("en"), l);
});
