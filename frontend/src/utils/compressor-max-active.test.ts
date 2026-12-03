import { expect, test } from "vitest";
import { DECISION_KEYS } from "../components/rs-room-insights";
import { localize } from "./localize";

test("max_active has its own text, not the min-off one", () => {
  expect(DECISION_KEYS.compressor_max_active).toBe("insights.decision.compressor_max_active");
  for (const lang of ["en", "it", "de", "fr"]) {
    const maxActive = localize("insights.decision.compressor_max_active", lang);
    expect(maxActive).not.toBe(localize("insights.decision.compressor_min_off", lang));
    expect(localize("hero.compressor_max_active", lang)).not.toBe(
      localize("hero.compressor_protection_min_off", lang),
    );
  }
});
