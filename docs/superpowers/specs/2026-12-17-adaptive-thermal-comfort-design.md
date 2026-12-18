# Adaptive Thermal Comfort: design

## Why

On 2026-12-17 the rooms felt colder than on 2026-12-16 although the air was slightly warmer
inside (19.05 vs 18.84 °C) and clearly warmer outside (9.49 vs 7.06 °C). The sky went from 12 %
to 100 % cloud cover. RoomMind scored the rooms 98-100 %: it only compares air temperature with
the target. The feature raises the *wanted* air temperature a little while the room misses the
sun it would normally get, and says so.

Any estimate driven by outdoor temperature rates the 17th as *less* cold than the 16th. Only the
solar term can explain the complaint, so the radiant term is off by default.

## Goals / non-goals

- Heating only, off by default, at most +1.0 °C (configurable 0-1.5 °C).
- Not a second heat source: EKF, `q_solar`, measured temperatures and losses are untouched.
- Never stored in the user's targets. Not a PMV/PPD or a certified operative temperature.
- No learning in this version.

## Approaches

1. Offset on the resolved target, applied by one function in both pipelines (**chosen**): same
   place and same shape as the night setback, every consumer sees one target.
2. An extra term in the MPC cost: invisible in the UI, and rooms without MPC would not get it.
3. Judging the room by an estimated operative temperature: feeds a made-up temperature to the
   controller, anomalies and statistics.

## Parts

| Responsibility | Where |
|---|---|
| Sky inputs, validation, staleness, forecast by timestamp | `managers/weather_manager.py` |
| Formulas (pure) | `control/adaptive_comfort.py` |
| Per-room state, smoothing, look-ahead, when to apply | `managers/adaptive_comfort_manager.py` |
| Wiring | `coordinator.py` |

## Formulas

- `deficit = max(0, clear_sky - actual)` in W/m², absolute (a ratio saturates at dawn and dusk).
  `clear_sky` and the cloud attenuation are `solar.py`'s; with a W/m² sensor the first 10 % of the
  clear-sky value is ignored (model error).
- `solar = 0.4 K per 100 W/m² * deficit * exposure * shading * sensitivity * confidence`.
  0.4 K is a heuristic. Order of magnitude: 200 W/m² outside, glazing 0.6, window seen under
  about 0.15, absorptance 0.7 give some 12 W/m² on a person, about 3 K of mean radiant
  temperature or 1.4 K operative near the window, about half of it averaged over a room.
- `exposure = 0.3 + 0.7 * surface_irradiance_factor` (mean over the orientations); unknown: 0.6.
- `radiant` (heuristic proxy): `T_mrt = T_air - 0.35 * (T_air - T_surface)`, the wall at
  `estimate_surface_temp(.., 0.9)` (average wall, *not* the mould model's coldest spot) with the
  smoothed outdoor temperature, or an optional surface sensor. The offset is the operative drop
  *beyond* the one at 10 °C outside, never negative.
- Both overlap: `offset = max(a, b) + 0.5 * min(a, b)`, limited to the maximum.
- Stabilising: exponential smoothing (45 min), rate limit (0.5 K/h), steps of 0.1 K with a
  deadband. The solar part never exceeds what the present sun could give, so it is zero at night.
- Data lost: the wanted value is zero and the offset fades with the same smoothing.

## When it applies

Only in an automatic comfort period: no override, vacation, away, manual mode, mould prevention,
window pause, control switched off, cool-only room, nor outdoor temperatures above the heating
limit. Faded with the night setback's progress. With a schedule: inside a block whose heating
target is nearer to the room's comfort than to its eco temperature (an 18 °C "soft" block between
17 and 20 is a setback, not comfort).

`heat_target` becomes the effective target (as it already is with the night setback);
`base_heat_target` is the one without the offset. If the heat/cool gap is below the single-point
deadband the cooling target moves along, so the MPC does not halve the offset.

## Look-ahead

The same function answers for now and for each MPC block. It continues the smoothing from the
present state with the forecast of that hour (matched by timestamp). Certainty falls linearly to
zero at 12 h (forecast) or 3 h (no forecast: today's cloud cover persists), so a doubtful forecast
cannot start a pre-heat on its own.

## Consumers on the base target

Outdoor gate rescue, "target not reached" anomaly, heating statistics, analytics time-in-band.
Everything else uses the effective target. The comfort score uses the effective target once and
reports the base target beside it.
