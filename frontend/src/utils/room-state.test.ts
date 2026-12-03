import { describe, expect, test } from "vitest";
import type { RoomConfig, RoomLiveData } from "../types";
import { hintText, roomHints, type RoomHintContext } from "./room-state";

const ctx: RoomHintContext = {
  climateControlActive: true,
  controlMode: "mpc",
  language: "de",
  displayDelta: (d) => d,
  formatTemp: (c) => c.toFixed(1).replace(".", ","),
  unit: "°C",
  now: new Date(2026, 10, 12, 5, 0).getTime(),
};

function room(live: Partial<RoomLiveData>): RoomConfig {
  return {
    temperature_sensor: "sensor.t",
    live: { mode: "idle", mpc_active: true, mold_risk_level: "ok", ...live } as RoomLiveData,
  } as RoomConfig;
}

const sixAm = new Date(2026, 10, 12, 6, 0).getTime() / 1000;

describe("roomHints pre-heat", () => {
  test("names the target and the start while the room heats ahead", () => {
    const hints = roomHints(
      room({ mode: "heating", preheat: { mode: "heating", target: 21.5, at: sixAm } }),
      "controlled",
      ctx,
    );
    const hint = hints.find((h) => h.id === "preheat");
    expect(hint).toBeDefined();
    expect(hintText(hint!, "de")).toBe("Heizt vor auf 21,5 °C ab 06:00");
  });

  test("pre-cooling has its own text", () => {
    const hints = roomHints(
      room({ mode: "cooling", preheat: { mode: "cooling", target: 24, at: sixAm } }),
      "controlled",
      ctx,
    );
    expect(hintText(hints.find((h) => h.id === "preheat")!, "en")).toBe(
      "Cooling ahead for 24,0 °C from 06:00",
    );
  });

  test("no hint without a pre-heat or once the room stopped", () => {
    expect(roomHints(room({ mode: "heating" }), "controlled", ctx).map((h) => h.id)).not.toContain(
      "preheat",
    );
    const stale = room({ mode: "idle", preheat: { mode: "heating", target: 21.5, at: sixAm } });
    expect(roomHints(stale, "controlled", ctx).map((h) => h.id)).not.toContain("preheat");
  });
});

describe("roomHints setback (#509)", () => {
  const ids = (r: RoomConfig) => roomHints(r, "controlled", ctx).map((h) => h.id);
  const setbackText = (r: RoomConfig) =>
    hintText(roomHints(r, "controlled", ctx).find((h) => h.id === "setback")!, "de");

  test("counts down to the earliest switch-off", () => {
    const until = Date.now() / 1000 + 25 * 60;
    expect(setbackText(room({ setback: { devices: ["climate.ac"], until } }))).toBe(
      "Absenkung, aus in 25\u00a0min ohne Bedarf",
    );
  });

  test("without a time, or once it passed, the device just stays on", () => {
    expect(setbackText(room({ setback: { devices: ["climate.ac"], until: null } }))).toBe(
      "Absenkung, bleibt an",
    );
    const past = Date.now() / 1000 - 60;
    expect(setbackText(room({ setback: { devices: ["climate.ac"], until: past } }))).toBe(
      "Absenkung, bleibt an",
    );
  });

  test("does not push the more important hints out of the tile's first place", () => {
    const r = room({
      setback: { devices: ["climate.ac"], until: null },
      compressor_protection_until: Date.now() / 1000 + 600,
      compressor_protection_reason: "min_off",
      occupancy_vacant: true,
      mold_prevention_active: true,
    });
    expect(ids(r)).toEqual(["compressor", "room_vacant", "mold_prevention", "setback"]);
  });

  test("no hint without a held device or while the room runs", () => {
    expect(ids(room({ setback: null }))).not.toContain("setback");
    expect(ids(room({ setback: { devices: [], until: null } }))).not.toContain("setback");
    expect(
      ids(room({ mode: "heating", setback: { devices: ["climate.ac"], until: null } })),
    ).not.toContain("setback");
  });
});

describe("roomHints air quality (#267)", () => {
  test("names the CO2 reading and comes right after the mold risk", () => {
    const hints = roomHints(
      room({
        mold_risk_level: "warning",
        window_open: true,
        co2: 1349.6,
        air_quality_bad: true,
        air_quality_reason: "co2",
      }),
      "controlled",
      ctx,
    );
    expect(hints.map((h) => h.id).slice(0, 3)).toEqual(["mold_risk", "air_quality", "window_open"]);
    expect(hintText(hints[1], "de")).toBe("CO₂ 1.350 ppm, bitte lüften");
  });

  test("says when RoomMind ventilates, and VOC has no figure", () => {
    const venting = roomHints(
      room({
        co2: 1100,
        air_quality_bad: true,
        air_quality_reason: "co2",
        air_ventilation_active: true,
      }),
      "controlled",
      ctx,
    );
    expect(hintText(venting[0], "de")).toBe("CO₂ 1.100 ppm, Lüftung läuft");
    const voc = roomHints(
      room({ voc: 300, air_quality_bad: true, air_quality_reason: "voc" }),
      "sensor",
      ctx,
    );
    expect(voc.map((h) => h.id)).toEqual(["air_quality"]);
    expect(hintText(voc[0], "de")).toBe("Luft belastet, bitte lüften");
  });

  test("no hint while the air is good", () => {
    const hints = roomHints(room({ co2: 900, air_quality_bad: false }), "controlled", ctx);
    expect(hints.map((h) => h.id)).not.toContain("air_quality");
  });
});

describe("roomHints fork extras (comfort score, insights)", () => {
  test("a fair or poor comfort score and comfort insights show up", () => {
    const r = room({
      comfort_score: { score: 42, label: "poor", factors: {}, breakdown: {} },
      anomalies: [{ type: "slow_heating", message: "x" }],
    });
    const ids = (c: RoomConfig) => roomHints(c, "controlled", ctx).map((h) => h.id);
    expect(ids(r)).toEqual(expect.arrayContaining(["comfort", "issues"]));
    for (const label of ["excellent", "good"] as const) {
      const shown = roomHints(
        room({ comfort_score: { score: 90, label, factors: {}, breakdown: {} } }),
        "controlled",
        ctx,
      );
      expect(shown.find((h) => h.id === "comfort")?.severity).toBe("info");
    }
  });

  test("a score on limited data says so, a reliable one does not", () => {
    const hint = (level: "good" | "limited" | "poor") =>
      roomHints(
        room({
          comfort_score: {
            score: 95,
            label: "excellent",
            factors: {},
            breakdown: {},
            data_quality: { level, reasons: [] },
          },
        }),
        "controlled",
        ctx,
      ).find((h) => h.id === "comfort")?.key;
    expect(hint("good")).toBe("card.comfort_score");
    expect(hint("limited")).toBe("card.comfort_score_limited");
    expect(hint("poor")).toBe("card.comfort_score_limited");
  });

  test("air quality uses the fork's ventilation flag", () => {
    const hints = roomHints(
      room({ air_quality_bad: true, air_quality_reason: "voc", air_ventilation_active: true }),
      "controlled",
      ctx,
    );
    expect(hints.find((h) => h.id === "air_quality")?.key).toBe("card.hint.air_venting");
  });
});

describe("roomHints mold without a reliable estimate", () => {
  const hints = (r: RoomConfig) => roomHints(r, "controlled", ctx);

  test("says why prevention waits, but not while it runs", () => {
    const waiting = hints(room({ mold_prevention_reason: "estimate_unreliable" }));
    expect(waiting.map((h) => h.id)).toContain("mold_estimate_unreliable");
    const running = hints(
      room({ mold_prevention_active: true, mold_prevention_reason: "estimate_unreliable" }),
    );
    expect(running.map((h) => h.id)).not.toContain("mold_estimate_unreliable");
  });

  test("a persistent humidity problem names the hours", () => {
    const hint = hints(room({ humidity_problem: "persistent", mold_exposure_hours_7d: 31.4 })).find(
      (h) => h.id === "humidity_problem",
    );
    expect(hint?.params).toEqual({ hours: "31" });
    expect(hints(room({})).map((h) => h.id)).not.toContain("humidity_problem");
  });
});
