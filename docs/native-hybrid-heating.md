# Native hybrid heating

RoomMind can be the single room-level climate controller for installations that combine radiator TRVs, one heat pump/AC per room, and a central boiler.

Enable **Smart source selection** in a room, then enable **Heat pump / Hybrid / Boiler**. RoomMind keeps MPC, schedules, presence, window pause and compressor protection responsible for how much heat a room needs; the native source selector only determines which configured devices may satisfy it.

Configure the global **Heating system** section before enabling a central boiler. Select its climate or switch entity, at least one bypass TRV, and the pre-open/post-stop delays. Boiler operation is fail-closed: the boiler starts only after an available bypass has confirmed its mode and setpoint and enough valves count as open. If every usable bypass is lost or too few valves are open while it runs, RoomMind turns it off at its next check (every 30 seconds), even during the minimum run time. If the OFF command fails or the boiler still reports on, RoomMind repeats it. Never configure a bypass that cannot provide a real open hydraulic path.

**Minimum radiator power** (`boiler_min_radiator_watts`, default 0 = off) avoids starting the boiler for radiators that cannot take its heat. Set each radiator's power in its room (`radiator_power_watts` on the TRV); one without a power counts as 0 W. The valves that a start could use count, each once: valves open now, the bypasses, and the usable valves of the rooms that ask, but not unavailable ones or those under the valve's own smart control. It applies only to the start, after the request quorum. The maximum wait can waive it, never the open valves. Enter the power at your real water temperature, which is often far below the rated value, and ask your technician for the minimum.

**Minimum open valves** (`boiler_min_open_valves`, default 2, from 1 to 20) is separate from the number of requests needed to start. It applies both to starting and to running, and the maximum wait never overrides it.

- The open valves must include a bypass and another valve. All configured radiator valves are checked, whether or not their room asks for heat. Each valve counts once, including a bypass whose room asks for heat.
- With 1, RoomMind checks only that the bypass confirms its mode and setpoint, as in earlier versions. **After an update, the default of 2 applies unless you change it.**
- If there are not enough valves that could open, the boiler does not start, even after the maximum wait. A room on its own can then stay cold, so plan for frost, or choose [support valves](#support-valves).

A valve counts as open only if it is available, not `off`, and:

- it reports `hvac_action: heating` and its opening degree, if it has one, is at least 10%; or
- it uses direct valve control and both degrees hold it at least 10% open, even if it reports `idle`.

A valve with smart temperature control (such as the SONOFF TRVZB) counts only while that switch is `off`, even with direct valve control. When it is on, the valve chooses its own opening, so RoomMind cannot tell how far it is open.

- If the switch is on, the sensor shows `smart_control`. If its state is missing or unavailable, or the switch is disabled in Home Assistant, it shows `smart_control_unknown`. Neither counts as open. RoomMind does not turn the switch off.
- If this leaves too few usable valves, or no usable bypass, the boiler does not start. If it is already running, it stops at the next check.
- The switch is found by `smart_temperature_control` in its unique ID, translation key or entity ID, on the same device as the valve. With a minimum of 1, it is not checked.

Anything missing or unclear counts as closed. A heat mode or a setpoint alone is never enough. **These checks do not measure water flow.** For example, the SONOFF TRVZB does not report its valve position. Its opening and closing degrees are settings, and it can report `heating` with an opening degree of 0%. The plant still needs its own hydraulic protection.

## Support valves

When one room asks alone, for example a bathroom whose only valve is the bypass, too few valves can open and the boiler never starts. A **support valve** is a radiator in another room that RoomMind may open in that case. You choose the valves; RoomMind never opens any other.

Set **Boiler support: maximum room temperature** (`boiler_support_max_temp`, 10–25 °C) on the TRV in its room. Empty, the default, means never. To switch the function off, empty the field.

**Before you choose a valve, check by hand that its radiator really gets warm.** The confirmation is the valve's own word, not a measurement of the water flow. If the radiator is shut at its lockshield or full of air, the valve still reports open and the water flows only through the bypass.

RoomMind opens support valves only when all of this is true:

- a room has asked for radiator heat for the **maximum wait** (`boiler_max_wait_minutes`). With 0, support valves are never used;
- the minimum open valves cannot be reached without them;
- at least one bypass is available;
- enough support valves are usable. Only the missing ones open; if they would not be enough together, none opens.

A support valve is usable while its room is on, not outdoors and not cooling, its windows are closed, and the room's own temperature sensor reports now, at least 0.5 °C below the limit. If the sensor drops out during a run, RoomMind ends it as at the limit. The sensor in the valve does not count: it sits beside the radiator. Rooms below their own target come first, then those with the dampest wall, then those furthest below their limit.

**No boiler protection changes.** Support valves count like any other valve: the boiler waits for their confirmation, and stops at the next check if one that it needs is lost.

- **While it helps**, the valve belongs to the boiler, like a bypass: its room does not command it, and the room's thermal learning pauses until one hour after.
- **At the limit, or with an open window**, the valve closes at once if the other open valves are enough. Otherwise the boiler finishes its minimum run and stops, and the valve closes only after the post-stop delay. The room can therefore get a little warmer than the limit.
- **If its own room starts to ask** for radiator heat, the room takes the valve over as it is, once the valve answers and the room really heats with it. If the request ends before that, the valve stays a support valve and closes in the usual order.
- **If you remove or change the boiler** while a support valve is open, RoomMind first stops the old boiler in the usual order. If the old boiler does not answer, its valves stay open and the new boiler settings wait until it reports off; a notification says so. If that device is gone for good, check that the boiler is off and restart Home Assistant.
- **If a valve does not confirm**, or stops confirming, it is left alone for an hour and the next one is tried, to spare its battery.
- **If a valve goes offline while open**, RoomMind closes it when it comes back, also with climate control off. This is kept in memory: after a restart of Home Assistant, the room's normal control closes it, so with climate control off you must check it yourself.
- If Home Assistant stops while the boiler runs, the support valve stays open, as the bypass does.

`sensor.roommind_boiler_open_valves` shows `support_open`, `support_candidates` (each valve with its state or why it cannot help) and `support_in_seconds` (time until they open).

**Going back to a version before 1.38.0:** empty these fields first. The older version loads them, but refuses to save a room that still has one.

## Stopped boiler alert

If at least one room waits for radiator heat and the boiler stays off for 6 hours, RoomMind sends one alert with the rooms and the reason. Change the time in **Settings → Heating system** (`boiler_alert_minutes`, 0–1440, default 360, 0 = off).

- Failed starts do not restart the time. It starts again when the boiler comes on or no room waits, for example because an AC heats it. The alert is then taken back.
- It uses the recipients and the on/off switch in **Settings → Notifications**, and is always sent, also when nobody is home. Without a recipient it appears in Home Assistant only. It repeats every 12 hours.
- It only informs. The time starts again with Home Assistant.

## Boiler thermostat on but idle

RoomMind tells "commanded on" apart from "heating" by the thermostat's `hvac_action`. If it stays `idle` for 5 minutes although its setpoint is at least 1 degree above its temperature, RoomMind turns it off (not before the minimum run time) and, after the post-stop delay and the minimum off time, on again: once per demand, also if it heats for a while in between (a new demand starts after all requests have ended). If it then stays idle for another 5 minutes, RoomMind leaves it on with the valves open and sends an alert to the recipients in **Settings → Notifications**. A switch boiler, or a thermostat without `hvac_action` or temperatures, is not checked.

## Boiler switched outside RoomMind

- **Turned off:** RoomMind keeps the bypass open for the post-stop delay. It does not start the boiler again until every request has ended, or until climate control is turned off and on again. The same applies if the boiler still has not reported on 90 seconds after a start. This block does not survive a restart.
- **Unavailable, then off:** this is a restart of the device, not a manual off. RoomMind starts it again after the minimum off time.
- **Turned on:** RoomMind takes over and applies the same checks, so it turns the boiler off if too few valves are open. With climate control off, it leaves the boiler as it is and does not close the bypass.

A bypass TRV is held at the configured bypass-open temperature while the boiler needs a hydraulic path, then released after its post-stop delay, once the boiler reports off. This also applies after a fault. Do not also use that same TRV as a normally controlled room valve: its room target would be overridden whenever the boiler runs. Use a dedicated bypass circuit, or remove the bathroom TRV from the bypass list if the bathroom must be independently controlled.

The same section optionally enables the house electrical budget. Select either an available-power or a consumption sensor, a contract limit and a reserve. Enter each room heat pump's estimated watts. Reservations are made by the single coordinator task, so simultaneous room decisions cannot oversubscribe a single sensor reading. Existing running heat pumps are already reserved and are never charged twice.

Each room now exposes the canonical `climate.roommind_<area>` entity. It owns the logical HVAC mode and separate heating/cooling targets; it never reads a physical TRV frost target as a room cooling target. Expose this entity, and only this entity, to HomeKit. Physical TRVs, ACs and the boiler remain implementation details.

`climate.roommind_<area>_override` remains as a disabled-by-default compatibility entity for existing automations. Do not expose it to HomeKit and migrate automations to the canonical entity. The canonical entity exposes only modes its configured hardware can provide: TRV-only rooms expose heat; AC-only modes (cool, dry, fan-only, fan/swing controls) are routed only to the AC. Heat/cool continues to use MPC and the source planner on heating demand.

Diagnostics include `sensor.roommind_<area>_heat_source`, its reason sensor, `sensor.roommind_boiler_demand`, `sensor.roommind_boiler_open_valves` (its attributes show the minimum, why a start is blocked, why each valve does not count and the support valves), available/reserved power, and boiler/hydraulic binary sensors.

## Migration

1. Upgrade RoomMind and configure one room completely; do not remove existing Home Assistant automations or helpers yet.
2. Add the external room sensor, AC and every TRV (multiple TRVs are supported) to that RoomMind room. Set its estimated heat-pump watts.
3. Configure and test the global bypass while the boiler is off. Confirm the bypass physically opens and the hydraulic-path diagnostic becomes on.
4. Configure the boiler and power budget; test heat-pump, hybrid and boiler operation while observing diagnostics and service history.
5. Replace each Climate Group Helper in dashboards, HomeKit and automations with `climate.roommind_<area>`. Verify off → cool, cool → off, heat → cool, dry and fan-only transitions. In particular, verify that a TRV frost target does not alter the remembered cooling target.
6. Verify windows, schedules, presence and compressor protection through the canonical climate, then disable the old RoomMind `_override` entity if no legacy automation needs it.
7. Only after several verified heating cycles, disable the old HA automations, Climate Group Helper and their input helpers. Keep a backup of their YAML.
