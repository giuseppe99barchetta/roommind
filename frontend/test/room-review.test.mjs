import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createServer } from "vite";

let server, RoomDetail, Covers, Override;
before(async () => {
  server = await createServer({ configFile: false, server: { middlewareMode: true, ws: false } });
  ({ RsRoomDetail: RoomDetail } = await server.ssrLoadModule("/src/components/rs-room-detail.ts"));
  ({ RsCoverSection: Covers } = await server.ssrLoadModule("/src/components/rs-covers-section.ts"));
  ({ RsOverrideSection: Override } = await server.ssrLoadModule(
    "/src/components/rs-override-section.ts",
  ));
});
after(async () => {
  await server?.close();
});

const flat = (v) =>
  v == null || typeof v === "function" || typeof v === "symbol"
    ? ""
    : Array.isArray(v)
      ? v.map(flat).join("")
      : v.strings
        ? v.strings.reduce(
            (out, s, i) => out + s + (i < v.values.length ? flat(v.values[i]) : ""),
            "",
          )
        : String(v);

const hass = {
  language: "en",
  states: { "cover.a": { state: "open", attributes: { current_position: 40 } } },
  entities: {},
  devices: {},
  areas: { a: { area_id: "a", name: "Lounge" }, b: { area_id: "b", name: "Kitchen" } },
  config: { unit_system: { temperature: "°C" } },
  callWS: async () => ({}),
};

test("the covers page keeps the paused warning, the resume button and the status", () => {
  const s = new Covers();
  Object.assign(s, {
    hass,
    area: hass.areas.a,
    editing: true,
    selectedCovers: new Set(["cover.a"]),
    autoEnabled: true,
    autoPaused: true,
    overrideUntil: Date.now() / 1000 + 3600,
  });
  let out = flat(s.render());
  assert.ok(out.includes("Auto control paused until"), out);
  assert.ok(out.includes("Resume"), out);
  s.autoPaused = false;
  s.forcedReason = "night_close";
  out = flat(s.render());
  assert.ok(!out.includes("paused until"));
  assert.ok(out.includes("Night closing"), out);
});

test("the room hands the covers page why the covers are where they are", () => {
  const detail = new RoomDetail();
  detail.hass = hass;
  detail.area = hass.areas.a;
  detail.config = { area_id: "a", covers: ["cover.a"], live: { cover_reason: "window_hold" } };
  detail._initFromConfig();
  const t = detail._renderSection("covers");
  const find = (v) => {
    if (!v?.strings) return Array.isArray(v) ? v.map(find).find((x) => x !== undefined) : undefined;
    const i = v.strings.findIndex((s) => s.trimEnd().endsWith(".coverReason="));
    return i >= 0 ? v.values[i] : find(v.values);
  };
  assert.equal(find(t), "window_hold");
});

for (const moment of ["before the debounce", "while the save is out", "after it failed"]) {
  test(`changing room ${moment} retries and names the room left behind`, async () => {
    const sent = [];
    const toasts = [];
    const detail = new RoomDetail();
    detail.hass = {
      ...hass,
      callWS: async (m) => {
        sent.push(m.area_id);
        throw new Error("offline");
      },
    };
    detail.area = hass.areas.a;
    detail.config = { area_id: "a", devices: [], climate_mode: "auto" };
    detail._host = { isConnected: true, dispatchEvent: (e) => toasts.push(e.detail.message) };
    detail.dispatchEvent = () => true;
    detail.updated(new Map());
    detail._onModeChanged({ detail: { mode: "heat_only" } });
    if (moment !== "before the debounce") detail._flushSave();
    if (moment === "after it failed") await detail._saveQueue;
    detail.area = hass.areas.b;
    detail.config = { area_id: "b", devices: [], climate_mode: "auto" };
    detail.updated(new Map([["config", null]]));
    await new Promise((r) => setTimeout(r, 30));
    assert.deepEqual(sent, moment === "before the debounce" ? ["a"] : ["a", "a"]);
    assert.deepEqual(toasts, ["Lounge: changes not saved (offline)"]);
    assert.equal(detail._error, "");
  });
}

test("an outdoor area with no devices opens as the room, not as its devices", () => {
  const opened = [];
  const detail = new RoomDetail();
  detail.hass = hass;
  detail.area = hass.areas.a;
  detail.config = { area_id: "a", is_outdoor: true, devices: [] };
  detail.dispatchEvent = (e) => (opened.push(e.type), true);
  detail.updated(new Map());
  assert.deepEqual(opened, []);
});

test("an override ending on another day says which day", () => {
  const s = new Override();
  s.hass = hass;
  s.language = "en";
  const until = Date.now() / 1000 + 3 * 86400;
  const day = new Intl.DateTimeFormat("en", { weekday: "short" }).format(new Date(until * 1000));
  const out = flat(s._renderRunning({ active: true, type: "custom", until }));
  assert.ok(out.includes(day), out);
});
