/** The line that says which strategy holds and why the room uses its heat source. */
import type { RoomLiveData } from "../types";
import { localize, type TranslationKey } from "./localize";
import { formatClock } from "./room-state";

// Reasons that say nothing worth showing: no plan, or nothing to heat
const SILENT = new Set(["", "inactive", "target_reached", "delta_t <= 0"]);
// A window block is not a source switch: the switch time would read as when the block began
const UNTIMED = new Set(["window_open", "window_pending"]);

export function heatSourceStatus(
  live: Partial<RoomLiveData> | undefined,
  language: string,
  now = Date.now(),
): string | null {
  const strategy = live?.heat_source_strategy ?? "auto";
  const reason = live?.heat_source_reason ?? "";
  const parts: string[] = [];
  if (strategy !== "auto")
    parts.push(
      `${localize("heat_source.strategy", language)}: ${localize(`heat_source.strategy_${strategy}` as TranslationKey, language)}`,
    );
  const key = `heat_source.reason_${reason}` as TranslationKey;
  const text = SILENT.has(reason) ? key : localize(key, language);
  // Free-text reasons of the legacy routing have no key: nothing is shown for them
  if (text !== key) {
    parts.push(text);
    if (live?.heat_source_changed_at && !UNTIMED.has(reason))
      parts.push(
        localize("heat_source.since", language, {
          time: formatClock(live.heat_source_changed_at, language, now),
        }),
      );
  }
  const evidence = live?.heat_source_response?.evidence;
  if (evidence) parts.push(localize(`heat_source.reason_${evidence}` as TranslationKey, language));
  return parts.length ? parts.join(" · ") : null;
}
