import type { PetSettings } from "../utils/pet-settings";
import type {
  AdaptiveEstimate,
  AdaptiveSettings,
  RoomAdaptiveSettings,
} from "../utils/adaptive-comfort";
/**
 * Core type definitions for RoomMind frontend.
 */

export type ClimateMode = "auto" | "heat_only" | "cool_only";

export type RoomMode = "idle" | "heating" | "cooling";

export type OverrideType = "boost" | "eco" | "custom";

export interface NotificationTarget {
  entity_id: string;
  person_entity: string;
  notify_when: "always" | "home_only";
}

export interface ScheduleEntry {
  entity_id: string;
}

export interface CoverScheduleEntry {
  entity_id: string;
  mode?: "force" | "gate";
}

/** A schedule block temperature the backend discarded as implausible (#395). */
export interface ScheduleTempWarning {
  day: string; // lowercase English weekday, e.g. "monday"
  from: string; // "HH:MM:SS"
  field: "temperature" | "heat_temperature" | "cool_temperature";
  value: string; // the offending raw value; may not be numeric
}

export interface DeviceChainEntry {
  entity_id: string;
  type: "ac" | "thermostat";
  requested: "heat" | "cool" | "dry" | "fan_only" | "idle";
  wait:
    | "device_hold"
    | "power_budget"
    | "start_margin"
    | "compressor"
    | "valve_exercise"
    | "boiler_waiting"
    | "strategy_parked"
    | null;
  /** The last command RoomMind sent since start (epoch seconds); null for none. */
  sent: {
    service: string;
    value: string | number | null;
    sent_at: number;
    changed_at: number;
  } | null;
  reported: { state: string; hvac_action: string | null; setpoint: number | null } | null;
  /** Heat or cold coming out (a thermostat: its valve open); null when not detectable. */
  delivering: boolean | null;
  /** Thermostats: the opening RoomMind holds the valve at (%), null when it does not hold it. */
  opening?: number | null;
  /** Thermostats with a boiler: whether the boiler counts the valve open, or why not. */
  boiler_valve?: string | null;
  /** Opened only so the boiler has enough open valves. */
  boiler_support?: boolean;
  /** boiler_waiting: why the boiler gives no hot water now, and when a fault retries. */
  wait_detail?: string | null;
  retry_in_seconds?: number | null;
}

export interface RoomLiveData {
  // Upstream 2.0 panel fields; the fork's backend may not send them (optional)
  preheat?: { mode: "heating" | "cooling"; target: number; at: number } | null;
  setback?: { devices: string[]; until: number | null } | null;
  n_observations?: number;
  // Upstream 2.0 fields the fork backend does not send (yet): the views hide what needs them
  recent_temps?: [number, number | null, number | null][];
  compressor_protection_until?: number | null;
  occupancy_vacant?: boolean;
  mold_surface_temp?: number | null;
  boost_applied_at?: number | null;
  dehumidifier?: DehumidifierStatus;
  schedule_temp_warnings?: ScheduleTempWarning[];
  /** The heating target without Adaptive Thermal Comfort (the user's own). */
  base_heat_target?: number | null;
  /** The adaptive comfort estimate; null when the feature is off for the room. */
  adaptive_comfort?: AdaptiveEstimate | null;
  current_temp: number | null;
  current_humidity: number | null;
  target_temp: number | null;
  heat_target: number | null;
  cool_target: number | null;
  mode: RoomMode;
  heating_power: number; // 0-100
  device_setpoint: number | null; // Device target temp in Full Control mode
  override_active: boolean;
  override_type: OverrideType | null;
  override_heat: number | null;
  override_cool: number | null;
  override_until: number | null;
  override_suppressed: boolean;
  active_schedule_index: number;
  window_open: boolean;
  window_pending?: boolean;
  confidence: number | null;
  mpc_active: boolean;
  presence_away: boolean;
  /** Backend TARGET_REASON_*: what set the target besides the schedule, "" when nothing did. */
  target_reason?: string;
  /** °C added to the vacation heating against mold, 0 when none. */
  vacation_mold_boost?: number;
  mold_risk_level: "ok" | "warning" | "critical";
  // Air quality (#267): readings and whether the air is bad (hysteresis in the backend)
  co2?: number | null;
  voc?: number | null;
  air_quality_bad?: boolean;
  air_quality_reason?: "co2" | "voc" | null;
  air_ventilation_active?: boolean;
  mold_surface_rh: number | null;
  mold_prevention_active: boolean;
  /** "estimate_unreliable": the guessed wall would start prevention, the measured air does not. */
  mold_prevention_reason?: "estimate_unreliable" | null;
  /** "persistent": the wall was very humid for a day or more this week although it could be dried. */
  humidity_problem?: "persistent" | null;
  mold_exposure_hours_7d?: number | null;
  mold_prevention_strategy?: "dry" | "dehumidifier" | null;
  ac_power_w?: number | null;
  ac_device_power_w?: Record<string, number>;
  ac_energy_today_kwh?: number | null;
  predicted_power_w?: number | null;
  predicted_device_power_w?: Record<string, number>;
  predicted_energy_1h_kwh?: number | null;
  energy_learning_samples?: number;
  power_budget_estimates?: Record<
    "heating" | "cooling" | "dry",
    {
      watts: number;
      source: "learned" | "fallback" | "meter" | "unknown";
      samples: number;
    }
  >;
  energy_prediction_confidence?: "low" | "medium" | "high" | null;
  energy_cost_today_eur?: number | null;
  predicted_energy_cost_1h_eur?: number | null;
  preconditioning_active?: boolean;
  preconditioning_started_at?: number | null;
  preconditioning_planned_at?: number | null;
  window_open_minutes?: number | null;
  window_impact_c?: number | null;
  window_recovery_minutes?: number | null;
  comfort_score?: {
    score: number;
    label: "excellent" | "good" | "fair" | "poor";
    factors: Record<string, number>;
    breakdown: Record<string, { penalty: number; status: string }>;
    /** Whether the setpoint is reached, apart from the comfort estimate */
    target?: { status: "reached" | "below" | "above" | "unknown"; distance: number | null };
    /** How far the score can be trusted */
    data_quality?: { level: "good" | "limited" | "poor"; reasons: string[] };
    /** Only while Adaptive Thermal Comfort raises the target. */
    adaptive?: {
      offset: number;
      confidence: AdaptiveEstimate["confidence"];
      operative_estimate: number | null;
      base_target_reached: boolean;
    };
  };
  anomalies?: Array<{ type: string; message: string }>;
  ac_efficiency_status?: "normal" | "possible_issue" | null;
  ac_efficiency_reason?: string | null;
  ac_thermal_rate_c_per_h?: number | null;
  ac_efficiency_outdoor_delta_c?: number | null;
  ac_efficiency_target_delta_c?: number | null;
  power_budget_blocked?: boolean;
  blind_position: number | null;
  cover_auto_paused: boolean;
  cover_override_until?: number | null;
  cover_forced_reason: string;
  cover_reason?: string;
  active_cover_schedule_index: number;
  active_heat_sources: string | null;
  heat_source?: "inactive" | "heat_pump" | "hybrid" | "boiler" | string;
  heat_source_reason?: string;
  /** The heat source choice that applies to the room now (its own, else the house's). */
  heat_source_choice?: HeatSourceMode;
  /** The strategy in force ("auto" when a manual choice or a hold overrides it). */
  heat_source_strategy?: HeatSourceStrategy;
  heat_source_strategy_configured?: HeatSourceStrategy;
  /** The room's capacity tier this cycle (0 low … 3 aged above high). */
  capacity_priority?: {
    base: number;
    effective: number;
    waiting_minutes: number;
    reason: "configured" | "schedule" | "pets" | "aging" | "none";
  };
  /** What the room knows about each source's heat (rooms with radiators and an AC). */
  heat_source_response?: HeatSourceResponse | null;
  /** When the room last changed its heat source (epoch seconds), null before any change. */
  heat_source_changed_at?: number | null;
  /** Per climate device: what RoomMind asks, why it waits, what it sent and what the device does. */
  device_chain?: DeviceChainEntry[];
  learning_paused_reason: "outdoor_unavailable" | null;
  compressor_protection_active: boolean;
  compressor_protection_reason:
    | "min_off"
    | "min_run"
    | "start_margin"
    | "modulating"
    | "max_active"
    | null;
  /** "cap_only": held by the group's most active heads while the power would allow the start. */
  compressor_protection_detail?: "cap_only" | null;
  smart_ventilation_active?: boolean;
  force_off?: boolean;
  decision_reasons?: string[];
}

export interface RoomReadinessItem {
  key: "devices" | "temperature_sensor" | "schedule" | "predictive_control" | "climate_control";
  status: "ready" | "recommended" | "missing";
}

export interface RoomReadiness {
  level: "ready" | "basic" | "needs_setup";
  items: RoomReadinessItem[];
  ready_count: number;
  total_count: number;
}

export type DeviceType = "trv" | "ac";

export interface DehumidifierConfig {
  entity_id: string;
  served_area_ids: string[];
  mode: "auto" | "manual";
  min_run_minutes: number;
  min_off_minutes: number;
  power_watts: number;
  tank_full_entity?: string;
  /** Optional fan select: low at night, adaptive by day. */
  fan_entity?: string;
  /** Upper limit for automatic fan commands, including mold protection. */
  max_fan_speed?: "low" | "medium" | "high";
  /** Optional media player: the fan stays low while it is on, except for music. */
  quiet_media_player?: string;
  /** Optional power sensor (W or kW): replaces the nominal power in forecasts. */
  power_entity?: string;
  /** Native mode during RoomMind-owned runs; empty keeps it. */
  start_mode?: string;
  /** Native mode during a laundry run (e.g. clothes drying); empty keeps it. */
  laundry_mode?: string;
  /** Fan speed of a laundry run, also at night. */
  laundry_fan_speed?: "low" | "medium" | "high";
  /** Default laundry run length in minutes. */
  laundry_minutes?: number;
  /** During vacation: wall humidity (%) that starts a mold run; absent = as always. */
  vacation_start_rh?: number;
  /** During vacation: most minutes per day, 0 = never by itself; absent = no limit. */
  vacation_max_minutes?: number;
  /** During vacation: wall humidity (%) that ends a run; absent = 5 below the start. */
  vacation_stop_rh?: number;
  /** During vacation: the only local times ("09:00") a run may start at; absent = any time. */
  vacation_times?: string[];
  /** Longest run from a start time, in minutes; absent = 60. */
  vacation_cycle_minutes?: number;
}

/** One day of dehumidifier use; energy is null when no power is known. */
export interface DehumidifierDayUsage {
  date: string;
  run_min: number;
  night_min: number;
  cycles: number;
  energy_wh: number | null;
  energy: "measured" | "estimated" | null;
}

export type DehumidifierPauseReason =
  | "unavailable"
  | "manual"
  | "disabled"
  | "sensor"
  | "window_open"
  | "window_unknown"
  | "window_recovery"
  | "manual_override"
  | "humidity_floor"
  | "min_off"
  | "tank_full"
  | "user_off"
  | "min_run"
  | "night"
  | "overdry"
  | "power_budget"
  | "power_shed"
  | "night_no_quiet_speed"
  | "night_fan_stuck"
  | "vacation_limit"
  | "vacation_schedule"
  | "error";

export interface DehumidifierDeviceStatus {
  entity_id: string;
  owner_area_id: string;
  served_area_ids: string[];
  mode: "auto" | "manual";
  available: boolean;
  state: string;
  action: string | null;
  reason: DehumidifierPauseReason | null;
  requesting_rooms: string[];
  pending_rooms: string[];
  requested: boolean;
  commanded: boolean | null;
  target_humidity: number | null;
  humidity_floor: number | null;
  user_off_until: number | null;
  fan_speed?: string | null;
  /** The chosen media player is limiting the fan to low. */
  quiet?: boolean;
  /** Minutes to target per served room (null = unreachable); null while idle. */
  forecast_minutes?: Record<string, number | null> | null;
  forecast_power_w?: number | null;
  forecast_heat_c?: number | null;
  forecast_learned?: boolean;
  forecast_unreachable?: boolean;
  measured_power_w?: number | null;
  /** Minutes predicted at the start vs actually taken by the last completed run. */
  last_run?: { predicted: number; actual: number } | null;
  /** Laundry run end (UTC seconds), null when no laundry runs. */
  laundry_until?: number | null;
  /** End of the wait after the air reached the over-dry floor (UTC seconds). */
  overdry_until?: number | null;
  start_reason?: string | null;
  stop_reason?: string | null;
  today?: DehumidifierDayUsage | null;
  /** The device's vacation limits while they apply. */
  vacation?: {
    start_rh: number | null;
    stop_rh?: number | null;
    max_minutes: number | null;
    times?: string[] | null;
  } | null;
  yesterday?: DehumidifierDayUsage | null;
}

export interface DehumidifierStatus {
  devices: DehumidifierDeviceStatus[];
  request: "comfort" | "mold" | null;
  assigned_entity_id: string | null;
}
export type DeviceRole = "primary" | "secondary" | "auto";

export interface DeviceConfig {
  entity_id: string;
  type: DeviceType;
  role: DeviceRole;
  heating_system_type?: string;
  idle_action?: "off" | "fan_only" | "setback" | "low"; // default "off"
  idle_fan_mode?: string; // default "low"
  adaptive_heating_fan?: boolean; // opt-in, heating only
  max_fan_mode?: string; // automatic thermal operation, logical fan speed ceiling
  heating_swing_mode?: string;
  cooling_swing_mode?: string;
  night_swing_mode?: string;
  fan_only_only_after_cooling?: boolean;
  fan_only_require_presence?: boolean;
  fan_only_require_schedule?: boolean;
  fan_only_seasons?: Array<"spring" | "summer" | "autumn" | "winter">;
  setpoint_mode?: "proportional" | "direct"; // default "proportional"
  power_sensor_entity_id?: string; // instantaneous AC consumption sensor (W/kW)
  // Direct valve control (#413/#482): TRV valve held at the room's power through number entities
  valve_opening_entity?: string;
  valve_closing_entity?: string;
  valve_closing_mode?: "closing_degree" | "idle_opening";
  /** Nominal power of the TRV's radiator (W), for the boiler start; missing = unknown. */
  radiator_power_watts?: number;
  /** TRV: the boiler may open it while its room stays below this (°C); missing = never. */
  boiler_support_max_temp?: number;
}

export type ConflictResolution =
  | "heating_priority"
  | "cooling_priority"
  | "majority"
  | "outdoor_temp";

export interface CompressorGroup {
  id: string;
  name: string;
  members: string[];
  min_run_minutes: number;
  min_off_minutes: number;
  /** Gap (°C) that starts heating while the whole group is off; older groups have none. */
  start_margin?: number;
  /** Minutes the last AC may run on gently near its target; missing or 0 = off. */
  modulate_minutes?: number;
  /** Most the outdoor unit draws with all members on (W); missing or 0 = unknown. */
  max_power_watts?: number;
  /** Most heads that may run their compressor at once; missing or 0 = no limit. */
  max_active_members?: number;
  master_entity: string;
  conflict_resolution: ConflictResolution;
  action_script: string;
  enforce_uniform_mode: boolean;
}

export type Season = "winter" | "spring" | "summer" | "autumn";
export type SeasonHumidityTargets = Partial<Record<Season, number | null>>;

/** A stored room whose Home Assistant area was deleted: it rests (#494). */
export interface RoomWithoutArea {
  area_id: string;
  display_name: string;
}

export interface RoomConfig extends Partial<RoomAdaptiveSettings> {
  dehumidifier?: DehumidifierConfig | null;
  humidity_comfort_enabled?: boolean;
  humidity_target?: number;
  humidity_tolerance?: number;
  humidity_priority?: "comfort" | "balanced" | "energy";
  humidity_season_targets?: SeasonHumidityTargets;
  area_id: string;
  thermostats: string[];
  acs: string[];
  devices?: DeviceConfig[];
  temperature_sensor: string;
  humidity_sensor: string;
  co2_sensor?: string;
  co2_threshold?: number;
  voc_sensor?: string;
  voc_threshold?: number | null;
  ventilation_entity?: string;
  occupancy_sensors?: string[];
  window_sensors: string[];
  window_open_delay: number;
  window_close_delay: number;
  keep_fan_only_on_window_open?: boolean;
  preconditioning_enabled?: boolean;
  residual_control_enabled?: boolean;
  climate_mode: ClimateMode;
  schedules: ScheduleEntry[];
  schedule_selector_entity: string;
  comfort_heat: number;
  comfort_cool: number;
  eco_heat: number;
  eco_cool: number;
  active_profile?: "" | "work" | "sleep" | "guests" | "away";
  night_mode_enabled?: boolean;
  mold_f_rsi?: number;
  /** °C, 0 = no alert; missing = 15. */
  cold_alert_temperature?: number;
  cold_alert_minutes?: number;
  heat_source_choice?: HeatSourceChoice;
  night_start?: string;
  night_end?: string;
  night_heat_delta?: number;
  night_cool_delta?: number;
  night_ramp_minutes?: number;
  override_heat?: number | null;
  override_cool?: number | null;
  override_until?: number | null;
  override_type?: OverrideType | null;
  presence_persons?: string[];
  pet_comfort_enabled?: boolean;
  pet_comfort_heat?: number | null;
  pet_comfort_cool?: number | null;
  pet_night_heat?: number | null;
  pet_priority?: boolean;
  vacation_heat?: number | null;
  vacation_cool?: number | null;
  display_name?: string;
  heating_system_type?: string;
  covers?: string[];
  covers_auto_enabled?: boolean;
  covers_deploy_threshold?: number;
  covers_min_position?: number;
  covers_override_minutes?: number;
  cover_schedules?: CoverScheduleEntry[];
  cover_schedule_selector_entity?: string;
  cover_orientations?: Record<string, number>;
  covers_outdoor_min_temp?: number | null;
  covers_night_close?: boolean;
  covers_night_position?: number;
  covers_night_close_elevation?: number;
  covers_night_close_offset_minutes?: number;
  covers_snap_deploy?: boolean;
  cover_min_positions?: Record<string, number>;
  ignore_presence?: boolean;
  is_outdoor?: boolean;
  valve_protection_exclude?: string[];
  heat_source_orchestration?: boolean;
  heat_source_primary_delta?: number;
  heat_source_outdoor_threshold?: number;
  heat_source_ac_min_outdoor?: number;
  native_heat_source?: boolean;
  heat_pump_power_watts?: number;
  heat_source_boiler_outdoor_threshold?: number;
  heat_source_heat_pump_outdoor_threshold?: number;
  heat_source_hybrid_delta?: number;
  /** Lasting per-room source strategy (standard routing only); missing = "auto". */
  heat_source_strategy?: HeatSourceStrategy;
  /** Order when rooms compete for AC slots or power; missing = "normal". */
  capacity_priority?: CapacityPriority;
  /** While this schedule/input_boolean/binary_sensor is on, the room counts as "high". */
  capacity_priority_entity?: string;
  heat_source_fallback_unavailable?: boolean;
  heat_source_fallback_outdoor?: boolean;
  heat_source_fallback_power?: boolean;
  heat_source_fallback_deficit?: boolean;
  heat_source_fallback_response?: boolean;
  heat_source_hysteresis?: number;
  heat_source_min_dwell_minutes?: number;
  climate_control_enabled?: boolean;
  /** Effective targets of each comfort profile (defaults merged with room overrides), in °C. */
  profile_targets?: Partial<Record<ComfortProfileId, ComfortProfileTargets>>;
  readiness?: RoomReadiness;
  live?: RoomLiveData;
}

export type ComfortProfileId = "work" | "sleep" | "guests" | "away";

export interface ComfortProfileTargets {
  heat_target?: number;
  cool_target?: number;
  humidity_target?: number;
}

/** A room's own vacation temperatures; null: the house's. */
export interface RoomVacation {
  vacation_heat: number | null;
  vacation_cool: number | null;
}

/** The house's vacation values (rooms/list `vacation_defaults`), also while no vacation runs. */
export interface HouseVacation {
  heat: number | null;
  cool: number | null;
  cooling_enabled: boolean;
}

export interface GlobalSettings extends Partial<PetSettings>, Partial<AdaptiveSettings> {
  outdoor_temp_sensor: string;
  outdoor_humidity_sensor: string;
  outdoor_cooling_min?: number;
  outdoor_heating_max?: number;
  comfort_weight?: number;
  weather_entity?: string;
  outdoor_unavailable_notify?: boolean;
  climate_control_active?: boolean;
  temperature_rounding_mode?: "nearest" | "down" | "up";
  learning_disabled_rooms?: string[];
  hidden_rooms?: string[];
  prediction_enabled?: boolean;
  vacation_temp?: number;
  vacation_until?: number | null;
  vacation_cool?: number | null;
  vacation_cooling_enabled?: boolean;
  vacation_mold_boost?: number;
  presence_enabled?: boolean;
  presence_persons?: string[];
  presence_away_action?: "eco" | "off";
  presence_clears_override?: boolean;
  schedule_off_action?: "eco" | "off";
  valve_protection_enabled?: boolean;
  ac_head_offset_enabled?: boolean;
  ac_head_offsets?: Record<string, Record<string, [number, number]>>;
  valve_protection_interval_days?: number;
  mold_detection_enabled?: boolean;
  mold_humidity_threshold?: number;
  mold_sustained_minutes?: number;
  mold_notification_cooldown?: number;
  mold_notifications_enabled?: boolean;
  mold_notification_targets?: NotificationTarget[];
  mold_prevention_enabled?: boolean;
  mold_prevention_sustained_minutes?: number;
  mold_prevention_dehumidification_enabled?: boolean;
  mold_prevention_dry_min_temperature?: number;
  mold_night_start_rh?: number;
  mold_night_hysteresis?: number;
  mold_prevention_notify_enabled?: boolean;
  mold_prevention_notify_targets?: NotificationTarget[];
  window_open_notification_minutes?: number;
  compressor_groups?: CompressorGroup[];
  room_order?: string[];
  group_by_floor?: boolean;
  boiler_entity?: string;
  boiler_control_type?: "climate" | "switch";
  boiler_startup_delay_seconds?: number;
  boiler_shutdown_delay_seconds?: number;
  hydraulic_bypass_entities?: string[];
  hydraulic_bypass_open_temperature?: number;
  hydraulic_bypass_child_lock?: boolean;
  boiler_min_demand_rooms?: number;
  boiler_min_open_valves?: number;
  boiler_min_radiator_watts?: number;
  boiler_demand_unit?: "valves" | "rooms";
  boiler_min_run_minutes?: number;
  boiler_min_off_minutes?: number;
  boiler_fault_retry_minutes?: number;
  boiler_max_wait_minutes?: number;
  /** Notify when rooms wait this long with the boiler off; 0 = off. */
  boiler_alert_minutes?: number;
  power_budget_enabled?: boolean;
  power_sensor?: string;
  power_sensor_mode?: "available" | "consumption";
  power_budget_max_watts?: number;
  power_budget_reserve_watts?: number;
  power_budget_unavailable_behavior?: "boiler" | "allow";
  energy_price_per_kwh?: number;
  gas_price_per_m3?: number;
  gas_kwh_per_m3?: number;
  boiler_efficiency_percent?: number;
  heat_pump_cop_warm?: number;
  heat_pump_cop_cold?: number;
  heat_source_outdoor_hysteresis?: number;
  heat_source_min_switch_minutes?: number;
  power_wait_radiator_minutes?: number;
  /** Switch off the newest AC when the meter stays above the limit; missing = on. */
  power_overload_shedding?: boolean;
  heat_source_choice?: HeatSourceChoice;
  /** Default length of a new choice (min); 0 = until changed. */
  heat_source_choice_minutes?: number;
  boost_applied_at?: Record<string, number>;
}

// HA types for panel integration
export interface HassConnection {
  addEventListener(event: string, callback: () => void): void;
  removeEventListener(event: string, callback: () => void): void;
}

export interface HomeAssistant {
  callWS: <T>(msg: Record<string, unknown>) => Promise<T>;
  callService: (domain: string, service: string, data?: Record<string, unknown>) => Promise<void>;
  states: Record<string, HassEntity>;
  areas: Record<string, HassArea>;
  floors?: Record<string, HassFloor>;
  entities: Record<string, HassEntityRegistryEntry>;
  devices: Record<string, HassDeviceRegistryEntry>;
  language: string;
  config: { unit_system: { temperature: string }; time_zone?: string };
  user?: { is_admin: boolean; name?: string };
  connection?: HassConnection;
  formatEntityState?: (stateObj: HassEntity) => string;
  formatEntityAttributeValue?: (stateObj: HassEntity, attribute: string, value?: unknown) => string;
  /** HA's own light/dark choice (may differ from the OS). */
  themes?: { darkMode?: boolean };
}

export interface HassArea {
  area_id: string;
  icon?: string | null;
  name: string;
  picture: string | null;
  floor_id: string | null;
}

export interface HassFloor {
  floor_id: string;
  name: string;
  level: number | null;
}

export interface HassEntityRegistryEntry {
  entity_id: string;
  area_id: string | null;
  device_id: string | null;
  platform: string;
}

export interface HassDeviceRegistryEntry {
  id: string;
  area_id: string | null;
  name?: string | null;
  name_by_user?: string | null;
}

export interface HassEntity {
  entity_id: string;
  state: string;
  attributes: Record<string, unknown>;
  last_updated?: string;
}

export interface AnalyticsDataPoint {
  ts: number;
  humidity?: number | null;
  room_temp: number | null;
  outdoor_temp: number | null;
  target_temp: number | null;
  mode: string;
  predicted_temp: number | null;
  window_open: boolean;
  heating_power: number | null;
  solar_irradiance: number | null;
  blind_position?: number | null;
  cover_reason?: string;
  device_setpoint?: number | null;
  current_humidity?: number | null;
  energy_mode?: string;
  ac_power_w?: number | null;
  ac_device_power_w?: Record<string, number>;
  ac_energy_today_kwh?: number | null;
  predicted_power_w?: number | null;
  energy_learning_samples?: number | null;
  energy_prediction_confidence?: "low" | "medium" | "high" | null;
  predicted_device_power_w?: Record<string, number>;
  predicted_energy_1h_kwh?: number | null;
  // Upstream 2.0 point fields the fork does not record (the 2.0 analytics hides what is absent)
  co2?: number | null;
  heat_target?: number | null;
  cool_target?: number | null;
  target_reason?: string;
  occupancy_mode?: string;
  mold_boost?: number | null;
  price?: number | null;
  price_level?: string;
  price_shift?: number | null;
  /** K the heating target held above the user's own (Adaptive Thermal Comfort). */
  comfort_offset?: number | null;
  cloud_coverage?: number | null;
}

/** How far past the target the room went after the runs (analytics_stats._run_overshoot). */
export interface RunOvershoot {
  runs: number;
  mean: number;
  max: number;
}

/** Upstream 2.0's day rhythm; the fork does not send it (rhythm card not ported). */
export interface RhythmDay {
  date: string;
  heat: Array<number | null>;
  cool: Array<number | null>;
  window: Array<number | null>;
  deviation: Array<number | null>;
  below: Array<number | null>;
  above: Array<number | null>;
  temp: Array<number | null>;
  humidity: Array<number | null>;
  outdoor: Array<number | null>;
  within: number | null;
}

export interface AnalyticsRhythm {
  days: RhythmDay[];
}

/** Upstream 2.0's per-day model history; the fork does not send it. */
export interface ModelDay {
  date: string;
  confidence: number;
  mpc_active: boolean;
  error: number | null;
  error_steps: number;
}

export interface BacktestFigures {
  n: number;
  mae: number | null;
  bias: number | null;
}

/** Upstream 2.0's model backtest; the fork does not send it. */
export interface ModelBacktest {
  horizon_minutes: number;
  idle: BacktestFigures;
  active: BacktestFigures;
}

/** Range summary from the history (backend analytics_stats.compute_period_stats). */
export interface AnalyticsStats {
  hours: number;
  heating_hours: number;
  cooling_hours: number;
  window_hours: number;
  heating_starts: number;
  cooling_starts: number;
  heat_overshoot?: RunOvershoot | null;
  cool_overshoot?: RunOvershoot | null;
  /** Run hours by price level; null in the fork (no price source). */
  price?: {
    heating_hours: Partial<Record<"cheap" | "normal" | "expensive", number>>;
    cooling_hours: Partial<Record<"cheap" | "normal" | "expensive", number>>;
    shifted_hours: number;
  } | null;
  /** What Adaptive Thermal Comfort did; null when it was never on. */
  adaptive_comfort?: {
    active_hours: number;
    mean_offset: number | null;
    reached_pct: number | null;
    /** An estimate from the temperature difference to the outside, not a measurement. */
    estimated_extra_heat_pct: number | null;
  } | null;
  comfort: {
    below_pct: number;
    within_pct: number;
    above_pct: number;
    mean_deviation: number;
    miss_deviation: number | null;
  } | null;
}

/** Hours per occupancy mode and what the room did while only pets were at home. */
export interface OccupancyStats {
  hours: Partial<Record<"home" | "pets_only" | "away" | "unknown", number>>;
  heating_hours: number;
  cooling_hours: number;
  below_hours: number;
  above_hours: number;
  temp_min: number | null;
  temp_max: number | null;
  /** Measured by the AC power sensors, null without them. */
  ac_energy_kwh: number | null;
}

export interface AnalyticsData {
  stats?: AnalyticsStats;
  /** null without recorded occupancy (Pet Comfort Mode off). */
  occupancy?: OccupancyStats | null;
  /** Upstream 2.0 only (not sent by the fork). */
  rhythm?: AnalyticsRhythm | null;
  price_unit?: string;
  detail: AnalyticsDataPoint[];
  history: AnalyticsDataPoint[];
  forecast?: AnalyticsDataPoint[];
  energy_cost?: {
    price_eur_kwh: number;
    today_eur: number;
    last_7d_eur: number;
    forecast_3h_eur: number;
  } | null;
  model: {
    confidence: number;
    model: {
      C: number;
      U: number;
      Q_heat: number;
      Q_cool: number;
      Q_solar: number;
      Q_occupancy: number;
      Q_fast?: number;
    };
    // Upstream 2.0 only (not sent by the fork): the model card shows them when present
    daily_history?: ModelDay[];
    last_update_at?: number | null;
    solar_learned?: boolean;
    occupancy_learned?: boolean;
    solar_gain_now?: number;
    solar_gain_today_max?: number;
    afterglow_k?: number;
    afterglow_minutes?: number;
    afterglow_learned?: boolean;
    backtest?: ModelBacktest | null;
    n_samples: number;
    n_observations: number;
    n_heating: number;
    n_cooling: number;
    applicable_modes: string[];
    mpc_active: boolean;
    sigma_e: number;
    prediction_std_idle: number;
    prediction_std_heating: number;
    has_occupancy_sensors: boolean;
    // Learned radiator afterglow (radiator rooms only, learning only)
    residual_scale?: number;
    residual_samples?: number;
    residual_decay_minutes?: number;
    // Heating rate per source (rooms with radiators and an AC)
    source_response?: SourceResponseInfo;
  };
}

/** Hours rooms waited before heating, added up over the rooms. */
export interface WaitHours {
  power: number;
  min_off: number;
  start_margin: number;
  /** Held by the group's most active heads (missing from older versions). */
  max_active?: number;
}

/** Figures of one compressor group (services/heating_report.py). */
export interface HeatingGroupSummary {
  observed_hours: number;
  blocks: number;
  blocks_per_day: number | null;
  median_minutes: number | null;
  timed_blocks: number;
  short_blocks: number;
  median_pause: number | null;
  pauses: number;
  short_pauses: number;
  single_share: number | null;
  overlap_share: number | null;
  run_hours: number;
  kwh: number | null;
  kwh_per_degree_day: number | null;
  energy_days: number;
  cost: number | null;
}

/** A day nothing was recorded on has no counts. */
export type HeatingGroupDay = Omit<
  HeatingGroupSummary,
  "blocks" | "run_hours" | "short_blocks" | "short_pauses"
> & {
  date: string;
  blocks: number | null;
  run_hours: number | null;
  short_blocks: number | null;
  short_pauses: number | null;
};

export interface HeatingGroupStats {
  id: string;
  name: string;
  members: string[];
  current: HeatingGroupSummary;
  previous: HeatingGroupSummary | null;
  days: HeatingGroupDay[];
}

export interface HeatingSystemSummary {
  observed_hours: number;
  switches: number;
  boiler_starts: number | null;
  boiler_hours: number | null;
  wait_hours: WaitHours;
  outdoor: number | null;
  degree_days: number | null;
  shortfall: number | null;
  rooms: Record<string, { below_share: number; shortfall: number }>;
}

/** Times in epoch seconds. */
export interface HeatingTimeline {
  date: string;
  start: number;
  end: number;
  runs: [string, number, number][];
  gaps: [number, number][];
}

/** Estimated cost of a kWh of heat (services/heating_cost.py); null when a value is missing. */
export interface HeatingCosts {
  boiler_cost: number | null;
  ac_cost: number | null;
  cop: number | null;
  break_even_cop: number | null;
  break_even_outdoor: number | null;
  outdoor: number | null;
  cheaper: "ac" | "boiler" | "similar" | null;
  missing: string[];
}

export type HeatSourceMode = "auto" | "radiators" | "ac" | "both";

export const HEAT_SOURCE_STRATEGIES = [
  "auto",
  "prefer_ac",
  "prefer_radiators",
  "ac_only",
  "radiators_only",
] as const;
export type HeatSourceStrategy = (typeof HEAT_SOURCE_STRATEGIES)[number];

/** Mirrors CAPACITY_PRIORITIES (const.py): which room gets the next AC start when slots or power are short. */
export const CAPACITY_PRIORITIES = ["low", "normal", "high"] as const;
export type CapacityPriority = (typeof CAPACITY_PRIORITIES)[number];
export const HEAT_SOURCE_FALLBACKS = [
  "unavailable",
  "outdoor",
  "power",
  "deficit",
  "response",
] as const;
export type HeatSourceFallback = (typeof HEAT_SOURCE_FALLBACKS)[number];
/** Mirrors FALLBACK_DEFAULTS (utils/heat_source_strategy.py). */
export const HEAT_SOURCE_FALLBACK_DEFAULTS: Record<HeatSourceFallback, boolean> = {
  unavailable: true,
  outdoor: true,
  power: false,
  deficit: false,
  response: false,
};

/** A source's learning status: "ok" = known and used. */
export type SourceResponseStatus = "ok" | "learning" | "no_data";
/** Live: per source status, the preferred source judged insufficient, missing evidence. */
export interface HeatSourceResponse {
  radiators: SourceResponseStatus;
  ac: SourceResponseStatus;
  insufficient: "radiators" | "ac" | null;
  evidence: "insufficient_learning_evidence" | null;
}
/** Analytics: one source's learned rate (°C/h at full output) and what it holds above outdoor. */
export interface SourceRate {
  rate: number | null;
  std: number | null;
  samples: number;
  status: SourceResponseStatus;
  hold: number | null;
}
export interface SourceResponseInfo {
  radiators: SourceRate;
  ac: SourceRate;
  mixed_samples: number;
}

/** A person's heat source choice; "house" (rooms only) follows the house. */
export interface HeatSourceChoice {
  mode: HeatSourceMode | "house";
  until: number | null;
}

export interface HeatingStatistics {
  costs: HeatingCosts;
  since: string | null;
  days: number;
  boiler_entity: string;
  outdoor_check: { suspect: boolean; suspicious: number; total: number; entity_id: string };
  groups: HeatingGroupStats[];
  system: {
    current: HeatingSystemSummary;
    previous: HeatingSystemSummary | null;
    days: (HeatingSystemSummary & { date: string })[];
  };
  timeline: HeatingTimeline;
  changes: { ts: number; key: string; old: unknown; new: unknown }[];
}
