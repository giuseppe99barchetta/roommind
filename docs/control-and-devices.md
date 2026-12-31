# Control And Device Guide

This page explains RoomMind's control settings and related device options.

## Dedicated And Shared Dehumidifiers

In a room's **Devices and sensors -> Dehumidifier** section, click **Add
dehumidifier** (or **Configure dehumidifier** for an existing device), then select
a native Home Assistant dehumidifier (`humidifier.*`, device class `dehumidifier`) or a smart plug
(`switch.*`). A plug-controlled appliance must restart when power returns.
Each physical entity is registered once, in the room where it is located.

The card separates **this room's measured humidity and comfort target** from the
**physical appliance's state**. Comfort can be enabled while the appliance is off
or paused. If automatic control is disabled, enable climate control both globally
and in the host room; humidity comfort alone does not enable appliance control.
The configuration groups the physical device, served rooms and this room's
comfort settings separately. Minimum times and nominal power are under
**Appliance protection and power**.

Select additional rooms to share the device. Each served room needs its own
humidity reading; only the host may use the native device's internal reading
when no external humidity sensor is configured. Overlapping groups are allowed:
a requesting room prefers its local device, then a running shared device.

Adding a device does not enable humidity comfort. Enable comfort separately in
each served room and select its target, tolerance and priority. Active comfort
profiles can override the target. Mold prevention uses the existing prevention
settings and prefers the dedicated device without changing the room's HVAC mode.

In **Auto** mode, RoomMind controls only runs it starts. If you turn the device
on yourself, for example to dry laundry, RoomMind leaves its power and humidity
setpoint untouched until you turn it off. A device already on when RoomMind
starts is also treated as manual. Automatic control can resume after it is off,
subject to the minimum off time. Manual runs remain untouched when the device
is removed or replaced in RoomMind's configuration.

For runs started by RoomMind, the host's window delays and quiet hours apply to
the entire device. During quiet hours comfort pauses. A dedicated device still
dries for mold once the wall reaches the warning level (70% surface humidity), at
its lowest fan speed. Below that it waits for the day, unless this week had many
hours near condensation. (The AC's Dry mode runs at night only for a critical wall
or such a week.) In the hour before quiet hours start, a wall that still needs
drying may be dried once more, so the room starts the night drier.

A mold run never dries the air more than 5 points below the room's comfort
target. With a dedicated device, prevention already starts with a wall at 65%.
In a cool room with cold walls the wall can stay above that level even when the
air is at this lower limit. RoomMind then waits 3 hours before the next mold run,
because each new run would barely help the wall. The panel shows this wait as
**Waiting: the air is already dry enough**. A wall at 75% or more does not wait,
and neither does comfort demand. A critical wall (80% or more) also ignores the
comfort limit: the air may then be dried to what the wall needs, never below 45%.

**Laundry drying.** Start it with the **Dry laundry** button on the device card or
with the `roommind.start_laundry` action. It runs for the configured duration
(default 3 hours). Calling it again while it runs extends it, and **+1 h** on the
card does the same. While it runs, the room's humidity, quiet hours and automatic
control are ignored. It uses its own native mode (for example `clothes_dry`, if
the device offers one) and its own fan speed. At night it asks for a quiet fan speed, but runs on if
the device has none or does not take it. Because some laundry modes lock the fan on
high, at night the run first changes to the **start mode**, or else to the device's
`manual` mode, and goes back to the laundry mode in the morning if time is left.
Automatic night runs avoid the laundry mode in the same way, and it is not restored
at night when a laundry run ends. If you had started the device yourself in that
mode, it comes back in the morning. This needs a fan speed entity.
It pauses for an open window, a full
tank or the power budget, and resumes by itself. Its time stands still while it is
paused (for up to 24 hours). It survives a restart. When it
ends, through the timer or `roommind.stop_laundry`, the device's previous mode,
fan speed and on/off state come back. A manual run before the laundry stays
manual. If you switch the device off yourself, the laundry run ends. If you switch
it on yourself during a pause, it keeps running until the timer ends, which is not
extended; an open window, a full tank and the power budget still stop it. The timer
decides when it ends. RoomMind never judges dry clothes from the room humidity,
and laundry runs do not train the learned drying rate.

**Today and last decisions** on the device card shows why the last run started
and stopped, and today's and yesterday's runtime, night runtime and number of
starts. It also shows energy: measured if a power sensor is set, otherwise
estimated from the nominal power. The **Dehumidifier Status** sensor carries the
same data as attributes (`start_reason`, `stop_reason`, `today`, `yesterday`,
`laundry_until`, `overdry_until`), so a decision can be rebuilt from history
without debug logging. The daily counters are not written to the recorder.

Window pauses have their own reasons. `window_open`: the window is open.
`window_recovery`: it is closed again and the close delay is running.
`window_unknown`: its sensor has not reported since a restart. A device that is
running then goes on and one that is off does not start, for up to five minutes
after the sensor was lost, further restarts included.

Shared devices pause when the host reaches 45% humidity and resume from 50%.
Native device limits can raise this effective floor, which is shown in the panel.
For shared appliances, the device target follows this floor. It can therefore
differ from a room's comfort target; each room still requests drying using its own
target. Tolerance and priority adjust the allowed rise before a comfort request:
Comfort requests drying sooner, Energy saving allows a larger rise, and Balanced
uses the standard margin.
Actual effectiveness between rooms depends on air circulation.

Minimum on/off times default to five minutes; the off delay also applies after
a restart. Missing required readings, windows and the host humidity floor can
stop a device immediately. Set nominal power if the electrical budget is enabled.
The dedicated device can operate alongside heating or cooling.

With a fan speed entity set, **Quiet while a media player is on** can follow a media player.
While it is on, even idle or paused, RoomMind keeps the fan on low. Anything
the player reports as music (`media_content_type: music`) is excluded. The limit
ends about a minute after the player turns off or music starts, so short interruptions do not change the
speed. It never turns the device on or off and never touches manual runs, and it
also applies to mold protection. RoomMind checks the player every 30 seconds. A
device that starts while the player is on can run briefly at the speed it remembered,
because RoomMind sets the fan only once the device reports on.

**Manual** mode leaves the physical state and setpoint untouched. Open the device
name for its normal Home Assistant controls. Automatic AC Dry is a fallback only
when all associated devices are physically unavailable; intentional pauses do not
trigger fallback. An "On" smart plug is not proof that its compressor is drying.

## Mold Prevention Without An Outdoor Temperature

The wall humidity behind the mold risk is estimated from the outdoor temperature. Until RoomMind has an outdoor reading since it started, the risk is still shown, but prevention (drying with the AC or a dehumidifier) acts only on the humidity measured in the room. The room says so when only the estimate would have started it. After the first outdoor reading the estimate counts as reliable until the next restart.

If the room was at mold risk for 24 hours or more in the last 7 days although prevention was on and a device could dry, the room shows a persistent humidity problem: ventilation or the wall may be the cause, and automatic drying alone may not fix it. The 7-day count includes times without an outdoor reading, when the risk was only estimated.

## What Priority Does

In `Settings -> Control -> Priority`, the slider balances comfort against runtime/energy use for MPC.

- Toward `Comfort`: RoomMind reacts earlier and works harder to stay close to the target temperature.
- Toward `Efficiency`: RoomMind allows more drift around the target to reduce heating/cooling runtime.

This setting does **not** change your schedule targets, overrides, comfort temperature, or eco temperature. It only changes how aggressively MPC tries to reach and hold those targets.

## Thermostat vs Climate Device

Both options are Home Assistant `climate.*` entities, but RoomMind treats them differently:

- `Thermostat`: a radiator thermostat / TRV style device.
- `Climate Device`: an AC, heat pump, or other climate entity used for cooling or forced-air heating.

In practice:

- Choose `Thermostat` for radiator valves and similar heating-only valve devices.
- Choose `Climate Device` for ACs, minisplits, heat pumps, and other self-contained HVAC units.

## Full Control vs Managed

An external room temperature sensor is the key split:

- `Full Control`: RoomMind uses the external sensor as the room truth and can actively shape device output.
- `Managed`: without an external room sensor, RoomMind sends target temperatures but the device mostly regulates itself using its own internal sensor.

This matters for the options below.

## Setpoint Mode: Proportional vs Direct

`Setpoint mode` is relevant for thermostat/TRV devices in `Full Control` rooms.

### Proportional

RoomMind calculates the required heating power, then sends a boosted device setpoint to achieve roughly that output.

Example:

- room target is `21°C`
- more heat is needed
- RoomMind may send `26-28°C` to the TRV to force the valve open harder

Best for:

- radiator valves / TRVs
- devices that need an exaggerated setpoint to actually deliver heat

### Direct

RoomMind sends the real target temperature and lets the device regulate itself.

Best for:

- space heaters
- pellet stoves
- devices with their own thermostat logic that should stay in control internally

## Idle Behavior: Off, Fan Only, Setback

`When idle` applies to `Climate Device` entries.

### Turn off

RoomMind turns the device off, or falls back to the device's minimum/off-like behavior if true off is not supported.

### Fan only

RoomMind keeps the device running in fan mode without active heating/cooling.

Useful when you want:

- air circulation
- less harsh on/off transitions

Without any **Allowed seasons** selected, fan only is allowed all year.

### Setback

RoomMind keeps the current HVAC mode active, but moves the target away from the room target:

- heating setback = `heat target - 2°C`
- cooling setback = `cool target + 2°C`

This lets the device back off instead of shutting off completely.

Important:

- the setback offset is currently fixed at `2°C`
- it is **not configurable** in the current UI

## Why A Room Does What It Does

The room's page explains RoomMind's choice in plain words:

- **Why RoomMind is acting** names the main reasons: a window, the power budget, compressor protection, an override, mold prevention and so on.
- Under the room's heat source, a line says why the room uses the source it uses, also with the **Automatic** strategy, and since when. For example "radiators: too cold outside for the AC · since 18:05", or "manual source choice".
- **Devices**, folded by default, shows one line per AC and thermostat:
  - what RoomMind asks of it (heat, cool, dry, fan only, or nothing);
  - why it is held back, if it is: a suspension, the power budget, the start margin of its compressor group, compressor protection, a valve exercise, the boiler, or the source strategy;
  - the last value RoomMind set, and how long ago it changed;
  - what the device reports;
  - whether it really runs (heats, cools or dries), even when RoomMind did not ask it to, for example a suspended AC that still heats. This comes from `hvac_action`, or, for an AC without it, from its power sensor (100 W or more). Otherwise it shows "Unknown". For a thermostat it only says whether its valve is open: the thermostat cannot tell whether the boiler runs.

Limits: the last value sent is kept in memory, so it is empty after a restart until RoomMind sends something again. Valves driven through a number entity, and the boiler's own commands, are not listed as sent. A defrost or a short compressor pause shows as not running. The same details are in the integration's diagnostics download.

A fan speed you pick on the RoomMind climate entity now also holds the night and profile speeds of every AC for two hours. A speed picked just before the night delays the night speed by up to two hours.

## Fan Speed And Swing

**Maximum fan speed** is a ceiling for every speed RoomMind sends by itself: the adaptive fan, the night and profile speeds, fan only when idle (smart ventilation included), and the room's fan speed sent again after a mode change. A device already above the ceiling is lowered. Without a requested speed RoomMind never raises a fan to the ceiling. A speed you pick on the RoomMind climate entity is sent as chosen, even above the ceiling, and RoomMind's own speeds pause for two hours, at night too.

**Night swing** is written while the device heats or cools at night. If the device has no heating or cooling swing for the day, RoomMind remembers the swing it had before and puts it back once after the night, the next time the device heats or cools. It does not put it back if you changed the swing in the meantime, if a day swing is set, or if the device no longer offers that swing. The memory is lost on a restart.

## Idle Behavior for Thermostats: Off, Low

`When idle` also applies to `Thermostat` / TRV entries, with different options.

### Turn off

RoomMind sends the TRV to its `off` state.

### Low

RoomMind keeps the TRV in its current heating mode but lowers the setpoint to the device's minimum temperature.

Useful for battery-powered Zigbee TRVs that enter deep sleep when set to `off` and then stop reacting to commands. `Low` keeps the valve responsive while effectively stopping heating.

## When "Turn off devices" Overrides `When idle`

`When idle` describes what a device should do while the room simply has no heating or cooling demand. It does **not** apply when you explicitly shut a room down via:

- `Settings → Control → Action when schedule is off` set to `Turn off devices`
- `Settings → Presence → Action when away` set to `Turn off devices`

In those cases RoomMind turns the devices off even if `When idle` is set to `Fan only` or `Setback`. Otherwise an AC would keep circulating air after the schedule ended.

The single exception is `Low` on thermostats: it stays active because the affected TRVs stop responding after being set to `off`. Lowering the setpoint to the device minimum already stops all heat output.

## Smart Source Selection

`Smart source selection` only appears when a room has:

- at least one `Thermostat` / TRV
- at least one `Climate Device` / AC
- an external temperature sensor

In that case RoomMind can decide which source should heat:

- TRV / boiler side
- AC / heat pump side
- or both, when the gap is large

It uses temperature gap and outdoor conditions to make that choice.

### Choosing The Heat Source By Hand

**Heat source** sets the source for the whole house (**Settings → Heating system**, `select.roommind_heat_source_choice`) or for one room (its page, `select.roommind_<room>_heat_source_choice`, where **As the house** follows the house):

| Choice | Rooms with radiators and an AC | Rooms with radiators only | Rooms with an AC only |
| --- | --- | --- | --- |
| Automatic | as configured | radiators | AC |
| Radiators | radiators only, no AC as a stand-in while the boiler waits | radiators | AC |
| Air conditioners | AC only | no heating | AC |
| Both | radiators and AC together | radiators | AC |

A choice lasts for the time picked (1, 2 or 4 hours, or until changed); the entities and the action `roommind.set_heat_source` use the **Default length of a choice** (2 hours). Then it goes back to automatic. A room's own choice comes before the house's.

It only routes the heat. A room heats only below its target, the boiler keeps its requests, minimum open valves and waits, and the power limit always applies. A suspended AC comes first. Rooms without smart source selection that have both radiators and an AC are not routed.

### Heat Source Strategy

**Source strategy**, on the room's page, is a lasting choice of which source heats the room. It is apart from the timed **Heat source** choice above, which comes first while it runs. Device suspensions and every protection also come first. The strategy applies only to rooms with smart source selection, while heating, and not to **Heat pump / Hybrid / Boiler**.

| Strategy | Meaning |
| --- | --- |
| Automatic | RoomMind picks the source, as configured above. This is the default. |
| Prefer heat pump (AC) | The AC heats, even when it is cold outside. The radiators only help in the cases allowed below. |
| Prefer radiators | The radiators heat. The AC only helps in the cases allowed below. |
| Heat pump (AC) only | Only the AC heats. If it cannot run, the room waits. |
| Radiators only | Only the radiators heat. The AC never heats the room. |

With a **Prefer** strategy, **When the other source may help** sets when the other source steps in:

| Case | Default | Meaning |
| --- | --- | --- |
| Preferred source unavailable | on | After 10 minutes without a usable device (offline or suspended). Waiting for power, compressor protection or the boiler does not count. |
| Too cold for the AC | on | Below the AC's minimum outdoor temperature. |
| Long wait for power | off | The radiators heat while the AC waits for power longer than **Radiators after waiting for power**. |
| Large temperature gap | off | Both sources heat together when the room is far below its target. |
| Preferred source too weak | off | The other source helps when RoomMind has learned that the preferred one cannot reach the target on its own, for example a radiator behind a door. See below. |

The room's page shows the strategy in use and why the other source is or is not helping.

### What Each Source Can Do

In a room with both radiators and an AC, RoomMind learns how fast each one heats the room. It learns from half-hour stretches where one source heats alone, once that source has run for 20 minutes. The first minutes after a source starts or stops and open windows are left out. Stretches where both heat teach only the sum of the two.

- **Analytics → Model** shows each source's heating rate, how sure RoomMind is, and the highest temperature above outdoors it can hold. A source needs several hours of its own heating first.
- **Relearn** on each source's tile forgets only what was learned about that source. Use it after moving furniture away from a radiator or servicing the AC. The rest of the room's model stays.
- Once a source is known, the controller plans with that source's own rate. Until then, nothing changes.
- **Preferred source too weak** uses this: the other source helps when the preferred one, at its learned rate, cannot reach the target at the current outdoor temperature. The verdict holds for at least 30 minutes. Without enough learning, the room says so and nothing changes.

Learning never changes the strategy or any other setting.

### Radiators While The AC Waits For Power

**Radiators after waiting for power** (`power_wait_radiator_minutes`, under **Heating system**; 0 turns it off) helps when another appliance, such as a washing machine heating its water, leaves too little power for the AC. Once a room's AC has waited this long for power, its radiators heat until the AC gets power again; then the AC takes over.

- Only rooms with smart source selection. Rooms without it already heat with their radiators while the AC waits, and **Heat pump / Hybrid / Boiler** switches to the boiler at once.
- The wait starts again whenever the room needs no heat or the AC gets power.
- The boiler's own rules still decide: requests needed to start, minimum open valves and maximum wait. A short wait costs little warmth, while a boiler start for one radiator costs more, so choose 30 minutes or more.

### More Stable Source Changes

Two settings in **Settings > Heating system** can stop a room from switching back and forth between AC and radiators. By default, nothing changes. They apply to every room with smart source selection, but not to **Heat pump / Hybrid / Boiler**, which has its own rules.

| Setting | Default | Meaning |
| --- | --- | --- |
| `heat_source_outdoor_hysteresis` | 0.3 °C | How far the outdoor temperature must pass the room's threshold before the room changes source. From 0.3 to 5 °C. |
| `heat_source_min_switch_minutes` | 0 | After a change of source, the room keeps it for at least this many minutes. From 0 to 240. |

- If either value is above its default, RoomMind remembers a room's source between two heating runs. The first choice after a restart does not start the minimum time, and a restart clears the memory.
- Safety stops, windows, the minimum outdoor temperature for the AC, unavailable devices and using both sources for a very cold room never wait.
- These settings do not fix an outdoor sensor in a bad place.

## Starting A Compressor Group

**Difference to start the group** (`start_margin`, under **Advanced** in each compressor group) can make ACs that share an outdoor unit heat together. It applies only to heating. The default of 0.2 °C changes nothing; the maximum is 2 °C.

- While all devices of the group are off, the first AC starts once its room is at least this far below its target. If one is already running, the others start at the normal difference.
- It never stops a running AC and never heats a room above its target to keep the compressor on. A pre-heat counts the difference from its coming target. Radiators do not wait for it.
- After a person changes a room, it does not delay that room's AC for 30 minutes. This uses the same requests as [manual priority](#power-budget-and-ac-starts), but also works without the power budget.
- A waiting AC reserves no power. The exception is **Heat pump / Hybrid / Boiler**: there it can hold power during that check, which can delay another start until the next check. The minimum run and off times, the power budget, windows and suspensions still apply.
- Rooms get cooler before heating starts. **If the power budget lets only one AC run at a time, a larger difference saves few starts, and a long minimum off time can leave rooms clearly colder.** Check the waiting time and missing warmth on the statistics page.

## Running On Near The Target

**Run on gently near the target** (`modulate_minutes`, under **Advanced** in each compressor group) is an optional trial for heating. The default of 0 turns it off; the maximum is 120 minutes.

When a room is warm enough and its AC is the only one keeping the compressor on, RoomMind lowers the AC's setpoint to what the AC's own sensor reads, but never below the room target, and lets it run for up to this time after the minimum run. An inverter then usually runs at low power instead of stopping. The AC stops earlier when:

- the room is 0.5 °C above its target, or its target is lowered
- another room waits for power, or another AC of the group is running
- the room is set to cool, dry, fan only or off, a window opens, or the outdoor temperature is below the AC's minimum
- someone switches the AC off, which RoomMind never undoes

The time starts again only after the room heats again. It does not work with a main device, an action script or **One mode for all**, because those follow the rooms' modes. **It can use more energy and keep rooms slightly warmer.** Compare the statistics before and after, and switch it off if they do not improve. Whether the AC really runs at low power depends on the device: many ACs do not report it.

## Vacation Mode

`Settings → Vacation Mode` lowers every room until the end date, or until you switch it off. `switch.roommind_vacation` does the same from automations.

| Where | Field | Empty means |
|---|---|---|
| House | Setback temperature (heating) | Always has a value |
| House | Maximum temperature (cooling) | Each room's eco cooling |
| Room (`Room → Presence`) | Heat to | The house's setback temperature |
| Room | Cool to | The house's maximum temperature, or else the room's eco cooling |

The cooling temperature is never below the heating one. The room's night setback still applies on top. A room that ignores presence follows vacation too. A manual override, a manual heating or cooling mode and the pet temperature come first.

**Cooling during vacation** switched off means that no room is cooled, however hot it gets. Heating goes on, and so does drying: against mold and, in rooms where you switched it on, for humidity comfort.

### Raise Against Mold

A cold empty room can have damp walls even when its air is not humid. `Raise against mold` (0-3 °C, 0 = off) heats such a room more during vacation:

- It starts after the estimated wall humidity has been 75% or higher for 60 minutes. It ends after 60 minutes below a lower limit: 75, minus 3 for each degree of the raise, minus 1. With 2 °C that is 68%.
- It only changes the heating target. Radiators, ACs, boiler, windows and the power budget work as always, next to the dehumidifier.
- It needs mold detection or prevention to be on, a humidity sensor and an outdoor temperature. Without an outdoor temperature the wall humidity is only a guess, and nothing is raised.
- It ends at once with the vacation, an override or the pet temperature. After a restart of Home Assistant the 60 minutes start again.

The wall humidity is an estimate, not a measurement. The room page shows the raise next to the target.

### Dehumidifier During Vacation

Nobody empties the tank of an empty house. Optional fields keep a dedicated dehumidifier short, under `Dehumidifier → Appliance protection and power`:

| Field | Meaning | Empty means |
|---|---|---|
| Start: wall humidity (65-90%) | A mold run starts once the wall has been there for the sustained time of mold prevention. It stops at the stop figure, at night too | Starts and stops as always |
| Stop: wall humidity (45-89%, below the start) | The run ends here, after its minimum run | 5 points below the start |
| Max minutes per day (0-1440) | No more than this per day. 0 = never starts by itself. Otherwise at least the minimum run time, and never less than 20 | No limit |
| Start times (up to 24, local time) | Runs start only at these times, see below | Any time |
| Longest cycle (20-1440 min, at least the minimum run time) | A run from a start time ends after this long | 60 minutes |

- They apply only during vacation and with the device in **Auto**. With a start, a daily maximum or a start time set, humidity comfort is ignored and only mold counts, so mold prevention has to be on.
- Without start times, the start can only narrow what mold prevention asks for. It never starts a run that prevention would not.
- The minutes count every run of the day, also laundry and runs by hand. No run starts with less than a minimum run left, and a running one keeps its minimum run. The count starts over at midnight and survives a restart.
- The limit holds with a critical wall too. From there on only `Raise against mold` helps, and your mold notifications still arrive. The AC's Dry mode does not take over.
- Laundry drying, runs by hand, the full tank, windows and the minimum times work as always. After the vacation the ordinary rules return by themselves, and a device in **Manual** stays there.

**Start times.** With one or more times set, the device runs in cycles and never starts in between:

- At each time RoomMind looks at the wall in that moment. At the start figure or above (65% when empty) the device starts at once, without the sustained time and also where prevention itself would still wait. Below it, that time is skipped.
- The cycle ends at the stop figure, after the longest cycle, at the daily maximum, or as soon as the device stops for any other reason (full tank, window, by hand, power overload). What is left of it is lost.
- A time is skipped, not made up for, with an unreachable device, a full tank, an open window, a device switched off by hand in the last hour or running by hand, or no minutes left for the day. Dry air (5 points below the room's humidity target) skips it too.
- A start may come up to 15 minutes late: right after a restart of Home Assistant, while a sensor gives no reading, during the minimum off time or while the power budget is used up. After that the time is skipped. The wall still counts as it was at the start time, or at its first reading after it: one that rises above the start figure during the wait does not start the device. Times and cycles are saved, so a restart neither repeats a start nor makes a cycle longer.
- When the clocks go forward, a time in the missing hour comes one hour later by the clock. When they go back, a time in the repeated hour counts once, the first time.
- A time during a running cycle does not make it longer.
- A time in the room's quiet hours works too, with the quiet speed.
- When the vacation ends during a cycle, the ordinary rules take over.

Example, two short cycles a day: start `68`, stop `65`, daily maximum `120`, start times `09:00` and `18:00`, longest cycle `60`.

To go back to an older version of RoomMind, empty these fields first.

## Pet Comfort Mode

`Settings → Presence → Pet Comfort Mode` (off by default). When everybody has left but the pets are home, rooms keep a pet temperature instead of eco or off. With the mode off, presence works as before.

| The house is | When | Rooms use |
|---|---|---|
| Occupied | At least one tracked person is home, or the delay is still running | Schedule, profiles, comfort, night mode |
| Pets only | Everybody out for the whole delay, pets home | The pet temperature |
| Empty | Everybody out for the whole delay, pets out for as long | The away action (eco or off) |

Without presence detection, or without anybody selected there, the mode only works during vacation.

A person whose state is `unknown` or `unavailable` never counts as away. If that happens while the house was certainly empty, for example during a restart, the absence is held for 30 minutes and then ends.

### Are The Pets Home?

- **Always**: for pets that never leave the house.
- **Ask entities**: one pet at home is enough. For each entity you can list the states that mean "at home"; empty means `on` and `home`. If no pet is seen and an entity cannot be read, either the pets count as home (default) or the last certain reading stays. Readings can also expire after some hours. Without any certain reading the pets count as home.
- **I set it**: a switch in the settings, also available as `switch.roommind_pets_home` for automations.

### Temperatures

The house has one heating and one optional cooling temperature. Each room can have its own, or take no part and behave as in an empty house (`Room → Presence`). The cooling temperature is kept at least 2 °C above the heating one. Without a cooling temperature the room's eco cooling applies, or no cooling when the away action is `Turn off devices` (during vacation eco cooling always applies: the cooling settings of Vacation Mode are for rooms without a pet temperature).

At night the temperature stays the same (default), follows the schedule, or moves to a separate night temperature during the room's night times. The room's normal night setback is never added on top.

### What Comes First

| Situation | What applies |
|---|---|
| Manual override or a manual heating/cooling temperature | The manual request. With `Absence stops override` on, the override pauses and the pet temperature applies |
| Room or climate control switched off | Stays off |
| Open window, power budget, compressor and boiler protections | Work as always; pets never bypass them |
| `Ignore presence` in a room | The room keeps its schedule; the pet temperature only applies during vacation |
| Vacation | Pets as detected, always home or always away, as you choose. With pets home their temperature replaces the vacation one, without a delay |
| The room has its own list of people and they are out while others are home | The ordinary away action |
| Somebody returns | Normal temperatures at the next control cycle |

The delay (30 minutes by default) starts when the last person leaves, survives restarts and also applies to rooms that take no part.

**Expected return** (optional) takes an `input_datetime` or a timestamp sensor. The planner then heats ahead for the normal temperature; the displayed target changes only when somebody is back.

**Priority** rooms go first when the power budget cannot serve every room. They are also the ones watched by the optional alerts: too cold, too warm, not reacting, no temperature reading, no working device. Notifications must be switched on in `Settings → Notifications`; the alerts use the recipients there, including those set to "only when home", because nobody is.

### Entities

They exist only while the mode is on: `sensor.roommind_occupancy_mode` (with the end of the delay as attributes), `binary_sensor.roommind_pets_present`, `binary_sensor.roommind_pet_comfort_active` and, with "I set it", `switch.roommind_pets_home`. The target temperature sensor of each room also shows its pet temperatures.

The analysis page shows how long the pets were alone, how the room was kept and, with a power sensor on the AC, the energy it used. This is comfort control, not a safety device: use a separate alarm if a failure could harm an animal.

## Adaptive Comfort

`Settings → Adaptive comfort` (off by default). The same air temperature can feel colder on a grey day than on a sunny one, and colder still when the outside walls are cold. With this on, RoomMind raises the heating target of a room by a few tenths of a degree when that is likely. It is an estimate from the weather, not a measurement of how you feel, and not PMV/PPD or any certified comfort index.

Your saved targets never change: the room page shows your target, the raised one and why. The target temperature sensor shows `base_heat_target` and `adaptive_comfort_offset` while the target is raised.

### What It Looks At

| Part | On by default | From |
|---|---|---|
| Missing sun | Yes | The weather entity of `Settings → Sensors` (cloud cover, or its condition), or an optional cloud cover sensor (%) or irradiance sensor (W/m²) under *Advanced*. The sun position comes from the Home Assistant location. |
| Cold walls | No | The outdoor temperature, or a wall temperature sensor on the inside of an outside wall (per room). |
| Forecast | Yes | The hourly forecast of the weather entity, so predictive control plans with the coming clouds. Hours further ahead count less. |

The missing sun counts only while the sun is up, and less with the covers closed. When both parts apply they are not simply added, because they describe partly the same feeling. Without any sky reading the missing-sun part stays at zero.

### When It Applies

Only while a room is heating towards its comfort temperature (schedule, profile or comfort). Never in eco, vacation, away, night setback, with Pet Comfort Mode's pet temperature, with a window open, with a manual override or a manual mode, with the room in cool, dry, fan only or off, or while mold prevention acts. It never cools and never touches the thermal model or the measured temperatures.

### Settings

| Setting | Where | Default |
|---|---|---|
| On / off | House | Off |
| Largest increase | House, optional per room | 1.0 °C (0–1.5) |
| Missing sun, cold walls, forecast | House | On, off, on |
| Smoothing, largest change per hour, smallest step | House, *Advanced* | 45 min, 0.5 °C/h, 0.1 °C |
| Like the house / on / off | Room | Like the house |
| Sensitivity | Room | Normal (low 0.5×, high 1.5×) |
| Windows face | Room, one or more sides | Auto: the cover directions, otherwise an average room |

Changes are smoothed and move in steps of 0.1 °C. If the weather stops reporting, the increase fades out instead of dropping at once.

- A room with windows on several sides, such as an open space facing east and west, takes the average of those sides: the morning sun counts on one, the afternoon sun on the other.
- A wall temperature sensor replaces the estimate. A wall that is always cold therefore raises the target on mild days too: lower the room's sensitivity if that happens.
- In a room with heating and cooling targets closer than 1 °C, the cooling target moves up with the heating one, so the two never cross.
- With *Pre-heat / pre-cool before schedule blocks* off for a room, predictive control keeps the present increase for its whole horizon instead of following the forecast.

### What To Expect

The coefficients are starting values, not values validated on real people. As a guide: on a fully overcast December noon an average room gets about +0.4 °C, a clear day nothing. Start with the default maximum and the cold walls part off. Use *Sensitivity* for a room that still feels cold or too warm, and compare the energy used in the analysis page, which shows the base target, the cloud cover and how long the target was raised.

## Cold Room Alert

Each room can send an alert when it stays below a temperature (default 15 °C) for a time (default 30 minutes). It also alerts when the room has no usable reading for that time, or when its sensor has not reported for 6 hours. Set both in the room's sensors; 0 °C turns the alert off.

- It works whether or not anything may heat the room: also with climate control off, a blocked boiler or a room waiting for power.
- It uses the recipients and the on/off switch in **Settings → Notifications**. Without a recipient, the alert appears in Home Assistant only.
- It repeats every 12 hours while the problem lasts. It ends once the room is 0.5 °C above the limit, or reports again.
- The times start again with Home Assistant.

**It only informs. It does not heat, and it is no frost protection.**

## Heating Statistics

The **System** view under **Trends** covers the last 7, 14, 30 or 90 days, including today, and compares them with the same number of days before. Recording starts with the first version that has this page. Earlier days cannot be added.

| Figure | Meaning |
| --- | --- |
| Blocks | Times when at least one AC of a compressor group is set to heat. An AC without a group has its own figures. Handovers of up to one minute do not end a block. |
| Typical length and pause | Medians, and how many are under 20 minutes. An unknown start, end or pause does not count. |
| Time with two or more ACs | Share of the block time. |
| kWh per degree day | Base 20 °C. Uses only complete days on which at least 80% of the day was recorded, including the outdoor temperature and the power of every AC in the group. |
| Measured AC energy | All readings from the AC power sensors, including cooling and drying, with the cost if an energy price is set. |
| Missing warmth | How far rooms were below their target on average. Rooms that are warm enough count as 0. Open windows, rooms forced off and rooms without control are left out. |
| Waiting time | Added up over the rooms: for power, for the minimum off time, for the larger start difference and for a full outdoor unit (its most running ACs). |
| Source changes | Changes between AC and radiators. Using both does not count. |
| Boiler on | How long the boiler entity reported on, and how often it was switched on. |

You can also see each day as a chart or table, the devices' runs during one day, the comfort of each room, and changes to the main heating settings.

- **Blocks are not compressor starts.** The compressor can stop and start within a block. Fewer blocks do not always mean less energy.
- RoomMind does not measure gas, burner starts or water flow. **The page is not a safety check.**
- Change one thing at a time and compare at least 7 days with similar weather, targets, schedules and boiler use. Check energy and missing warmth together.
- The list of changes does not include schedules, temporary targets or changes outside RoomMind, such as a moved sensor. Note them yourself.
- Breaks of up to 10 minutes, such as a restart, do not end a run. Longer ones are shown as not recorded.
- Data is kept for 180 days in Home Assistant's `.storage/roommind_statistics`. It is saved every 15 minutes, when RoomMind is unloaded and when Home Assistant shuts down normally. If the file cannot be read, RoomMind does not overwrite it, and new data is not saved until a restart.

### Cost Of Heat

The statistics page estimates what a kWh of heat costs from the boiler and from the ACs, and the COP at which both cost the same. Set these under **Settings → Heating system**: the electricity price, the gas price per m³, the energy of the gas (10.69 kWh/m³ by default; check your bill), the real boiler efficiency on that basis, and the AC's COP at 7 °C and at -7 °C. Use the full variable prices with taxes.

- Without a value, nothing is assumed: the page names what is missing.
- Between the two COP values the COP is interpolated. Below -7 °C there is no estimate, and above 7 °C the COP at 7 °C is used.
- A difference of 5 % or less is shown as about the same.
- **It is an estimate only.** It never changes the heat source. It does not count the boiler's own electricity, and data sheet COPs leave out real losses such as defrosting.

### Outdoor Sensor Warning

When the first AC starts, RoomMind compares the outdoor temperature 12 minutes before, at the start and 12 minutes after. A start is suspicious if the temperature drops by at least 1 °C and by at least 1 °C more than in the 12 minutes before. If at least 3 of the last 8 checked starts, and at least half of them, are suspicious, the page and a Home Assistant repair show a warning.

It is only a hint: the weather can cause it too, and a badly placed sensor can go unnoticed. RoomMind does not correct the readings or change its control because of it. The warning goes away after enough normal starts. Choosing another outdoor sensor in RoomMind clears the checks.

## AC Efficiency And Heating Recovery Diagnostics

Rooms whose AC has a power sensor get an `AC Efficiency` sensor. It only informs: RoomMind never uses it to control a device.

Thermal response is measured between reports from the external room sensor. Each window lasts 15 to 30 minutes and needs at least three reports. A window is discarded when:

- the mode or target changes, or a room window is open or recovering
- the room sensor is missing, invalid, or silent for more than 15 minutes
- the AC is not physically in the same mode, or it reports defrosting

| Attribute | Meaning |
| --- | --- |
| `thermal_rate_c_per_h` | Average response over the last complete window. Negative means the room moved the wrong way. Empty means there is no valid window. |
| `learning_samples` | Number of learned windows for the current mode. It restarts from zero with Home Assistant. |
| `ac_efficiency_evidence` | `sufficient` when the last window could be compared with at least 12 earlier ones. Otherwise `insufficient`. |
| `heating_recovery` | For each AC: `state` (`inactive`, `confirming` or `active`), `offset_k`, and the reason and temperature gap when the last recovery ended. |

### Heating Recovery

If an AC stops because its own sensor is warmer than its setpoint while the room is still at least 1°C too cold, RoomMind can raise the setpoint for a while. This needs the `AC sensor offset` setting, an external room sensor, and either `hvac_action` or an AC power sensor. The temporary offset is never learned.

The stall must last 10 minutes, because a cloud power sensor can still show 0 W for 5 minutes after the AC restarts. Each further increase needs another 10 minutes. With the power budget on, each increase must fit the available power, which is then reserved like an AC start.

- **Gap up to 8°C between the two sensors:** the offset follows the gap, up to 6°C.
- **Gap above 8°C and up to 12°C:**
  - The room sensor must have reported in the last 30 minutes.
  - The offset rises in steps of up to 2°C. It stops once the setpoint is about 1°C above the AC's sensor, and never exceeds 10°C in total.
  - If the last step did not raise the AC's setpoint, there are no more steps.
- **Gap above 12°C:** there is no recovery.

Once a recovery has gone above 8°C, the room must warm by 0.2°C within 30 minutes. Each such rise, and each step of at least 1°C beyond the offset that last got its own response time, gives it another 30 minutes. If the gap returns to 8°C or less, the offset is limited to 6°C again, but the check continues until the recovery ends.

| `last_end_reason` | Meaning |
| --- | --- |
| `near_target` | The room is within 0.5°C of its target. |
| `no_room_response` | The room sensor reported, but the room did not warm enough. Recovery above 8°C pauses for one hour; recovery up to 8°C is still allowed. |
| `room_sensor_silent` | There were too few room reports to judge. There is no pause, but another step needs a recent report. |
| `gap_over_limit` | The gap went above 12°C, or above 8°C during a pause or without a usable report time. |
| `head_below_room`, `invalid_reading`, `ineligible` | The AC's sensor reads below the room, a reading is missing or invalid, or another RoomMind rule excludes the AC. |

A report proves that Home Assistant received a value, not that it was measured again. Pauses and recoveries are lost on restart.

The state stays `normal` when there is not enough evidence, so check `ac_efficiency_evidence` before reading it as a healthy AC. `possible_issue` needs two low windows in a row at comparable power. Low power alone never causes it.

Limits:

- The margin covers room sensors that report in steps of up to 0.2°C.
- A cloud integration can republish an old value, which then looks like a new report.
- Defrosting is visible only if the AC reports it in `hvac_action`.
- `active` recovery means RoomMind holds a temporary offset. It does not prove that the AC changed its setpoint or restarted its compressor.

Before 1.15.0, `thermal_rate_c_per_h` compared two control cycles and `learning_samples` counted only rising readings. Review any template or automation that uses either attribute.

## Power Budget And AC Starts

With the power budget on, RoomMind starts an AC or dehumidifier only if the house has enough free power. House meters and AC power readings lag behind, so RoomMind keeps the expected power of each new start reserved.

- **When it begins:** when RoomMind sends a start command that the budget admitted, or sees the device turn on by itself, for example from a remote control. An AC that becomes unavailable and comes back is not a new start.
- **When it shrinks:** when the AC's own power reading changes after the start, the house meter's value changes after that, and the house power has risen since the start. A meter that only publishes the same value again does not count. This needs an AC power sensor. With several open starts, or a reserved drop (see below), RoomMind cannot tell whose power the meter shows, so each start keeps what is still reserved.
- **When it ends:** after 10 minutes at most. It ends after 2 minutes if the device never turns on, or 2 minutes after RoomMind last saw it on.
- **After a suspension:** while an AC is suspended and for 10 minutes afterwards, each new start waits until the meter's value changes after the previous start. If the value stays the same, the wait ends when the previous start's reservation ends. Manual starts through RoomMind wait too. At other times, several devices can start together if they fit.
- **When a running AC pauses:** its compressor can stop and start again while the AC stays on. If the house power suddenly drops while an AC stays on, the freed power stays reserved for up to 10 minutes. It is released sooner if all ACs turn off.
  - A drop is at least 400 W, measured against the last 3 minutes. Power explained by a device that RoomMind manages and that turned off in those 3 minutes is left out.
  - If all those ACs have a power estimate, no more than their total is reserved.
  - If the house power rises again and there are no open starts, the reserved drop shrinks by the same amount.
  - Slow declines are not reserved, so several ACs can run together when there is enough power.
- **When a paused AC's setpoint goes up:** an AC that is on in heat but not running (its `hvac_action` is not heating, or, without an action, its power reading is under 100 W) restarts its compressor when its setpoint rises. That rise waits like a start while another start is not in the meter yet, at most 5 minutes each; several paused ACs raised together go one after another. It is not reserved. RoomMind sends a refused setpoint again in the next cycle. A setpoint you change by hand in a room without RoomMind's control fails with "try again in a few minutes" instead. ACs without an action and without a power sensor are not held.
- **Rooms with several ACs:** each AC's start is reserved on its own and adds to the room's other pending starts; a second AC of the room waits for the meter like any other start.

`power_budget_reason`, an attribute of the room's comfort score sensor, shows why a start was refused in the latest control cycle. It is empty when none was refused:

| Value | Meaning |
| --- | --- |
| `insufficient_power` | Not enough free power after all reservations, including drops |
| `manual_priority` | A room that a person changed is waiting for power and goes first |
| `start_in_progress` | The meter's value has not changed since another start |
| `reading_stale` | The meter has not reported for more than 3 minutes |
| `reading_missing` | The meter has no valid value |
| `estimate_missing` | The AC has no nominal power and not enough history |

`sensor.roommind_reserved_power` now shows only the power subtracted from the available power. Before 1.17.0 it also included running devices, which the meter already counts. Check any template or automation that uses it.

**Manual requests:** with the power budget on, a room goes before all others, occupied rooms included, when a person:

- changes its temperature in `auto` mode, or turns it on from `off` to `auto`;
- sets an override in the RoomMind panel or through the older override climate entity.

If the room must wait for power, other new starts wait too, dehumidifiers and heating recovery increases included, even if they need less power. Devices that are already on keep running, and every power, window, suspension and compressor limit still applies. The earliest request goes first.

The priority ends when the room's AC is on, the request is changed or cancelled, or the room needs no heating or cooling. It lasts at most 30 minutes after the latest request, and is lost on restart. A room that cannot start for another reason, such as an open window or compressor protection, does not hold back the others.

The change must come from a Home Assistant user or through Home Assistant's HomeKit Bridge. Home Assistant automations that run by themselves get no priority. An external tool that signs in as a user counts as that user. HomeKit does not say who made a change, so an Apple Home automation counts as a manual request too. Choosing `heat`, `cool` or `dry` directly still starts the AC at once or fails with an error, so it creates no waiting request. That direct start must also wait behind an earlier request.

**AC capacity priority:** in the room's heat source settings, **AC capacity priority** (`capacity_priority`: low, normal, high; default normal) decides which room gets the next AC start when an outdoor unit's most running ACs or the power budget allow only some. It only orders starts: a running AC is never stopped for a higher room, and every power, stagger, window and compressor limit still applies. An optional entity (`capacity_priority_entity`, a schedule, input_boolean or binary_sensor) makes the room high while it is on; when it is unavailable, the configured priority applies. A room that waits for the outdoor unit's limit or for power moves up one step every 45 minutes, up to above high; then the longest waiter goes first, so no room waits for ever. The wait ends when the room's AC runs, or 10 minutes after it stops waiting. RoomMind never changes the priority by itself. The room's `capacity_priority` (base, effective, waiting minutes, reason) is in its live data.

**Room order:** after manual requests and the AC capacity priority, the room furthest from its target, in the direction it needs, goes first. A warm room no longer goes before a cold one when both need heat. Occupied rooms still come first. A refused room slowly moves up, by at most as much as 1 °C of extra difference. The order also applies without the power budget. It can then change the order of commands and, with compressor groups, which room starts first.

**Limits**

- The budget limits new starts. It does not turn off running devices or limit their power.
- Each room counts as one load for its grants. In rooms with several ACs, each AC's start is reserved on its own; the meter does not shrink a start of several ACs.
- A running AC's compressor can always start again. The reserved drop only makes other starts wait. It does not cover a restart after 10 minutes, a slow decline, or a drop hidden by another load that turns on, or by a managed device that turns off.
- The meter cannot tell an AC from an oven. When another large load turns off, starts can wait for up to 10 minutes without need. When another load turns on, the reserved drop can shrink too early.
- Direct starts from a remote control, the AC's app or another automation are reserved only once RoomMind sees them. It cannot refuse them.
- Reservations, including drops, are not saved. After a restart, devices that are already on are not counted as new starts, even if they have just started.
- If the stored setting `power_budget_unavailable_behavior` is `allow`, starts are not limited while the meter has no valid reading. The default, `boiler`, refuses them.

### Outdoor Unit Limit

**Most power of the outdoor unit** (`max_power_watts`, under **Advanced** in each compressor group; 0 turns it off) caps the reservation of each AC in the group. It only lowers a single AC's reservation; the reservations of several ACs still add up.

Version 1.23.0 also assumed that units on one outdoor unit draw no more together than this limit, and let a second unit start with almost nothing reserved. That was wrong: in one home three units drew about 3.5 kW together and the supply tripped. Since 1.25.0 the limit no longer does that. Leave it at 0 unless an AC's learned estimate is clearly too high.

When a room waits only because the group already runs its **Most heads running together** (`max_active_members`) while the power budget would allow the start, the room says so (`compressor_protection_detail: cap_only`), and the statistics count it as waiting for a full outdoor unit. RoomMind never raises the limit; whether the unit supports more ACs is your call.

### Power Measured On The House Meter

An AC's own power reading can be far off. When an AC starts while no other AC runs or starts, RoomMind measures how much the house meter rises in the next 5 minutes. After 3 such starts, a room's heating reservation is at least the higher of these rises plus 10 %; the outdoor unit limit never lowers it. The room shows the source as "measured on the meter". The last 10 starts per room are kept.

Another appliance switched on during those 5 minutes makes a rise too high, which only makes the reservation safer.

### Overload Protection

**Switch off an AC on overload** (`power_overload_shedding`, under the power budget; on by default) acts when the meter shows the house above the limit in two new readings in a row, at least 30 seconds apart:

- The AC that started last is switched off for 5 minutes, also within its minimum run. You get a notice.
- The next AC is switched off only after two more readings above the limit.
- Stale or missing readings switch nothing off.

It cannot catch a peak shorter than the meter's update interval, about a minute for many meters. Overload is detected only with a power sensor in **consumption** mode: an **available** reading below zero counts as invalid.

## Suspending An AC (Load Shedding)

`roommind.suspend_device` keeps one AC off until it is resumed or the suspension expires. It does not change the room's mode, targets, schedule or overrides. Other devices in the room keep working.

```yaml
action: roommind.suspend_device
data:
  entity_id: climate.living_room_ac  # the physical AC, not the RoomMind room
  source: home_assistant
  reason: load_shedding
  min_duration: "00:05:00"
  expires_in: "01:00:00"
  urgent: true
response_variable: result
```

```yaml
action: roommind.resume_device
data:
  entity_id: climate.living_room_ac
  source: home_assistant
  reason: load_shedding
response_variable: result
```

| Field | Default | Meaning |
| --- | --- | --- |
| `source`, `reason` | `reason: load_shedding` | Together with the AC, they identify one suspension. Use lowercase letters, numbers and underscores. `source` is a label, not a permission. |
| `min_duration` | none | An earlier resume waits until this time has passed. |
| `expires_in` | 1 hour | Ends the suspension if nothing renews it. From 5 minutes to 24 hours. |
| `urgent` | `false` | Turns the AC off before the compressor's minimum run time is over. |
| `allow_fallback` | `false` | Lets radiators and the boiler take over if no other AC is available in the room. |

**How it behaves**

- Only an AC configured in RoomMind, with an `off` mode, can be suspended. Home Assistant users need permission to control it.
- While suspended, RoomMind sends the AC nothing but `off`. This includes manual commands, drying and compressor group wake-ups. Manual changes are still saved and apply after the suspension.
- Repeating the action renews the suspension. It never shortens it, and the stricter options apply.
- Resuming removes only the suspension with the same AC, source and reason. It never starts the AC. The next cycle checks the target, schedule, presence, windows, power budget and compressor again.
- Without `urgent`, RoomMind respects the compressor's minimum run time, unless a window is open or the room is forced off. The minimum off time always applies to compressor groups.
- Without `allow_fallback`, the room keeps the heat source it had at the start, and the suspension creates no new boiler demand. If the source was unknown, for example because the room was idle, RoomMind does not use the boiler in that room. Radiators that were already heating keep heating. **The room can get cold, so plan for frost.**
- The thermal model, radiator afterglow and AC sensor offset do not learn from the room while its AC is suspended.
- Suspensions survive a restart. One that has expired stays active for the first 5 minutes after startup, and the compressor group waits its minimum off time again.

**Response**

| Action | `status` | Other values |
| --- | --- | --- |
| `suspend_device` | `created` or `renewed` | `stop_state`: `confirmed`, `waiting_min_run`, `pending` or `stop_failed` |
| `resume_device` | `released`, `pending` or `not_found` | `pending_until` when the minimum duration is not over |

Both also return the `holds` that remain. `confirmed` means Home Assistant shows the AC as off. It does not prove that the power has dropped, so check your meter too. `stop_failed` means the AC is still on after three attempts. The suspension stays active and Home Assistant shows a repair.

If a suspension cannot be saved, the action fails. RoomMind still tries to turn the AC off, but the suspension is lost at the next restart. If a release cannot be saved, the AC stays suspended.

`binary_sensor.roommind_<room>_energy_suspended` is on while an AC in the room is suspended. Its attributes list the suspensions, what the room is asking for, and in `blocked_by` why it is not being delivered.

**Limits**

- This does not replace electrical protection. Keep an independent way to turn the AC off if the action fails, and check the result.
- A remote control, the AC's own app or another automation can still turn the AC on. RoomMind tries to turn it off a few times, then reports it.
- A compressor group action script can also start devices. RoomMind cannot check what it does.
- Without the power budget, RoomMind has no power limit when a suspension ends.
- Starting one AC at a time after a suspension needs the power budget. Without it, release the ACs one at a time, a few minutes apart.
- Versions before 1.16.0 ignore saved suspensions. Resume every AC before you downgrade.


## Comfort Score

The comfort score starts at 100 and loses points for each condition that makes a room less comfortable: temperature away from the target, humidity away from its target, an open window, mold risk or stale air, and active anomalies.

It also looks at the last 3 hours, but only the time when the room is meant to be at its target. Time with a window open or the room turned off does not count.

- **Time outside the comfort range:** the share of those hours spent more than 0.5 °C below the heating target or above the cooling target. This costs up to 20 points. A room that sat cold for two hours and has just warmed up is no longer shown as perfect.
- **Steadiness:** how much the temperature swings since the target last changed or the room last stopped counting, for example a window open. A warm-up after a schedule change or an airing does not count as a swing. This costs up to 10 points.

A reading that the sensor stopped sending, or that RoomMind holds during a short dropout, is not added. Both need at least an hour of history. Until then they show as not known and cost nothing. The history is kept in memory, so it starts over after a restart.

Apart from the score, RoomMind shows:

- **Target:** whether the temperature reached the target, and by how much it is off.
- **Data quality:** how far the score can be trusted.
  - **Reliable:** the room has its own temperature sensor, it reports regularly, and there is enough history.
  - **Limited:** the temperature comes from the thermostat or AC itself, the room sensor has not reported for 2 hours or dropped out, or there is less than an hour of history.
  - **Insufficient:** there is no room temperature at all.

  A missing humidity sensor is named, but does not lower the data quality.

The room card adds "limited data" to the score when the data quality is not reliable. The comfort score sensor has the `data_quality`, `data_quality_reasons` and `target_status` attributes.

RoomMind does not compute an operative temperature, and does not use surface temperatures, because it does not measure them.
