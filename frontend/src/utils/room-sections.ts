import type { TranslationKey } from "./localize";

/** The room page's sub-pages, `/room/<area>/<section>`, and their titles. */
export const ROOM_SECTIONS = {
  control: "room.section.control",
  schedule: "room.section.schedule",
  comfort: "room.section.comfort",
  devices: "room.section.devices",
  sensors: "room.section.sensors",
  humidity: "dehumidifier.title",
  covers: "room.section.covers",
  presence: "room.section.presence",
  area: "room.section.area",
} satisfies Record<string, TranslationKey>;

export type RoomSection = keyof typeof ROOM_SECTIONS;

export const roomSection = (value: string): RoomSection | "" =>
  Object.prototype.hasOwnProperty.call(ROOM_SECTIONS, value) ? (value as RoomSection) : "";
