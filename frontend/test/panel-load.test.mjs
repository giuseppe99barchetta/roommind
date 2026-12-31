import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createServer } from "vite";

let server, Panel;
before(async () => {
  server = await createServer({ configFile: false, server: { middlewareMode: true } });
  ({ RoomMindPanel: Panel } = await server.ssrLoadModule("/src/roommind-panel.ts"));
});
after(async () => {
  await server?.close();
});

const flat = (v) =>
  v == null || typeof v === "function"
    ? ""
    : Array.isArray(v)
      ? v.map(flat).join("")
      : v.strings
        ? v.strings.join("") + v.values.map(flat).join("")
        : String(v);

test("a failed room list shows an error with a retry, never an empty house", async () => {
  let fail = true;
  const panel = new Panel();
  panel.hass = {
    language: "en",
    areas: {},
    states: {},
    callWS: async () => {
      if (fail) throw new Error("boom");
      return { rooms: {} };
    },
  };
  await panel._loadRooms();
  assert.equal(panel._roomsLoaded, false);
  assert.ok(flat(panel._renderTab()).includes("Could not load the rooms."));
  fail = false;
  await panel._loadRooms();
  assert.equal(panel._loadError, false);
  assert.equal(panel._roomsLoaded, true);
  // A later failed refresh keeps the rooms already on screen
  fail = true;
  await panel._loadRooms();
  assert.equal(panel._loadError, false);
});

test("four navigation items; trends covers both old addresses", () => {
  const panel = new Panel();
  panel.hass = { language: "en", areas: {}, states: {} };
  for (const path of ["/statistics", "/analytics", "/analytics/sala"]) {
    panel.route = { path };
    panel._applyRoute();
    const nav = panel._renderNav();
    const items = nav.values.find(Array.isArray);
    assert.equal(items.length, 4);
    assert.equal(items.filter((i) => i.values.includes("page")).length, 1, path);
    assert.ok(flat(panel._renderTab()).includes("rs-segmented"), path);
  }
});
