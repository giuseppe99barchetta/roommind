"""Constants for the RoomMind integration."""

import json
import time
from pathlib import Path
from typing import NamedTuple

from homeassistant.const import Platform
from homeassistant.core import Context

DOMAIN = "roommind"
# Read once at import, so an on-disk update can still be detected until restart.
VERSION: str = json.loads(Path(__file__).with_name("manifest.json").read_text(encoding="utf-8"))["version"]

# Platforms
PLATFORMS = [
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.HUMIDIFIER,
    Platform.SELECT,
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.FAN,
]

# Climate modes
CLIMATE_MODE_AUTO = "auto"
CLIMATE_MODE_HEAT_ONLY = "heat_only"
CLIMATE_MODE_COOL_ONLY = "cool_only"
CLIMATE_MODES = [CLIMATE_MODE_AUTO, CLIMATE_MODE_HEAT_ONLY, CLIMATE_MODE_COOL_ONLY]

# Override types
OVERRIDE_BOOST = "boost"
OVERRIDE_ECO = "eco"
OVERRIDE_CUSTOM = "custom"
OVERRIDE_TYPES = [OVERRIDE_BOOST, OVERRIDE_ECO, OVERRIDE_CUSTOM]
# A setpoint edit on the room climate while in AUTO is a temporary override.
AUTO_OVERRIDE_HOURS = 3

# Room modes
MODE_IDLE = "idle"
MODE_HEATING = "heating"
MODE_COOLING = "cooling"

# Schedule states
SCHEDULE_STATE_ON = "on"

# Split heat/cool defaults
DEFAULT_COMFORT_HEAT = 21.0
DEFAULT_COMFORT_COOL = 24.0
DEFAULT_ECO_HEAT = 17.0
DEFAULT_ECO_COOL = 27.0

# What set a room's targets, recorded with the history for the analytics chart; "" = profile/schedule
TARGET_REASON_OVERRIDE = "override"
TARGET_REASON_VACATION = "vacation"
TARGET_REASON_AWAY = "away"
TARGET_REASON_PETS = "pets_only"  # People's comfort corrections must not be added to these targets

# Pet Comfort Mode: starting values, not a statement about what any animal needs
DEFAULT_PET_COMFORT_HEAT = 18.0
DEFAULT_PET_AWAY_DELAY_MINUTES = 30
PET_COMFORT_DEADBAND = 2.0  # K between the pet heating and cooling targets
PRESENCE_UNCERTAIN_HOLD_SECONDS = 1800  # An absence that was certain outlives unknown trackers this long
DEFAULT_PET_ALERT_MINUTES = 60
# Vacation heating raise against mold: the estimated wall humidity that starts it, how long it has to
# last (also to end it), and the wall humidity one degree takes away
VACATION_MOLD_BOOST_RH = 75.0
VACATION_MOLD_BOOST_SECONDS = 3600
VACATION_MOLD_BOOST_RH_PER_DEGREE = 3.0
DEFAULT_BOILER_ALERT_MINUTES = 360  # rooms wait for the boiler this long: alert, 0 = off
DEFAULT_PET_ALERT_DEVIATION = 2.0  # K below the pet heating target


# Context identifier for RoomMind-initiated service calls.
# Automations can check: trigger.context.parent_id == "roommind"
ROOMMIND_CONTEXT_ID = "roommind"


def make_roommind_context() -> Context:
    """Create a HA Context tagged as originating from RoomMind."""
    return Context(parent_id=ROOMMIND_CONTEXT_ID)


class TargetTemps(NamedTuple):
    """Dual-target temperatures for heating and cooling."""

    heat: float | None = None  # None = don't heat / force off
    cool: float | None = None  # None = don't cool / force off


# Plausibility bounds for resolved room target temperatures (°C). Schedule blocks
# are free-form YAML, so a typo (110 instead of 11) would otherwise be heated
# against for hours (#395). Same range as the climate entities in climate.py.
MIN_TARGET_TEMP = 5.0
MAX_TARGET_TEMP = 35.0


# Smart control defaults
BANGBANG_HEAT_HYSTERESIS = 0.2  # °C below target → start heating (bang-bang fallback)
BANGBANG_COOL_HYSTERESIS = 0.2  # °C above target → start cooling (bang-bang fallback)
DEFAULT_OUTDOOR_COOLING_MIN = 16  # Hard block: NEVER cool if outdoor < this
DEFAULT_OUTDOOR_HEATING_MAX = 22  # Don't heat if outdoor > this
# The outdoor gates switch with this total hysteresis band (°C) so a sensor
# hovering around the threshold cannot flap heating/cooling on and off.
OUTDOOR_GATE_HYSTERESIS = 1.5
# A schedule block with a single "temperature" is a comfort point, not
# heat=cool: keep this band around it so dual rooms cannot ping-pong.
SINGLE_POINT_DEADBAND = 1.0

# Adaptive Thermal Comfort (control/adaptive_comfort.py): starting values, not validated coefficients
DEFAULT_ADAPTIVE_COMFORT_MAX_OFFSET = 1.0  # K on top of the heating target
ADAPTIVE_COMFORT_MAX_OFFSET_LIMIT = 1.5
ADAPTIVE_COMFORT_MAX_SENSITIVITY = 2.0
DEFAULT_ADAPTIVE_COMFORT_SMOOTHING_MINUTES = 45
DEFAULT_ADAPTIVE_COMFORT_RATE = 0.5  # K per hour
DEFAULT_ADAPTIVE_COMFORT_DEADBAND = 0.1  # K
# A room this far past its target ignores the outdoor gate (comfort rescue):
# the gate is a season heuristic, not a reason to leave a room cold or hot.
OUTDOOR_GATE_RESCUE_DELTA = 1.0
# Absolute floor for cooling, whatever the rescue says (AC hardware limits).
OUTDOOR_COOLING_HARD_MIN = 16.0
HEATING_BOOST_TARGET = 30  # Fallback TRV heating boost (used when entity max_temp unavailable)
AC_HEATING_BOOST_TARGET = 30  # Fallback AC heating boost (used when entity max_temp unavailable)
AC_COOLING_BOOST_TARGET = 16  # Fallback AC cooling boost (used when entity min_temp unavailable)
MIN_POWER_FRACTION = 0.15  # Minimum non-zero power fraction (prevents TRV dead zone)
DEFAULT_COMFORT_WEIGHT = 70  # Default comfort_weight slider value
APPROACH_RATE_MIN = 0.2  # Gentlest gap fraction closed per block, at comfort_weight=0 (full efficiency)
# AC setpoint may sit this far beyond the room target: enough for the unit's
# own (warmer/colder) return-air sensor to keep modulating, without blasting
# 30 °C air (or 16 °C when cooling) at full fan.
AC_BOOST_DELTA_MIN = 1.0  # °C at comfort_weight=0 (full efficiency)
AC_BOOST_DELTA_MAX = 3.0  # °C from the default comfort_weight upward
PROPORTIONAL_DEADBAND_C = 0.5  # Minimum proportional setpoint change (°C) to resend, in the gentle regime
PROPORTIONAL_DEADBAND_NEAR_TARGET_C = 0.2  # Finer proportional deadband (°C) within 1°C of target
PROPORTIONAL_SETPOINT_DWELL_SECONDS = 300  # Minimum time a proportional setpoint stays on the device before a recomputed one replaces it (one MPC block, #317)

# Update interval in seconds
UPDATE_INTERVAL = 30

# Sensor dropout: keep using cached temperature for this many seconds
# before falling back to idle (~10 coordinator cycles at 30s).
MAX_SENSOR_STALENESS = 300
# Air quality (#267). CO2: UBA rates < 1000 ppm harmless, 1000-2000 ppm ventilate more
DEFAULT_CO2_THRESHOLD = 1000
MIN_CO2_THRESHOLD = 800
MAX_CO2_THRESHOLD = 5000
# Good again below 80 % of the threshold (1000 -> 800 ppm); own hysteresis choice, not a UBA value
AIR_QUALITY_CLEAR_FACTOR = 0.8
VENTILATION_DOMAINS = ("fan", "switch", "input_boolean")
VENTILATION_MIN_RUN_MINUTES = 15

# Repairs should tolerate the normal reporting cadence of battery-powered
# temperature sensors.  This is deliberately independent from the short
# control-safety cache above.
SENSOR_STALE_REPAIR_DELAY = (
    6 * 3600
)  # many Zigbee/BLE meters only report on change; hours without a new value are normal

# Coordinator throttle intervals (in cycles of UPDATE_INTERVAL)
HISTORY_WRITE_CYCLES = 6  # ~3 min at 30s cycle
THERMAL_SAVE_CYCLES = 30  # ~15 min
HISTORY_ROTATE_CYCLES = 360  # ~3 hours

# EKF update: accumulate observations before updating (better signal-to-noise)
EKF_UPDATE_MIN_DT = 3.0  # minutes — matches HISTORY_WRITE_CYCLES

# Outdoor sensor watchdog: notify when no valid outdoor temperature for this
# many coordinator cycles (60 × 30 s = 30 min).
OUTDOOR_UNAVAILABLE_NOTIFY_CYCLES = 60
OUTDOOR_UNAVAILABLE_NOTIFICATION_ID = "roommind_outdoor_unavailable"

# Prediction clamping: max °C change in one prediction step (prevents unrealistic jumps)
MAX_PREDICTION_DELTA = 3.0

# Valve protection (anti-seize): periodic cycling of idle TRV valves
VALVE_PROTECTION_CHECK_CYCLES = 120  # ~1 hour — how often to scan for stale valves
VALVE_PROTECTION_CYCLE_DURATION = 15  # seconds — minimum before closing (actual ≥ UPDATE_INTERVAL)
DEFAULT_VALVE_PROTECTION_INTERVAL = 7  # days — default idle threshold before cycling

# Mold risk detection & prevention
MOLD_RISK_OK = "ok"
MOLD_RISK_WARNING = "warning"
MOLD_RISK_CRITICAL = "critical"
MOLD_SURFACE_RH_WARNING = 70.0  # estimated surface RH % — warning threshold
MOLD_SURFACE_RH_CRITICAL = 80.0  # estimated surface RH % — critical threshold
MOLD_SURFACE_RH_EARLY = 65.0  # airing advice; a dedicated dehumidifier already starts here
# Mold runs of a dedicated dehumidifier aim the air at the RH that brings the
# wall back to EARLY - HYSTERESIS, never drier than this floor.
MOLD_DEHUMIDIFY_MIN_RH = 45.0
# A DRY run that lowered the air RH by less than this was pointless (air
# already dry): wait longer before the next attempt.
MOLD_DRY_MIN_EFFECT_RH = 2.0
MOLD_PREVENTION_INEFFECTIVE_RETRY_MINUTES = 180
# Walls lag the outside air by hours: the surface estimate uses an EMA.
MOLD_OUTDOOR_TAU_SECONDS = 6 * 3600
MOLD_BOOTSTRAP_LOOKBACK_SECONDS = 3 * 3600  # history replayed after restart (> longest persistence window)
DEFAULT_MOLD_HUMIDITY_THRESHOLD = 70.0  # room air RH % — notification trigger
DEFAULT_MOLD_SUSTAINED_MINUTES = 30  # minutes risk must persist before notification
DEFAULT_MOLD_PREVENTION_SUSTAINED_MINUTES = 60  # surface risk must persist before automatic activation
MOLD_PREVENTION_CRITICAL_SUSTAINED_MINUTES = 10  # critical risk responds faster
MOLD_PREVENTION_MIN_RUN_MINUTES = 10  # avoid short automatic dry cycles
MOLD_DEHUMIDIFIER_MIN_RUN_MINUTES = 20  # a dedicated unit's mold run, at least (a longer min_run_minutes wins)
MOLD_PREVENTION_MAX_RUN_MINUTES = 30  # re-evaluate rather than cooling indefinitely
MOLD_PREVENTION_RETRY_MINUTES = 60  # avoid repeated cycles in persistent humidity
DEFAULT_MOLD_COOLDOWN_MINUTES = 60  # minutes between repeated notifications per room
DEFAULT_MOLD_PREVENTION_DRY_MIN_TEMPERATURE = 22.0  # °C — minimum temperature to START dry
MOLD_PREVENTION_DRY_STOP_TEMPERATURE = 21.0  # °C — hard stop using room sensor
MOLD_HYSTERESIS = 5.0  # surface RH must drop this much below warning to clear
# Wall temperature factor f_Rsi per room (DIN 4108-2): 0.80 plain wall,
# ~0.70 corners / north walls, ~0.60 lintels, beams, roller-shutter boxes.
# Calibrate on the moldy spot: f = (T_surface - T_out) / (T_room - T_out).
DEFAULT_MOLD_F_RSI = 0.80
# Cumulative exposure: mold grows from *duration* above ~80 % surface RH.
MOLD_EXPOSURE_DAYS = 7
MOLD_EXPOSURE_HIGH_HOURS = 24.0  # ponytail: heuristic (~3.5 h/day); tune once real data shows trends
MOLD_EXPOSURE_REFRESH_SECONDS = 3600
# Window airing advice: outdoor air must hold clearly less water vapour.
AIRING_MIN_INDOOR_RH = 60.0  # % — below this there is little to remove
AIRING_ABS_HUMIDITY_ON = 2.0  # g/m³ indoor-outdoor gap to recommend airing
AIRING_ABS_HUMIDITY_OFF = 1.0  # g/m³ gap below which the advice clears

# Heating system profiles — residual heat modeling per system type
# tau_minutes: exponential decay time constant of residual heat after heating stops
# initial_fraction: fraction of beta_h at t=0 (fully charged thermal mass)
# tau_charge_minutes: time constant for thermal mass to charge (how long heating must run)
# min_run_minutes: minimum heating run time for the MPC optimizer
HEATING_SYSTEM_PROFILES: dict[str, dict[str, float]] = {
    "radiator": {
        "tau_minutes": 10.0,
        "initial_fraction": 0.3,
        "tau_charge_minutes": 15.0,
        "min_run_minutes": 10.0,
    },
    "underfloor": {
        "tau_minutes": 90.0,
        "initial_fraction": 0.85,
        "tau_charge_minutes": 60.0,
        "min_run_minutes": 30.0,
    },
}
RESIDUAL_HEAT_CUTOFF = 0.02  # below this q_residual is treated as zero

# AC head offset (upstream #461): learned T_device - T_room per AC for heat / cool / idle
HEAD_OFFSET_SETTLE_S = 240  # Running time before readings count: the offset builds up with the airflow after a start
HEAD_OFFSET_ALPHA = 0.05  # EMA weight per reading (one per 30 s cycle: ~10 min of running to follow a change)
HEAD_OFFSET_MIN_SAMPLES = 10  # Readings before the offset is applied to setpoints
# Larger differences are a misplaced or broken sensor, not a bias to correct. A wall unit under the
# ceiling reads 5-8 K above the room while heating; at 4 K those readings were dropped, which held
# the learned offset near 3.5 K and stopped the unit with the room still too cold.
HEAD_OFFSET_MAX_K = 10.0
HEAD_OFFSET_GRID_K = 0.5  # Applied offsets are multiples of this; below a quarter of a degree nothing changes
HEAD_OFFSET_HYSTERESIS_K = 0.375  # The applied offset moves only once the learned one is this far from it
# Without hvac_action the compressor counts as running above this draw (Hisense: 0-22 W stopped,
# 570-720 W running); standby electronics and the fan stay well below it
HEAD_OFFSET_RUNNING_W = 100.0

# Learned radiator afterglow (upstream #493/#495), learning only: the learned scale and decay
# time are shown in analytics and diagnostics but not used by control yet.
HEATING_SYSTEM_RADIATOR = "radiator"
# After each run the room is watched for RESIDUAL_LEARN_WINDOW_MINUTES; the rise beyond the
# model's idle drift, divided by the rise the profile predicts, is one sample of the room's
# residual scale (multiplier on the profile's initial_fraction). A run that restarts earlier
# still counts after RESIDUAL_LEARN_MIN_MINUTES.
RESIDUAL_LEARN_WINDOW_MINUTES = 60.0
RESIDUAL_LEARN_MIN_MINUTES = 15.0
RESIDUAL_LEARN_MIN_EXPECTED_K = 0.03  # profile-predicted rise below this carries no signal
RESIDUAL_SCALE_MIN = 0.0
RESIDUAL_SCALE_MAX = 15.0
RESIDUAL_SCALE_EMA_ALPHA = 0.2
# The profile (scale 1) counts as this many earlier samples, so one disturbed run cannot set
# the scale on its own.
RESIDUAL_SCALE_PRIOR_WEIGHT = 2.0
# Learned decay time: after a full window the measured rise is fitted against these decay
# times (same total heat); the best one is one sample, weighed like the scale.
RESIDUAL_TAU_GRID = (5.0, 7.5, 10.0, 15.0, 20.0, 25.0, 30.0, 40.0, 50.0, 60.0)
RESIDUAL_TAU_MIN = 5.0
RESIDUAL_TAU_MAX = 60.0
RESIDUAL_TAU_MIN_RISE_K = 0.3  # the shape of a smaller rise is lost in the sensor's 0.1-0.2 K steps

# Heating rate per heat source (control/source_response.py, P1)
SOURCE_RESPONSE_SETTLE_MINUTES = 20.0  # a mix younger than this still carries warm-up or afterglow
SOURCE_RESPONSE_SEED_VAR = 4.0  # each source starts at the blended rate, σ ≈ 2 °C/h wider
SOURCE_RESPONSE_SEGMENT_MINUTES = 30.0  # one observation per this much settled heating
SOURCE_RESPONSE_DISTURBANCE_VAR = 0.002  # K² per batch the room drifts off the model on its own
SOURCE_RESPONSE_Q_DRIFT = 0.0005  # rate drift per batch of the source that ran (slow: weeks)
SOURCE_RESPONSE_MIN_SAMPLES = 40  # exclusive batches (≈ 2 h) before a rate counts as known
SOURCE_RESPONSE_STD_ABS = 0.25  # °C/h: known once the std is below this ...
SOURCE_RESPONSE_STD_REL = 0.25  # ... or below this share of the rate
SOURCE_RESPONSE_EXCLUSIVE_MIN = 0.5  # a batch is one source's when it delivers at least this
SOURCE_RESPONSE_EXCLUSIVE_MAX = 0.1  # ... and the other at most this
SOURCE_RESPONSE_MIN_CONFIDENCE = 0.5  # the room's model must be this good before a rate is used
SOURCE_RESPONSE_TARGET_MARGIN_K = 0.3  # insufficient: even the optimistic hold stays this far below target
SOURCE_RESPONSE_HOLD_MINUTES = 30.0  # an insufficient verdict holds at least this long

# Comfort history (P2): what the last hours felt like, beside the instantaneous score
COMFORT_HISTORY_MINUTES = 180.0  # window the history factors look at
COMFORT_BAND_K = 0.5  # below heat - this or above cool + this counts as outside comfort
COMFORT_MIN_HISTORY_MINUTES = 60.0  # less history than this: the history factors are unknown
# One sample stands for at most this long; a longer gap counts nowhere and restarts stability
COMFORT_GAP_CAP_MINUTES = 10.0
COMFORT_SENSOR_STALE_MINUTES = 120.0  # a sensor silent this long makes the data limited
COMFORT_STABLE_STD_K = 0.3  # temperature spread (std) still counted as stable
COMFORT_TARGET_STEP_K = 0.3  # a target change larger than this starts the stability window over

# Priority for shared AC capacity (P3): who gets the next free group slot or power first.
# A priority only orders rooms; every limit still applies and a running head is never stopped.
CAPACITY_PRIORITIES = ("low", "normal", "high")
CAPACITY_PRIORITY_TIERS = {"low": 0, "normal": 1, "high": 2}
CAPACITY_AGING_STEP_MINUTES = 45.0  # a waiting room moves up one tier this often
CAPACITY_TIER_MAX = 3  # above "high": after 135 min any waiter reaches it (no starvation)
CAPACITY_WAIT_GRACE_MINUTES = 10.0  # a short pause in asking keeps the wait
# Afterglow in control (room switch `residual_control_enabled`, off by default)
RADIATOR_SHORT_RUN_AFTERGLOW_K = 0.5  # one min run's stored heat lifting the room more: single-block runs
AFTERGLOW_READING_MAX_STEP_K = 0.5  # a sensor reporting step larger than this is not a step

# Blind/cover control
COVER_SOLAR_MIN: float = 0.15
COVER_HYSTERESIS: float = 1.0
COVER_MIN_HOLD_SECONDS: int = 900
COVER_POS_SCALE: float = 50.0
COVER_MAX_EFFECTIVENESS: float = 0.85
COVER_USER_CONFLICT_THRESHOLD: int = 15
COVER_USER_OVERRIDE_MINUTES: int = 60
DEHUMIDIFIER_USER_OFF_MINUTES: int = 60
COVER_TRANSITION_SETTLE_S: int = 90  # seconds after commanding before override detection activates
COVER_DEFAULT_BETA_S: float = 3.0  # °C/h per unit q_solar (default for rooms without learned data)
COVER_LINEAR_LOOKAHEAD_H: float = 1.0  # linear fallback: 1h (no heat-loss correction → keep short)
COVER_PREDICTION_DT_MINUTES: float = 5.0  # time step for RC trajectory simulation
COVER_MAX_PREDICTION_STD: float = 0.5  # max idle+solar prediction_std to activate RC tier
COVER_CONFIDENCE_REFERENCE_SOLAR: float = 0.5  # reference q_solar for confidence check
COVER_MIN_IDLE_FOR_LEARNED: int = 30  # Min idle observations before trusting EKF's beta_s
COVER_POS_DEADBAND: int = 20  # min position change (%) to trigger motor movement
COVER_DAILY_LOOKAHEAD_H: float = 8.0  # hours ahead to search for daily solar peak (Tier 2)

# Heat source orchestration — smart routing for rooms with multiple heating device types
DEFAULT_HEAT_SOURCE_PRIMARY_DELTA = 1.5  # °C gap to engage primary (boiler/radiator)
DEFAULT_HEAT_SOURCE_OUTDOOR_THRESHOLD = 5.0  # °C outdoor: above = prefer AC, below = prefer boiler
# Gross energy of a standard cubic metre of natural gas; the bill shows the real value
DEFAULT_GAS_KWH_PER_M3 = 10.69

# An AC switched off for an overload stays off this long (s)
OVERLOAD_HOLD_SECONDS = 300
# Margin on the rise the house meter showed when an AC started on its own
START_POWER_MARGIN = 1.1
# A start's group slot and unconfirmed power reservation last this long without the device showing it
CLAIM_SETTLE_SECONDS = 180.0
# A new AC start waits for a meter value newer than the last start, or this long
STAGGER_MAX_WAIT_SECONDS = 300.0
# A peer counts as a settled running compressor after this long with running evidence
SETTLED_RUN_SECONDS = 300.0
# Before a room learned what joining a running outdoor unit costs: this share of a solo start
JOIN_FALLBACK_FRACTION = 0.6
JOIN_MIN_W = 250.0

# Cold room alert, per room (°C, 0 = off) and how long the room must be cold or without a reading
DEFAULT_COLD_ALERT_TEMPERATURE = 15.0
DEFAULT_COLD_ALERT_MINUTES = 30

DEFAULT_HEAT_SOURCE_AC_MIN_OUTDOOR = -15.0  # °C hard-disable AC heating below this
HEAT_SOURCE_HYSTERESIS = 0.3  # °C hysteresis band to prevent oscillation
DEFAULT_HEAT_SOURCE_MIN_SWITCH_MINUTES = 0  # minimum time between AC and radiators, 0 = none
HEAT_SOURCE_LARGE_GAP_MULTIPLIER = 2.0  # activate both sources when gap > primary_delta * this
HEAT_SOURCE_SECONDARY_POWER_SCALE = 0.7  # throttle secondary when both active (prevent overshoot)
DEFAULT_HEAT_SOURCE_BOILER_OUTDOOR = 2.0
DEFAULT_HEAT_SOURCE_HEAT_PUMP_OUTDOOR = 8.0
DEFAULT_HEAT_SOURCE_HYBRID_DELTA = 1.5
DEFAULT_HEAT_SOURCE_MIN_DWELL_MINUTES = 10

# Compressor group defaults
DEFAULT_COMPRESSOR_MIN_RUN_MINUTES = 15
DEFAULT_COMPRESSOR_MIN_OFF_MINUTES = 5
# A person's request is not delayed by the start margin of a compressor group this long
MANUAL_START_SECONDS = 1800
# Statistics: a power cut loses at most this much; a restart saves first
STATISTICS_SAVE_SECONDS = 900
# Direct valve control (#413): TRVs whose valve opening RoomMind sets through number entities
VALVE_DWELL_SECONDS = 600  # Minimum time a valve position stays before a small correction moves the motor again
VALVE_DEADBAND_PCT = 5  # Smaller position changes are not sent
HOLD_STOP_TIMEOUT_SECONDS = 10  # Time limit of one command that turns off a held device
HOLD_STOP_RETRY_SECONDS = 20  # Minimum time between those commands
HOLD_RECOVERY_SECONDS = 600  # After a hold ends, ACs start one at a time
HOLD_STOP_MAX_ATTEMPTS = 3  # Afterwards the device is reported instead of commanded

COMPRESSOR_STATE_SETTLE_SECONDS = (
    120  # An "off" reading this soon after our own start is state lag, not a manual switch-off
)

# Compressor group master device — conflict resolution strategies
CONFLICT_RESOLUTION_HEATING_PRIORITY = "heating_priority"
CONFLICT_RESOLUTION_COOLING_PRIORITY = "cooling_priority"
CONFLICT_RESOLUTION_MAJORITY = "majority"
CONFLICT_RESOLUTION_OUTDOOR_TEMP = "outdoor_temp"
CONFLICT_RESOLUTIONS = [
    CONFLICT_RESOLUTION_HEATING_PRIORITY,
    CONFLICT_RESOLUTION_COOLING_PRIORITY,
    CONFLICT_RESOLUTION_MAJORITY,
    CONFLICT_RESOLUTION_OUTDOOR_TEMP,
]
DEFAULT_CONFLICT_RESOLUTION = CONFLICT_RESOLUTION_HEATING_PRIORITY


# Far-future sentinel: vacation active indefinitely (year 2999)
VACATION_SENTINEL_UNTIL = 32503680000.0


def is_override_active(room: dict) -> bool:
    """Return True when a manual override is currently active."""
    if room.get("override_heat") is None and room.get("override_cool") is None:
        return False
    override_until = room.get("override_until")
    return override_until is None or time.time() < override_until


def is_override_suppressed(room: dict, settings: dict, presence_away: bool) -> bool:
    """Return True when an active override should be ignored due to presence."""
    if not presence_away:
        return False
    if room.get("ignore_presence", False):
        return False
    return bool(settings.get("presence_clears_override", False))


def build_override_live(room: dict, suppressed: bool = False) -> dict:
    """Build override fields for live data from a room config dict.

    When *suppressed* is True the override is held in the store but currently
    has no effect (e.g. presence-away with presence_clears_override enabled).
    Live data still reports the underlying intent so the UI can render a
    "paused" indicator.
    """
    active = is_override_active(room)
    return {
        "override_active": active,
        "override_type": room.get("override_type") if active else None,
        "override_heat": room.get("override_heat") if active else None,
        "override_cool": room.get("override_cool") if active else None,
        "override_until": room.get("override_until") if active else None,
        "override_suppressed": active and suppressed,
    }
