"""Work out the statistics page from the recorded heating data (managers/heating_stats.py)."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from datetime import date, datetime, time, timedelta
from statistics import median
from typing import Any

from ..managers.heating_stats import CUT_END, CUT_START

SHORT_MINUTES = 20
# Samples come every 30 s: a change of rooms within this time is no stop
JOIN_S = 60
# Share of a day that must be known before its energy is compared with the weather
COMPLETE_DAY_S = 0.8 * 86400
# Base of the Italian degree days
DEGREE_DAY_BASE = 20.0
WAIT_REASONS = ("power", "min_off", "start_margin", "max_active")


def _round(value: float | None, digits: int = 1) -> float | None:
    return None if value is None else round(value, digits)


def _percent(part: float, whole: float) -> int | None:
    return round(100 * part / whole) if whole else None


def find_blocks(
    runs: Iterable[list[Any]], members: Collection[str], gaps: Collection[list[float]] = ()
) -> list[dict[str, Any]]:
    """Merge the overlapping runs of *members*.

    ``minutes`` is None when the block's start or end is not known, ``pause_minutes`` (since
    the block before) when that pause is not.
    """
    blocks: list[dict[str, Any]] = []
    for entity_id, start, end, flags in sorted((run for run in runs if run[0] in members), key=lambda run: run[1]):
        if blocks and start <= blocks[-1]["end"] + JOIN_S:
            block = blocks[-1]
            block["units"].add(entity_id)
        else:
            block = {
                "start": start,
                "end": start,
                "units": {entity_id},
                "runs": [],
                "cut_start": bool(flags & CUT_START),
            }
            blocks.append(block)
        if end >= block["end"]:
            block["end"], block["cut_end"] = end, bool(flags & CUT_END)
        block["runs"].append((start, end))

    previous: dict[str, Any] | None = None
    for block in blocks:
        known = not block["cut_start"] and not block["cut_end"]
        block["minutes"] = round((block["end"] - block["start"]) / 60, 1) if known else None
        block["overlap_minutes"] = round(_overlap(block.pop("runs")) / 60, 1)
        block["pause_minutes"] = None
        if previous is not None and not previous["cut_end"] and not block["cut_start"]:
            pause = (previous["end"], block["start"])
            if not any(gap[0] < pause[1] and gap[1] > pause[0] for gap in gaps):
                block["pause_minutes"] = round((pause[1] - pause[0]) / 60, 1)
        previous = block
    return blocks


def _overlap(runs: list[tuple[float, float]]) -> float:
    """Seconds with at least two runs at once."""
    # An end sorts before a start at the same time
    edges = sorted([(start, 1) for start, _ in runs] + [(end, -1) for _, end in runs])
    total, active, since = 0.0, 0, 0.0
    for at, change in edges:
        if active >= 2:
            total += at - since
        active += change
        since = at
    return total


def _degree_days(day: dict[str, Any]) -> float | None:
    """Heating degree days, None without enough outdoor readings."""
    total, seconds = day["o"]
    return max(0.0, DEGREE_DAY_BASE - total / seconds) if seconds >= COMPLETE_DAY_S else None


def _group_energy(days: dict[str, dict[str, Any]], members: list[str], today: str) -> dict[str, Any]:
    measured: float | None = None
    compared_kwh = compared_degree_days = 0.0
    compared_days = 0
    for key, day in days.items():
        readings = [day["e"][eid] for eid in members if eid in day["e"]]
        if not readings:
            continue
        kwh = sum(reading[0] for reading in readings)
        measured = (measured or 0.0) + kwh
        degree_days = _degree_days(day)
        if (
            key != today
            and degree_days is not None
            and day["s"] >= COMPLETE_DAY_S
            and len(readings) == len(members)
            and all(reading[1] >= COMPLETE_DAY_S for reading in readings)
        ):
            compared_kwh += kwh
            compared_degree_days += degree_days
            compared_days += 1
    return {
        "kwh": _round(measured, 2),
        "kwh_per_degree_day": _round(compared_kwh / compared_degree_days, 3) if compared_degree_days else None,
        "energy_days": compared_days,
    }


def _summarize_group(
    blocks: list[dict[str, Any]], days: dict[str, dict[str, Any]], members: list[str], today: str, price: float
) -> dict[str, Any]:
    observed = sum(day["s"] for day in days.values())
    timed = [block["minutes"] for block in blocks if block["minutes"] is not None]
    pauses = [block["pause_minutes"] for block in blocks if block["pause_minutes"] is not None]
    run_seconds = sum(block["end"] - block["start"] for block in blocks)
    energy = _group_energy(days, members, today)
    return {
        "observed_hours": round(observed / 3600, 1),
        "blocks": len(blocks),
        "blocks_per_day": round(len(blocks) * 86400 / observed, 1) if observed else None,
        "median_minutes": _round(median(timed)) if timed else None,
        "timed_blocks": len(timed),
        "short_blocks": sum(minutes < SHORT_MINUTES for minutes in timed),
        "median_pause": _round(median(pauses)) if pauses else None,
        "pauses": len(pauses),
        "short_pauses": sum(minutes < SHORT_MINUTES for minutes in pauses),
        "single_share": _percent(sum(len(block["units"]) == 1 for block in blocks), len(blocks)),
        "overlap_share": _percent(sum(block["overlap_minutes"] for block in blocks) * 60, run_seconds),
        "run_hours": round(run_seconds / 3600, 1),
        **energy,
        "cost": _round(energy["kwh"] * price, 2) if energy["kwh"] is not None and price > 0 else None,
    }


def _summarize_system(
    days: dict[str, dict[str, Any]], boiler_runs: list[list[Any]] | None, today: str
) -> dict[str, Any]:
    rooms: dict[str, list[float]] = {}
    waits = dict.fromkeys(WAIT_REASONS, 0.0)
    outdoor = [0.0, 0.0]
    for day in days.values():
        outdoor = [outdoor[0] + day["o"][0], outdoor[1] + day["o"][1]]
        for reason in WAIT_REASONS:
            waits[reason] += day["w"].get(reason, 0)
        for area_id, values in day["r"].items():
            rooms[area_id] = [a + b for a, b in zip(rooms.get(area_id, [0, 0, 0]), values, strict=True)]
    rooms = {area_id: values for area_id, values in rooms.items() if values[0]}
    comfort_seconds = sum(values[0] for values in rooms.values())
    degree_days = [value for key, day in days.items() if key != today and (value := _degree_days(day)) is not None]
    return {
        "observed_hours": round(sum(day["s"] for day in days.values()) / 3600, 1),
        "switches": sum(day["x"] for day in days.values()),
        "boiler_starts": None if boiler_runs is None else len(boiler_runs),
        "boiler_hours": None if boiler_runs is None else round(sum(r[2] - r[1] for r in boiler_runs) / 3600, 1),
        "wait_hours": {reason: round(seconds / 3600, 1) for reason, seconds in waits.items()},
        "outdoor": _round(outdoor[0] / outdoor[1]) if outdoor[1] else None,
        "degree_days": round(sum(degree_days), 1) if degree_days else None,
        "shortfall": _round(sum(v[2] for v in rooms.values()) / comfort_seconds, 2) if comfort_seconds else None,
        "rooms": {
            area_id: {"below_share": _percent(values[1], values[0]), "shortfall": round(values[2] / values[0], 2)}
            for area_id, values in sorted(rooms.items())
        },
    }


def build_report(
    data: dict[str, Any],
    *,
    groups: list[dict[str, Any]],
    acs: Collection[str],
    boiler: str,
    price: float,
    now: datetime,
    days: int,
    timeline_day: str | None = None,
) -> dict[str, Any]:
    """Everything the statistics page shows.

    *now* is local time. The period is the last *days* local days with today, compared with
    the same number of days before. A block belongs to the day it starts on.
    """
    zone = now.tzinfo

    def midnight(day: date) -> float:
        return datetime.combine(day, time(), zone).timestamp()

    def day_of(timestamp: float) -> str:
        return datetime.fromtimestamp(timestamp, zone).date().isoformat()

    def dates(last: date) -> list[str]:
        return [(last - timedelta(days=ago)).isoformat() for ago in range(days - 1, -1, -1)]

    def stored(keys: Collection[str]) -> dict[str, dict[str, Any]]:
        return {key: data["days"][key] for key in keys if key in data["days"]}

    today = now.date().isoformat()
    current = dates(now.date())
    previous = dates(now.date() - timedelta(days=days))
    has_previous = any(day["s"] for day in stored(previous).values())
    # A run still going on has no end yet
    runs = [*data["runs"], *([eid, run[0], run[1], run[2] | CUT_END] for eid, run in data["open"].items())]

    grouped = [
        {"id": group["id"], "name": group.get("name", ""), "members": [m for m in group["members"] if m in acs]}
        for group in groups
    ]
    in_group = {member for group in grouped for member in group["members"]}
    grouped += [{"id": eid, "name": "", "members": [eid]} for eid in acs if eid not in in_group]

    group_reports = []
    for group in grouped:
        members = group["members"]
        if not members:
            continue
        by_day: dict[str, list[dict[str, Any]]] = {}
        for block in find_blocks(runs, members, data["gaps"]):
            by_day.setdefault(day_of(block["start"]), []).append(block)

        def summarize(
            keys: Collection[str], members: list[str] = members, by_day: dict[str, list[dict[str, Any]]] = by_day
        ) -> dict[str, Any]:
            blocks = [block for key in keys for block in by_day.get(key, [])]
            return _summarize_group(blocks, stored(keys), members, today, price)

        daily = []
        for key in current:
            summary = summarize([key])
            if not summary["observed_hours"]:
                summary.update(dict.fromkeys(("blocks", "run_hours", "short_blocks", "short_pauses")))
            daily.append({"date": key, **summary})
        group_reports.append(
            {
                **group,
                "current": summarize(current),
                "previous": summarize(previous) if has_previous else None,
                "days": daily,
            }
        )

    def summarize_system(keys: Collection[str]) -> dict[str, Any]:
        boiler_runs = [run for run in runs if run[0] == boiler and day_of(run[1]) in keys] if boiler else None
        return _summarize_system(stored(keys), boiler_runs, today)

    try:
        shown = date.fromisoformat(timeline_day) if timeline_day else now.date()
    except ValueError:
        shown = now.date()
    start, end = midnight(shown), midnight(shown + timedelta(days=1))
    shown_units = {*acs, *([boiler] if boiler else [])}

    return {
        "since": min((key for key, day in data["days"].items() if day["s"]), default=None),
        "days": days,
        "groups": group_reports,
        "system": {
            "current": summarize_system(current),
            "previous": summarize_system(previous) if has_previous else None,
            "days": [{"date": key, **summarize_system([key])} for key in current],
        },
        "timeline": {
            "date": shown.isoformat(),
            "start": start,
            "end": end,
            "runs": [
                [eid, max(run_start, start), min(run_end, end)]
                for eid, run_start, run_end, _ in sorted(runs, key=lambda run: run[1])
                if eid in shown_units and run_start < end and run_end > start
            ],
            "gaps": [[max(gap[0], start), min(gap[1], end)] for gap in data["gaps"] if gap[0] < end and gap[1] > start],
        },
        "changes": [
            {"ts": ts, "key": key, "old": old, "new": new}
            for ts, key, old, new in data["changes"]
            if day_of(ts) in current
        ],
    }
