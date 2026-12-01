import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createServer } from "vite";

let server, Page, Bars, Timeline, Panel;
before(async () => {
  globalThis.window ??= { addEventListener() {}, removeEventListener() {} };
  globalThis.matchMedia ??= () => ({
    matches: false,
    addEventListener() {},
    removeEventListener() {},
  });
  server = await createServer({ configFile: false, server: { middlewareMode: true } });
  ({ RsStatistics: Page } = await server.ssrLoadModule("/src/components/rs-statistics.ts"));
  ({ RsDayBars: Bars } = await server.ssrLoadModule(
    "/src/components/statistics/rs-day-bars.ts",
  ));
  ({ RsRunTimeline: Timeline } = await server.ssrLoadModule(
    "/src/components/statistics/rs-run-timeline.ts",
  ));
  ({ RoomMindPanel: Panel } = await server.ssrLoadModule("/src/roommind-panel.ts"));
});
after(async () => {
  await server?.close();
});

const T0 = Date.UTC(2026, 11, 1, 23) / 1000; // midnight in Rome
const summary = {
  observed_hours: 160,
  blocks: 20,
  blocks_per_day: 3.1,
  median_minutes: 21,
  timed_blocks: 19,
  short_blocks: 8,
  median_pause: 18,
  pauses: 18,
  short_pauses: 10,
  single_share: 82,
  overlap_share: 12,
  run_hours: 9,
  kwh: 12.5,
  kwh_per_degree_day: 0.42,
  energy_days: 5,
  cost: 3.1,
};
const system = {
  observed_hours: 160,
  switches: 4,
  boiler_starts: 2,
  boiler_hours: 1.5,
  wait_hours: { power: 2, min_off: 1, start_margin: 0 },
  outdoor: 4.5,
  degree_days: 90,
  shortfall: 0.2,
  rooms: { sala: { below_share: 5, shortfall: 0.2 } },
};
const report = (extra = {}) => ({
  since: "2026-11-25",
  days: 7,
  boiler_entity: "climate.boiler",
  outdoor_check: { suspect: false, suspicious: 0, total: 0, entity_id: "sensor.out" },
  costs: {
    boiler_cost: 0.125,
    ac_cost: 0.0833,
    cop: 3,
    break_even_cop: 2,
    break_even_outdoor: -3,
    outdoor: 2,
    cheaper: "ac",
    missing: [],
  },
  groups: [
    {
      id: "g",
      name: "Outdoor unit",
      members: ["climate.a", "climate.b"],
      current: summary,
      previous: { ...summary, blocks_per_day: 6.2 },
      days: [
        { ...summary, date: "2026-12-01", blocks: 4 },
        { ...summary, date: "2026-12-02", blocks: 1 },
      ],
    },
  ],
  system: {
    current: system,
    previous: { ...system, switches: 9 },
    days: [
      { ...system, date: "2026-12-01" },
      { ...system, date: "2026-12-02" },
    ],
  },
  timeline: {
    date: "2026-12-02",
    start: T0,
    end: T0 + 86400,
    runs: [
      ["climate.a", T0 + 3600, T0 + 4500],
      ["climate.boiler", T0 + 7200, T0 + 9000],
    ],
    gaps: [[T0 + 20000, T0 + 24000]],
  },
  changes: [{ ts: T0, key: "group:g|min_off_minutes", old: 5, new: 20 }],
  ...extra,
});

const hass = (callWS = async () => report()) => ({
  language: "en",
  locale: {},
  areas: { sala: { area_id: "sala", name: "Living room" } },
  states: {
    "climate.a": { attributes: { friendly_name: "Living room AC" } },
    "climate.boiler": { attributes: { friendly_name: "Boiler" } },
    "sensor.out": { attributes: { friendly_name: "Terrace" } },
  },
  config: { unit_system: { temperature: "°C" }, time_zone: "Europe/Rome" },
  callWS,
});

/** All text, attribute values and property values of a template. */
function flat(value, out = []) {
  if (Array.isArray(value)) value.forEach((v) => flat(v, out));
  else if (value?.strings && value?.values) {
    value.strings.forEach((s, i) => {
      out.push(s);
      if (i < value.values.length) flat(value.values[i], out);
    });
  } else if (value != null && typeof value !== "function" && typeof value !== "symbol")
    out.push(typeof value === "object" ? JSON.stringify(value) : String(value));
  return out;
}
const text = (view) => flat(view).join(" ").replaceAll("\u00a0", " ");

async function page(callWS) {
  const p = new Page();
  p.requestUpdate = () => {};
  p.hass = hass(callWS);
  await p._load();
  return p;
}

test("the page shows the figures with the period before", async () => {
  const out = text((await page()).render());
  for (const part of ["3.1", "6.2", "21 min", "0.42", "8 of 19", "82%", "Living room"])
    assert.ok(out.includes(part), part);
});

test("the request carries the period and the day", async () => {
  const sent = [];
  const p = await page(async (msg) => (sent.push(msg), report()));
  assert.deepEqual(sent[0], { type: "roommind/statistics/get", days: 7 });
  p._days = 30;
  p._day = "2026-11-30";
  await p._load();
  assert.deepEqual(sent[1], {
    type: "roommind/statistics/get",
    days: 30,
    timeline_day: "2026-11-30",
  });
});

test("a late answer to an older request is ignored", async () => {
  const answers = [];
  const p = new Page();
  p.requestUpdate = () => {};
  p.hass = hass(() => new Promise((resolve) => answers.push(resolve)));
  const first = p._load();
  const second = p._load();
  answers[1](report({ days: 30 }));
  await second;
  answers[0](report({ days: 7 }));
  await first;
  assert.equal(p._data.days, 30);
});

test("a failed refresh keeps the figures and says so", async () => {
  let fail = false;
  const p = await page(async () => {
    if (fail) throw new Error("down");
    return report();
  });
  fail = true;
  const debug = console.debug;
  console.debug = () => {};
  await p._load();
  console.debug = debug;
  const out = text(p.render());
  assert.ok(out.includes('role="alert"'));
  assert.ok(out.includes("3.1"));
});

test("without data the page explains what it waits for", async () => {
  const empty = {
    ...summary,
    blocks: 0,
    blocks_per_day: null,
    median_minutes: null,
    median_pause: null,
    kwh: null,
    kwh_per_degree_day: null,
    cost: null,
  };
  const base = report();
  const p = await page(async () =>
    report({
      since: null,
      groups: [{ ...base.groups[0], current: empty, previous: null }],
      system: { ...base.system, previous: null },
    }),
  );
  const out = text(p.render());
  assert.ok(out.includes("No data yet"));
  assert.ok(!out.includes("NaN") && !out.includes("null"));
});

test("without any AC only the home figures are shown", async () => {
  const p = await page(async () => report({ groups: [] }));
  const out = text(p.render());
  assert.ok(!out.includes("Blocks per day"));
  assert.ok(out.includes("Source changes"));
});

test("without a boiler its figures are left out", async () => {
  const none = { ...system, boiler_starts: null, boiler_hours: null };
  const p = await page(async () =>
    report({ boiler_entity: "", system: { current: none, previous: none, days: [none, none] } }),
  );
  assert.ok(!text(p.render()).includes("Boiler on"));
});

test("a suspected outdoor sensor is named with its evidence", async () => {
  const p = await page(async () =>
    report({
      outdoor_check: { suspect: true, suspicious: 4, total: 7, entity_id: "sensor.out" },
    }),
  );
  const out = text(p.render());
  assert.ok(out.includes("Terrace") && out.includes("4 of 7"));
  assert.ok(!text((await page()).render()).includes("4 of 7"));
});

test("changed settings are listed", async () => {
  const out = text((await page()).render());
  assert.ok(out.includes("Outdoor unit: Minimum off time"));
});

test("days can be picked only from the first day with data to today", async () => {
  const p = await page();
  p._load = async () => {};
  p._moveDay(1);
  assert.equal(p._day, null, "today is the last day");
  p._moveDay(-1);
  assert.equal(p._day, "2026-12-01");
  p._moveDay(1);
  assert.equal(p._day, null, "back to today, which keeps updating");
  p._data = report({ timeline: { ...report().timeline, date: "2026-11-25" } });
  p._day = "2026-11-25";
  p._moveDay(-1);
  assert.equal(p._day, "2026-11-25");
});

test("day bars: missing days stay empty, today is marked, arrows and clicks pick a day", () => {
  const b = new Bars();
  Object.assign(b, {
    hass: hass(),
    label: "Blocks",
    today: "2026-12-02",
    format: (v) => `${v} x`,
    days: [
      { date: "2026-11-30", value: null },
      { date: "2026-12-01", value: 4, note: "Setting changed" },
      { date: "2026-12-02", value: 1 },
    ],
  });
  let out = text(b.render());
  assert.ok(out.includes("1 x"), "the last day with a value is read out first");
  assert.ok(out.includes("today"));
  let prevented = 0;
  const key = (k) => b._onKey({ key: k, preventDefault: () => prevented++ });
  key("ArrowLeft");
  out = text(b.render());
  assert.ok(out.includes("4 x") && out.includes("Setting changed"));
  key("ArrowLeft");
  assert.ok(text(b.render()).includes("No data"));
  key("ArrowLeft");
  assert.equal(b._index, 0);
  assert.equal(prevented, 3);
  const picked = [];
  b.dispatchEvent = (e) => picked.push(e.detail.date);
  key("Enter");
  b._pick(1);
  assert.deepEqual(picked, ["2026-11-30", "2026-12-01"]);
});

test("timeline: one row per device, positions follow the day, keys step through the runs", () => {
  const t = new Timeline();
  Object.assign(t, {
    hass: hass(),
    timeline: report().timeline,
    units: ["climate.a", "climate.b", "climate.boiler"],
  });
  let out = text(t.render());
  for (const name of ["Living room AC", "climate.b", "Boiler"]) assert.ok(out.includes(name), name);
  assert.equal(t._position(T0 + 43200), 50);
  t._onKey({ key: "ArrowRight", preventDefault() {} });
  out = text(t.render());
  assert.ok(out.includes("01:00") && out.includes("01:15") && out.includes("15"));
  t._onKey({ key: "ArrowRight", preventDefault() {} });
  t._onKey({ key: "ArrowRight", preventDefault() {} });
  assert.equal(t._index, 1, "stops at the last run");
});

test("the panel has a statistics tab with its own address", () => {
  const p = new Panel();
  p.requestUpdate = () => {};
  p.route = { path: "/statistics" };
  p._applyRoute();
  assert.equal(p._activeTab, "statistics");
  p.hass = hass();
  assert.ok(text(p._renderTab()).includes("rs-statistics"));
});

test("the costs of both sources are compared, as an estimate only", async () => {
  const out = text((await page()).render());
  for (const part of ["0.125", "0.083", "-3", "The ACs are estimated to be cheaper now", "never"])
    assert.ok(out.includes(part), part);
});

test("missing cost values are named instead of guessed", async () => {
  const costs = {
    boiler_cost: null,
    ac_cost: null,
    cop: null,
    break_even_cop: null,
    break_even_outdoor: null,
    outdoor: 2,
    cheaper: null,
    missing: ["gas_price_per_m3", "heat_pump_cop_cold"],
  };
  const out = text((await page(async () => report({ costs }))).render());
  assert.ok(out.includes("Gas price (€/m³)") && out.includes("COP at -7 °C"));
  assert.ok(!out.includes("cheaper now"));
});

test("too cold for the set COP: no source is called cheaper", async () => {
  const costs = { ...report().costs, ac_cost: null, cop: null, cheaper: null, outdoor: -10 };
  const out = text((await page(async () => report({ costs }))).render());
  assert.ok(out.includes("No comparison for the current outdoor temperature"));
});
