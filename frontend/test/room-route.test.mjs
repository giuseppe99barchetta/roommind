import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createServer } from "vite";

let server, Panel, RoomDetail;
before(async () => {
  server = await createServer({ configFile: false, server: { middlewareMode: true, ws: false } });
  ({ RoomMindPanel: Panel } = await server.ssrLoadModule("/src/roommind-panel.ts"));
  ({ RsRoomDetail: RoomDetail } = await server.ssrLoadModule("/src/components/rs-room-detail.ts"));
});
after(async () => {
  await server?.close();
});

function panel(path) {
  const p = new Panel();
  p.hass = { language: "en", areas: { sala: { area_id: "sala", name: "Sala" } }, states: {} };
  const visited = [];
  p._navigate = (to) => visited.push(to);
  p._navigateBack = (to) => visited.push(`back:${to}`);
  p.route = { path };
  p._applyRoute();
  return { p, visited };
}

test("a room section has its own address", () => {
  const { p } = panel("/room/sala/control");
  assert.equal(p._selectedAreaId, "sala");
  assert.equal(p._roomSection, "control");
  assert.equal(panel("/room/sala").p._roomSection, "");
  assert.equal(panel("/room/sala/nonsense").p._roomSection, "");
});

test("back goes from a section to its room, then to the house", () => {
  const { p, visited } = panel("/room/sala/control");
  p._onBackFromDetail();
  assert.deepEqual([p._selectedAreaId, p._roomSection], ["sala", ""]);
  p._onBackFromDetail();
  assert.equal(p._selectedAreaId, null);
  assert.deepEqual(visited, ["back:/room/sala", "back:"]);
});

test("back from the schedule editor returns to the section it was opened from", () => {
  const { p } = panel("/room/sala/control");
  assert.equal(p._sectionOf("sala", "/roommind/room/sala/control"), "control");
  assert.equal(p._sectionOf("sala", "/roommind/room/other/control"), "");
  assert.equal(p._sectionOf("sala", undefined), "");
});

test("changing section neither cancels a pending save nor one in flight", async () => {
  const sent = [];
  let release;
  const detail = new RoomDetail();
  detail.hass = {
    language: "en",
    states: {},
    areas: {},
    callWS: (m) => {
      sent.push(m);
      return new Promise((r) => (release = r));
    },
  };
  detail.area = { area_id: "sala", name: "Sala" };
  detail.config = { area_id: "sala", devices: [], climate_mode: "auto" };
  detail.dispatchEvent = () => true;
  detail._initFromConfig();
  detail._prevAreaId = "sala";
  detail._onModeChanged({ detail: { mode: "heat_only" } });
  detail._flushSave(); // in flight
  detail._onDisplayNameChanged({ detail: { value: "Den" } }); // pending
  detail.section = "control";
  detail.updated(new Map([["section", ""]]));
  release({});
  await new Promise((r) => setTimeout(r, 650));
  release({});
  await detail._saveQueue;
  assert.deepEqual(
    sent.map((m) => [m.climate_mode, m.display_name]),
    [
      ["heat_only", undefined],
      [undefined, "Den"],
    ],
  );
});

test("a room nothing controls opens on its devices page", () => {
  const opened = [];
  const detail = new RoomDetail();
  detail.hass = { language: "en", states: {}, areas: {} };
  detail.area = { area_id: "sala", name: "Sala" };
  detail.config = null;
  detail.dispatchEvent = (e) => (opened.push(e.detail.section), true);
  detail.connectedCallback = () => {};
  detail.updated(new Map());
  assert.deepEqual(opened, ["devices"]);
});

test("leaving a room with a failed save tries once more and says so if it fails", async () => {
  const toasts = [];
  let writes = 0;
  const detail = new RoomDetail();
  detail.hass = {
    language: "en",
    states: {},
    areas: {},
    callWS: async () => {
      writes++;
      throw new Error("offline");
    },
  };
  detail.area = { area_id: "sala", name: "Sala" };
  detail.config = { area_id: "sala", devices: [], climate_mode: "auto" };
  detail._host = { isConnected: true, dispatchEvent: (e) => toasts.push(e.detail.message) };
  detail.dispatchEvent = () => true;
  detail._initFromConfig();
  detail._onModeChanged({ detail: { mode: "heat_only" } });
  detail._flushSave();
  await detail._saveQueue;
  detail.disconnectedCallback();
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(writes, 2);
  assert.deepEqual(toasts, ["Sala: changes not saved (offline)"]);
});
