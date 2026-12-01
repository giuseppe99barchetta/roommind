# Native hybrid heating

RoomMind can be the single room-level climate controller for installations that combine radiator TRVs, one heat pump/AC per room, and a central boiler.

Enable **Smart source selection** in a room, then enable **Heat pump / Hybrid / Boiler**. RoomMind keeps MPC, schedules, presence, window pause and compressor protection responsible for how much heat a room needs; the native source selector only determines which configured devices may satisfy it.

Configure the global **Heating system** section before enabling a central boiler. Select its climate or switch entity, at least one bypass TRV, and the pre-open/post-stop delays. Boiler operation is fail-closed: the boiler starts only after an available bypass has confirmed its mode and setpoint and enough valves count as open. If every usable bypass is lost or too few valves are open while it runs, RoomMind turns it off at its next check (every 30 seconds), even during the minimum run time. If the OFF command fails or the boiler still reports on, RoomMind repeats it. Never configure a bypass that cannot provide a real open hydraulic path.

**Minimum radiator power** (`boiler_min_radiator_watts`, default 0 = off) avoids starting the boiler for radiators that cannot take its heat. Set each radiator's power in its room (`radiator_power_watts` on the TRV); one without a power counts as 0 W. The valves that a start could use count, each once: valves open now, the bypasses, and the usable valves of the rooms that ask, but not unavailable ones or those under the valve's own smart control. It applies only to the start, after the request quorum. The maximum wait can waive it, never the open valves. Enter the power at your real water temperature, which is often far below the rated value, and ask your technician for the minimum.

**Minimum open valves** (`boiler_min_open_valves`, default 2, from 1 to 20) is separate from the number of requests needed to start. It applies both to starting and to running, and the maximum wait never overrides it.

- The open valves must include a bypass and another valve. All configured radiator valves are checked, whether or not their room asks for heat. Each valve counts once, including a bypass whose room asks for heat.
- With 1, RoomMind checks only that the bypass confirms its mode and setpoint, as in earlier versions. **After an update, the default of 2 applies unless you change it.**
- If there are not enough valves that could open, the boiler does not start, even after the maximum wait. A room on its own can then stay cold, so plan for frost.

A valve counts as open only if it is available, not `off`, and:

- it reports `hvac_action: heating` and its opening degree, if it has one, is at least 10%; or
- it uses direct valve control and both degrees hold it at least 10% open, even if it reports `idle`.

A valve with smart temperature control (such as the SONOFF TRVZB) counts only while that switch is `off`, even with direct valve control. When it is on, the valve chooses its own opening, so RoomMind cannot tell how far it is open.

- If the switch is on, the sensor shows `smart_control`. If its state is missing or unavailable, or the switch is disabled in Home Assistant, it shows `smart_control_unknown`. Neither counts as open. RoomMind does not turn the switch off.
- If this leaves too few usable valves, or no usable bypass, the boiler does not start. If it is already running, it stops at the next check.
- The switch is found by `smart_temperature_control` in its unique ID, translation key or entity ID, on the same device as the valve. With a minimum of 1, it is not checked.

Anything missing or unclear counts as closed. A heat mode or a setpoint alone is never enough. **These checks do not measure water flow.** For example, the SONOFF TRVZB does not report its valve position. Its opening and closing degrees are settings, and it can report `heating` with an opening degree of 0%. The plant still needs its own hydraulic protection.

**If the boiler is switched outside RoomMind:**

- **Turned off:** RoomMind keeps the bypass open for the post-stop delay. It does not start the boiler again until every request has ended, or until climate control is turned off and on again. The same applies if the boiler still has not reported on 90 seconds after a start. This block does not survive a restart.
- **Turned on:** RoomMind takes over and applies the same checks, so it turns the boiler off if too few valves are open. With climate control off, it leaves the boiler as it is and does not close the bypass.

A bypass TRV is held at the configured bypass-open temperature while the boiler needs a hydraulic path, then released after its post-stop delay, once the boiler reports off. This also applies after a fault. Do not also use that same TRV as a normally controlled room valve: its room target would be overridden whenever the boiler runs. Use a dedicated bypass circuit, or remove the bathroom TRV from the bypass list if the bathroom must be independently controlled.

The same section optionally enables the house electrical budget. Select either an available-power or a consumption sensor, a contract limit and a reserve. Enter each room heat pump's estimated watts. Reservations are made by the single coordinator task, so simultaneous room decisions cannot oversubscribe a single sensor reading. Existing running heat pumps are already reserved and are never charged twice.

Each room now exposes the canonical `climate.roommind_<area>` entity. It owns the logical HVAC mode and separate heating/cooling targets; it never reads a physical TRV frost target as a room cooling target. Expose this entity, and only this entity, to HomeKit. Physical TRVs, ACs and the boiler remain implementation details.

`climate.roommind_<area>_override` remains as a disabled-by-default compatibility entity for existing automations. Do not expose it to HomeKit and migrate automations to the canonical entity. The canonical entity exposes only modes its configured hardware can provide: TRV-only rooms expose heat; AC-only modes (cool, dry, fan-only, fan/swing controls) are routed only to the AC. Heat/cool continues to use MPC and the source planner on heating demand.

Diagnostics include `sensor.roommind_<area>_heat_source`, its reason sensor, `sensor.roommind_boiler_demand`, `sensor.roommind_boiler_open_valves` (its attributes show the minimum, why a start is blocked and why each valve does not count), available/reserved power, and boiler/hydraulic binary sensors.

## Migration

1. Upgrade RoomMind and configure one room completely; do not remove existing Home Assistant automations or helpers yet.
2. Add the external room sensor, AC and every TRV (multiple TRVs are supported) to that RoomMind room. Set its estimated heat-pump watts.
3. Configure and test the global bypass while the boiler is off. Confirm the bypass physically opens and the hydraulic-path diagnostic becomes on.
4. Configure the boiler and power budget; test heat-pump, hybrid and boiler operation while observing diagnostics and service history.
5. Replace each Climate Group Helper in dashboards, HomeKit and automations with `climate.roommind_<area>`. Verify off → cool, cool → off, heat → cool, dry and fan-only transitions. In particular, verify that a TRV frost target does not alter the remembered cooling target.
6. Verify windows, schedules, presence and compressor protection through the canonical climate, then disable the old RoomMind `_override` entity if no legacy automation needs it.
7. Only after several verified heating cycles, disable the old HA automations, Climate Group Helper and their input helpers. Keep a backup of their YAML.
