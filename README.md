# RoomMind

[![HACS Default](https://img.shields.io/badge/HACS-Default-orange.svg)](https://github.com/hacs/integration)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2026.2%2B-blue.svg)](https://www.home-assistant.io/)
[![License](https://img.shields.io/github/license/giuseppe99barchetta/roommind)](https://github.com/giuseppe99barchetta/roommind/blob/main/LICENSE)
[![Tests](https://github.com/giuseppe99barchetta/roommind/actions/workflows/ci.yml/badge.svg)](https://github.com/giuseppe99barchetta/roommind/actions/workflows/ci.yml)
![Coverage](https://raw.githubusercontent.com/giuseppe99barchetta/roommind/python-coverage-comment-action-data/badge.svg)
[![GitHub Release](https://img.shields.io/github/v/release/giuseppe99barchetta/roommind)](https://github.com/giuseppe99barchetta/roommind/releases/latest)

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/ciuse99)

**Intelligent room climate control for Home Assistant** - self-learning thermal model, proportional valve control, and a dedicated management panel.

![Dashboard](docs/images/page-dashboard.png)

## Features

- **Self-Learning MPC** - Per-room thermal model (Extended Kalman Filter) that learns your home's heating/cooling behavior over time. Automatic fallback to on/off control while learning.
- **Proportional Valve Control** - TRVs receive calculated setpoints instead of simple on/off, producing smoother temperature curves with less overshoot.
- **Solar Gain Awareness** - Estimates solar irradiance from sun position and weather data. The model learns each room's solar response and reduces unnecessary heating.
- **Multi-Scheduler** - Multiple `schedule.*` entities per room with selector switching via `input_boolean` or `input_number`.
- **Manual Override** - Boost, eco, or custom temperature with configurable duration and instant UI feedback.
- **Presence Detection** - Link `person.*`, `device_tracker.*`, `group.*`, `binary_sensor.*`, or `input_boolean.*` entities globally or per room. Eco temperature is used when all assigned persons are away.
- **Ignore Presence per Room** - Rooms can opt out of presence detection to always follow their schedule.
- **Pet Comfort Mode** - When everyone is out but your pets are home, rooms keep a temperature for them instead of eco or off, after a delay you choose. Optional; see the [guide](docs/control-and-devices.md#pet-comfort-mode).
- **Adaptive Comfort** - On grey or very cold days a room can feel colder than its thermometer says. RoomMind can then raise the heating target a little (at most 1 °C by default), only in comfort periods. Your own targets stay as they are. Off by default; see the [guide](docs/control-and-devices.md#adaptive-comfort).
- **Vacation Mode** - Setback temperature with end date, for the house or per room, for heating and cooling. Cooling can stay off, and a room can be heated a little more when its walls get too damp. See the [guide](docs/control-and-devices.md#vacation-mode).
- **Window/Door Pause** - Pauses climate control when windows or doors are open, with configurable open/close delays.
- **Mold Risk Detection & Prevention** - Surface humidity estimation using the DIN 4108-2 method. Configurable notifications and automatic dehumidification (dedicated dehumidifier or AC DRY) to prevent mold growth; prevention never heats (only Vacation Mode can raise the heating target, if you allow it). Dedicated dehumidifiers wait once the air is dry enough, run at night only for a serious risk, offer a timed laundry drying mode (`roommind.start_laundry`), can be limited [during vacation](docs/control-and-devices.md#dehumidifier-during-vacation) and show why each run started and stopped.
- **Automatic Blind/Cover Shading** - Smart cover deployment based on predicted solar overheating. Includes night close, manual override detection, and cover schedules.
- **Valve Protection** - Periodic cycling of idle TRV valves to prevent seizing and calcification.
- **Heat Source Orchestration** - Rooms with both TRVs and ACs automatically route heating demand to the most efficient device based on temperature gap and outdoor conditions.
- **Compressor Group Protection** - Define groups of climate devices sharing an outdoor compressor. Enforces minimum run and off times to prevent short-cycling.
- **Fan-only & Setback Idle Modes** - AC and heat pump devices can switch to fan-only or setback mode instead of turning off, keeping air circulation or low-load operation active.
- **Per-Device Setpoint Mode** - Choose proportional (boost setpoint) or direct (exact target) control per device for optimal results with different hardware.
- **Separate Heat/Cool Targets** - Independent comfort and eco temperatures for heating and cooling in auto mode, creating a natural dead-band.
- **Per-Room Climate Toggle** - Disable climate control for individual rooms while keeping other rooms active.
- **Outdoor Areas** - Mark rooms as outdoor (e.g. balcony) to disable climate control while keeping monitoring.
- **Analytics Dashboard** - Temperature charts with heating power, solar irradiance, and model predictions over 24h to 90 days.
- **Heating Statistics** - How often and how long the heating runs, its energy use, comfort and waiting times, compared with the period before, and an estimate of what heat costs from gas and from the ACs.
- **Heat Source By Hand** - Choose radiators, air conditioners or both for the whole house or one room, for a time or until changed; the boiler's safety rules still apply.
- **Boiler Support Valves** - Let the boiler open radiators you choose, up to a room temperature, when a room asking alone cannot start it. Off until you set a temperature.
- **Stopped Boiler Alert** - A notification when rooms wait for heat and the boiler stays off, by default for 6 hours.
- **Cold Room Alert** - A notification when a room stays cold or has no usable temperature, whatever the heating is doing. It only informs.
- **Mobile Ready** - Responsive layout with HA-native toolbar for the companion app.
- **Multilingual** - English, German, and French, auto-detected from your HA language setting.

## Installation

[![Open your Home Assistant instance and open RoomMind inside HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=giuseppe99barchetta&repository=roommind&category=integration)

### HACS (Recommended)

1. Open HACS in Home Assistant
2. Search for "RoomMind" and install
3. Restart Home Assistant
4. Go to **Settings > Devices & Services > Add Integration > RoomMind**

### Manual

1. Copy `custom_components/roommind/` to your `config/custom_components/` directory
2. Restart Home Assistant
3. Go to **Settings > Devices & Services > Add Integration > RoomMind**

### Testing a feature branch

HACS normally follows the repository's default branch; it does not install an
arbitrary Git branch with `git pull`. To test `feature/native-hybrid-heating`,
create a prerelease tag from that branch, enable prereleases in the RoomMind
HACS repository, and select that tagged version. The tag source archive includes
the committed `custom_components/roommind/frontend/roommind-panel.js` bundle.

For an untagged local test, build first with `cd frontend && npm ci && npm run
build`, then copy the complete `custom_components/roommind/` directory to Home
Assistant. Do not copy only the Python files.

## Quick Start

After installation, RoomMind appears as a panel in the HA sidebar.

1. **Open RoomMind** from the sidebar - you'll see all your HA areas as room cards
2. **Click a room card** to open the detail view
3. **Add devices** - assign at least one thermostat or AC (`climate.*` entity)
4. **Add a temperature sensor** (optional but recommended) - enables Full Control with proportional valve control
5. **Add a schedule** - create a `schedule.*` helper in HA and assign it
6. **Set temperatures** - configure comfort (schedule on) and eco (schedule off) temperatures

RoomMind starts controlling immediately. If MPC is enabled (default), the thermal model begins learning in the background.

## Analytics

![Analytics](docs/images/page-analytics.png)

Select a room and time range (24h / 7d / 30d / 90d / custom) to view temperature history, heating/cooling power, solar irradiance, and model predictions. Export the displayed data as CSV.

## Dashboard card

RoomMind loads a room card on every dashboard; no resource needs to be added. In the dashboard editor choose **Add card → RoomMind room**, then pick the room. In YAML:

```yaml
type: custom:roommind-room-card
area_id: living_room   # the room's Home Assistant area id
name: Living           # optional
```

The card shows the room's temperature, humidity, state and target, and offers its climate mode, the room's climate control switch and a temporary Comfort / Eco / Custom override for 1, 2 or 4 hours. Changing the climate mode or the switch needs an administrator account, like in the panel.

## How It Works

### Target Temperature Priority

```
Manual Override > Vacation > Presence Away > Schedule Block > Comfort / Eco
```

With Pet Comfort Mode on and only pets at home, the pet temperature replaces the one of *Vacation* or *Presence Away*.

### Full Control vs. Managed Mode

An external temperature sensor is really where RoomMind starts to shine. It is the single most impactful addition for any room, unlocking the full potential of the thermal model, MPC optimization, and proportional device control.

| | Full Control | Managed Mode |
|---|---|---|
| **When** | External temperature sensor assigned | No external sensor |
| **How** | RoomMind decides heating/cooling/idle | Device self-regulates |
| **Setpoints** | Proportional boost (e.g. 28°C to force heating at 80% power) | Exact target sent to device |
| **Thermal model** | EKF learns room behavior, MPC optimizes | No learning, no optimization |

In **Full Control**, RoomMind dynamically calculates device setpoints based on MPC power output. Instead of sending 22°C to a TRV or AC, it might send 28°C to force the device to heat at full capacity. This solves common issues where devices with inaccurate internal sensors or built-in deadbands refuse to turn on. Each room shows its current mode ("Full Control" or "Managed") in the detail view.

### MPC Climate Control

The Extended Kalman Filter observes temperature changes and learns each room's heat loss rate, heating/cooling power, and solar responsiveness. Once calibrated (prediction accuracy < 0.5 C), the MPC optimizer plans ahead and calculates proportional power for smoother control.

Until calibrated (~60 idle + ~20 active samples), RoomMind falls back to simple on/off control with hysteresis.

For a more detailed explanation of the `Priority` slider, device types, setpoint modes, idle behavior, and smart source selection, see the [Control and Device Guide](docs/control-and-devices.md).

## Entities Created

| Entity | Description |
|--------|-------------|
| `sensor.roommind_{area_id}_target_temp` | Current target temperature |
| `sensor.roommind_{area_id}_mode` | Current mode: `idle`, `heating`, or `cooling` |
| `climate.roommind_{area_id}_override` | Manual override climate entity (controllable from dashboards, automations, voice) |
| `switch.roommind_vacation` | Global vacation mode toggle |
| `switch.roommind_{area_id}_cover_auto` | Per-room automatic cover control toggle |
| `binary_sensor.roommind_{area_id}_cover_paused` | On when manual cover override is detected |

These can be used in HA automations, dashboards, or other integrations.

## Troubleshooting

**MPC shows "learning" for a long time** - The model needs ~60 idle and ~20 heating/cooling observations. This can take a few days for rooms that heat rarely. Check progress in the Analytics tab.

**Room not heating/cooling when expected** - Check outdoor gating thresholds in Settings > Control. Default: no cooling below 16 C, no heating above 22 C.

**Thermal model seems wrong after room changes** - If you've changed insulation, radiators, or moved sensors, reset the model in Settings > Reset Thermal Data.

**Frontend not updating after update** - Hard-refresh: **Cmd+Shift+R** (Mac) or **Ctrl+Shift+R** (Windows/Linux).

## Requirements

- **Home Assistant** 2026.2+
- At least one HA area with a `climate.*` entity
- Optional: temperature sensor, humidity sensor, window sensors, weather entity, schedule helpers, person entities

No cloud services required - everything runs locally.

## Feedback & Contributing

- 🐛 **Bug reports** - [Open an issue](https://github.com/giuseppe99barchetta/roommind/issues/new?template=bug_report.yml)
- 💡 **Feature requests & ideas** - [Post in Discussions](https://github.com/giuseppe99barchetta/roommind/discussions/categories/feature-requests) so the community can vote and discuss
- 🙋 **Questions & usage help** - [Ask in Q&A](https://github.com/giuseppe99barchetta/roommind/discussions/categories/q-a)
- 📣 **Announcements** - [Follow Announcements](https://github.com/giuseppe99barchetta/roommind/discussions/categories/announcements)
