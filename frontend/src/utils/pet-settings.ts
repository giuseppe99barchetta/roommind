/** Pet Comfort Mode: the house settings and a room's own values, as stored (°C, backend keys). */
import type { GlobalSettings, RoomConfig } from "../types";

export interface PetEntity {
  entity_id: string;
  /** States that mean "at home"; empty: on and home. */
  states: string[];
}

export interface PetSettings {
  pet_comfort_enabled: boolean;
  pet_presence_mode: "always" | "entities" | "manual";
  pet_presence_entities: PetEntity[];
  pet_presence_fallback: "present" | "last_known";
  pet_presence_max_age_hours: number;
  pet_manual_present: boolean;
  pet_away_delay_minutes: number;
  pet_comfort_heat: number;
  pet_comfort_cool: number | null;
  pet_night_behavior: "keep" | "schedule" | "night_target";
  pet_night_heat: number | null;
  pet_vacation_behavior: "follow" | "home" | "away";
  expected_return_entity: string;
  pet_notifications_enabled: boolean;
  pet_alert_minutes: number;
  pet_alert_deviation: number;
  pet_max_temperature: number | null;
}

/** Mirrors the backend defaults (const.py, store). */
export const PET_DEFAULTS: PetSettings = {
  pet_comfort_enabled: false,
  pet_presence_mode: "always",
  pet_presence_entities: [],
  pet_presence_fallback: "present",
  pet_presence_max_age_hours: 0,
  pet_manual_present: true,
  pet_away_delay_minutes: 30,
  pet_comfort_heat: 18,
  pet_comfort_cool: null,
  pet_night_behavior: "keep",
  pet_night_heat: null,
  pet_vacation_behavior: "follow",
  expected_return_entity: "",
  pet_notifications_enabled: false,
  pet_alert_minutes: 60,
  pet_alert_deviation: 2,
  pet_max_temperature: null,
};

/** A room's part in it; null: the house's value. */
export interface RoomPetSettings {
  pet_comfort_enabled: boolean;
  pet_comfort_heat: number | null;
  pet_comfort_cool: number | null;
  pet_night_heat: number | null;
  pet_priority: boolean;
}

export const ROOM_PET_DEFAULTS: RoomPetSettings = {
  pet_comfort_enabled: true,
  pet_comfort_heat: null,
  pet_comfort_cool: null,
  pet_night_heat: null,
  pet_priority: false,
};

function pick<T extends object>(defaults: T, source: Partial<T> | null | undefined): T {
  return Object.fromEntries(
    Object.entries(defaults).map(([key, value]) => [key, source?.[key as keyof T] ?? value]),
  ) as T;
}

export const petSettings = (s: GlobalSettings): PetSettings => pick(PET_DEFAULTS, s);

export const roomPetSettings = (r: RoomConfig | null | undefined): RoomPetSettings =>
  pick(ROOM_PET_DEFAULTS, r);

/** The house's values a room falls back to (rooms/list `pet_comfort`). */
export interface HousePetComfort {
  enabled: boolean;
  heat: number;
  cool: number | null;
  night_heat: number | null;
  night_behavior: PetSettings["pet_night_behavior"];
}

/** Who is at home as of the last cycle (rooms/list `occupancy`); null without the mode. */
export interface Occupancy {
  mode: "home" | "pets_only" | "away" | "unknown";
  /** null: nobody is tracked. */
  people: "home" | "away" | "unknown" | null;
  pets: boolean;
  pets_uncertain: boolean;
  /** When a running absence delay ends (epoch seconds). */
  activation_at: number | null;
  next_mode: "pets_only" | "away";
  vacation: boolean;
  pet_active: boolean;
}
