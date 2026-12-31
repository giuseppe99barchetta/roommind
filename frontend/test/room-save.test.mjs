import assert from "node:assert/strict";
import { readFileSync, writeFileSync, existsSync } from "node:fs";
import { after, before, test } from "node:test";
import { createServer } from "vite";

// What the room page sends to rooms/save. The expected values were recorded from the page before
// it was split into sub-pages; a layout change must not alter them.
let server, RoomDetail;
before(async () => {
  server = await createServer({ configFile: false, server: { middlewareMode: true, ws: false } });
  ({ RsRoomDetail: RoomDetail } = await server.ssrLoadModule("/src/components/rs-room-detail.ts"));
});
after(async () => {
  await server?.close();
});

const CONFIG = {
  area_id: "sala",
  devices: [
    { entity_id: "climate.trv", type: "trv", role: "auto" },
    { entity_id: "climate.ac", type: "ac", role: "auto" },
  ],
  temperature_sensor: "sensor.t",
  climate_mode: "auto",
  schedules: [{ entity_id: "schedule.sala" }],
};

function room(config = CONFIG) {
  const sent = [];
  const detail = new RoomDetail();
  detail.hass = {
    language: "en",
    states: {},
    areas: { sala: { area_id: "sala", name: "Sala" } },
    callWS: async (m) => (sent.push(m), {}),
  };
  detail.area = { area_id: "sala", name: "Sala" };
  detail.config = config;
  detail.dispatchEvent = () => true;
  detail._initFromConfig();
  return { detail, sent };
}

const ev = (detail) => ({ detail, stopPropagation() {} });
const EDITS = {
  control: (d) => d._onClimateControlToggle(ev(false)),
  mode: (d) => d._onModeChanged(ev({ mode: "heat_only" })),
  schedule: (d) => d._onSchedulesChanged(ev({ value: [] })),
  temperatures: (d) => d._onComfortHeatChanged(ev({ value: 25 })),
  comfort: (d) => d._onComfortSettingChanged(ev({ key: "night_mode_enabled", value: true })),
  devices: (d) => d._onDeviceChanged(ev({ devices: [CONFIG.devices[0]] })),
  sensors: (d) => d._onSensorChanged(ev({ key: "window_open_delay", value: 30 })),
  presence: (d) => d._onIgnorePresenceChanged(ev(true)),
  covers: (d) => d._onCoversToggle(ev({ entityId: "cover.sala", checked: true })),
  heatSource: (d) =>
    d._onHeatSourceSettingChanged(ev({ key: "heat_source_orchestration", value: true })),
  area: (d) => d._onOutdoorToggle(ev(true)),
  name: (d) => d._onDisplayNameChanged(ev({ value: "Den" })),
};

test("each edit sends the same payload as before", async () => {
  const got = {};
  for (const [name, edit] of Object.entries(EDITS)) {
    const { detail, sent } = room(structuredClone(CONFIG));
    edit(detail);
    detail._flushSave();
    await detail._saveQueue;
    got[name] = sent;
  }
  const fresh = room(null);
  fresh.detail._onDeviceChanged({ detail: { devices: CONFIG.devices } });
  fresh.detail._flushSave();
  await fresh.detail._saveQueue;
  got.newRoom = fresh.sent;
  const file = new URL("./fixtures/room-save.json", import.meta.url);
  if (!existsSync(file)) writeFileSync(file, JSON.stringify(got, null, 2) + "\n");
  assert.deepEqual(got, JSON.parse(readFileSync(file, "utf8")));
});
