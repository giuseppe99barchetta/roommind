"""Window pause regressions: sensor dropouts, restarts, several windows, diagnostics.

Each poll does what the coordinator does: ``resolve_raw`` and, unless pending,
``update`` with the room's delays.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from custom_components.roommind.const import MAX_SENSOR_STALENESS
from custom_components.roommind.managers.window_manager import WindowManager

ROOM = "sala"
A = "binary_sensor.window_a"
B = "binary_sensor.window_b"
OPEN_DELAY = 120
CLOSE_DELAY = 180


class Poller:
    """Drive a WindowManager on a fake clock like the 30 s coordinator poll."""

    def __init__(self, wm: WindowManager | None = None, start: float = 10_000.0) -> None:
        self.wm = wm or WindowManager()
        self.now = start
        self._patch = patch("custom_components.roommind.managers.window_manager.time")

    def __enter__(self) -> Poller:
        self._time = self._patch.start()
        self._time.time.side_effect = lambda: self.now
        return self

    def __exit__(self, *exc: object) -> None:
        self._patch.stop()

    def poll(self, states: dict[str, str | None], advance: float = 30.0, **kw) -> bool:
        """Advance the clock, then poll; returns the effective pause."""
        self.now += advance
        raw = self.wm.resolve_raw(ROOM, states, **kw)
        if raw is None:
            return self.wm.is_paused(ROOM)
        return self.wm.update(ROOM, raw, OPEN_DELAY, CLOSE_DELAY, 15)

    def poll_for(self, seconds: float, states: dict[str, str | None], **kw) -> list[bool]:
        return [self.poll(states, **kw) for _ in range(int(seconds // 30))]


def test_off_unavailable_unknown_off_never_pauses():
    with Poller() as p:
        assert p.poll({A: "off"}) is False
        assert p.poll({A: "unavailable"}) is False
        assert p.poll({A: "unknown"}) is False
        assert p.poll({A: "off"}) is False
        assert not p.wm.is_pending(ROOM)


def test_on_unavailable_off_releases_after_close_delay():
    with Poller() as p:
        p.poll_for(OPEN_DELAY + 30, {A: "on"})
        assert p.wm.is_paused(ROOM)
        assert p.poll({A: "unavailable"}) is True  # keeps the last known open
        assert p.poll({A: "off"}) is True  # countdown starts on "off", no "on → off" needed
        assert p.poll_for(CLOSE_DELAY - 30, {A: "off"})[-1] is True
        assert p.poll({A: "off"}) is False


def test_restart_with_window_closed():
    with Poller() as p:  # fresh manager = after a restart
        assert p.poll({A: "unknown"}) is False
        assert p.wm.is_pending(ROOM)
        assert p.poll({A: "off"}) is False
        assert not p.wm.is_pending(ROOM)


def test_restart_with_window_open_pauses_at_once():
    with Poller() as p:
        assert p.poll({A: "unknown"}) is False
        assert p.poll({A: "on"}) is True  # first observation skips open_delay


def test_long_unavailability_then_recovery():
    with Poller() as p:
        p.poll_for(OPEN_DELAY + 30, {A: "on"})
        # Dead for longer than the grace period: counts as closed, then the close delay
        p.poll_for(MAX_SENSOR_STALENESS + CLOSE_DELAY + 60, {A: "unavailable"})
        assert p.wm.is_paused(ROOM) is False
        assert p.poll({A: "off"}) is False  # recovery keeps it released


def test_lost_close_event_still_releases():
    with Poller() as p:
        p.poll_for(OPEN_DELAY + 30, {A: "on"})
        # The next thing seen is "off": the transition itself was never observed
        results = p.poll_for(CLOSE_DELAY + 30, {A: "off"})
        assert results[-1] is False


def test_two_windows_release_only_when_both_closed():
    with Poller() as p:
        p.poll_for(OPEN_DELAY + 30, {A: "on", B: "off"})
        assert p.wm.is_paused(ROOM)
        assert all(p.poll_for(CLOSE_DELAY + 60, {A: "off", B: "on"}))
        # Both closed: the countdown starts from the last closure
        assert p.poll_for(CLOSE_DELAY, {A: "off", B: "off"})[-1] is True  # 150 s after the closure
        assert p.poll({A: "off", B: "off"}) is False


def test_opening_shorter_than_open_delay_never_pauses():
    with Poller() as p:
        p.poll({A: "off"})
        assert not any(p.poll_for(OPEN_DELAY - 30, {A: "on"}))
        assert p.poll({A: "off"}) is False


def test_reopen_during_countdown_restarts_it():
    with Poller() as p:
        p.poll_for(OPEN_DELAY + 30, {A: "on"})
        p.poll_for(CLOSE_DELAY - 60, {A: "off"})
        assert p.poll({A: "on"}) is True
        assert ROOM not in p.wm._closed_since
        # A new close needs the full delay again
        assert p.poll_for(CLOSE_DELAY, {A: "off"})[-1] is True  # 150 s after the new closure
        assert p.poll({A: "off"}) is False


def test_repeated_polls_do_not_reset_timers():
    with Poller() as p:
        p.poll({A: "off"})
        p.poll({A: "on"})
        opened = p.wm._open_since[ROOM]
        p.poll({A: "on"})
        assert p.wm._open_since[ROOM] == opened
        p.poll_for(OPEN_DELAY, {A: "on"})
        p.poll({A: "off"})
        closed = p.wm._closed_since[ROOM]
        p.poll({A: "off"})
        p.poll({A: "off"})
        assert p.wm._closed_since[ROOM] == closed


def test_inconsistent_internal_pause_is_reconciled():
    with Poller() as p:
        p.poll({A: "off"})
        p.wm._paused[ROOM] = True  # stuck internal state, sensor really closed
        assert p.poll_for(CLOSE_DELAY + 30, {A: "off"})[-1] is False


# The 7–8 Dec history, seconds from 21:28:00: 09:02:31.5 is 11 h 34 min 31.5 s later
_OPEN_AT = 41_671.5
_CLOSE_AT = 41_672.1


def _cucina_state(t: float) -> str | None:
    state = "off"
    for at, value in ((48.4, "unavailable"), (50.2, "unknown"), (171.4, "off"), (_OPEN_AT, "on"), (_CLOSE_AT, "off")):
        if at <= t:
            state = value
    return state


@pytest.mark.parametrize("phase", [0.5, 10.0, 20.0, 11.3])  # 11.3: a poll lands inside the 0.6 s "on"
def test_real_cucina_history_never_pauses(phase):
    seen = []
    with Poller(start=50.5 + phase - 30) as p:
        while p.now < _CLOSE_AT + 600:
            state = _cucina_state(p.now + 30)
            seen.append(state)
            assert p.poll({A: state}) is False
    assert ("on" in seen) is (phase == 11.3)  # the designated phase really samples the opening


def test_describe_names_the_holder_and_time_to_release():
    with Poller() as p:
        p.poll({A: "off", B: "off"}, public=frozenset({A, B}))
        p.poll_for(OPEN_DELAY + 30, {A: "on", B: "off"}, public=frozenset({A, B}))
        info = p.wm.describe(ROOM, CLOSE_DELAY)
        assert info["paused"] is True
        assert info["holding"] == [A]
        assert info["unlock_in"] is None
        assert info["sensors"][A] == {"state": "on", "last_known": "open", "unavailable_for": None, "private": False}

        p.poll({A: "off", B: "off"})
        p.poll({A: "off", B: "off"})
        info = p.wm.describe(ROOM, CLOSE_DELAY)
        assert info["holding"] == []
        assert info["last_holders"]["sensors"] == {A: False}  # still names who held the pause
        assert info["unlock_in"] == CLOSE_DELAY - 30

        p.poll_for(CLOSE_DELAY, {A: "off", B: "off"})
        assert p.wm.describe(ROOM, CLOSE_DELAY)["last_holders"] is None


def test_describe_reports_the_polled_state_not_a_later_one():
    with Poller() as p:
        p.poll({A: "on"})
        info = p.wm.describe(ROOM, CLOSE_DELAY)  # describe takes no fresh state
        assert info["sensors"][A]["state"] == "on"
        assert info["observed_ago"] == 0
        assert info["observed_at"] == p.now
        p.now += 120
        later = p.wm.describe(ROOM, CLOSE_DELAY)
        assert later["observed_at"] == info["observed_at"]  # stable across exports
        assert later["observed_ago"] == 120


def test_describe_dropout_keeps_the_open_sensor_as_holder():
    with Poller() as p:
        p.poll_for(OPEN_DELAY + 30, {A: "on", B: "off"}, public=frozenset({A, B}))
        p.poll({A: "unavailable", B: "unavailable"})
        info = p.wm.describe(ROOM, CLOSE_DELAY)
        assert info["holding"] == [A]
        assert info["sensors"][A]["last_known"] == "open"
        assert info["sensors"][B]["last_known"] == "closed"
        assert info["sensors"][A]["unavailable_for"] == 0
        assert info["sensors"][A]["private"] is False  # sticky through the dropout


def test_paused_and_pending_past_deadline_has_no_unlock_time():
    with Poller() as p:
        p.poll({A: "on", B: "unknown"})
        assert p.wm.is_paused(ROOM)
        p.poll({A: "off", B: "off"})  # countdown starts
        # A newly configured sensor with no state: pending, update() skipped
        for _ in range(CLOSE_DELAY // 30 + 2):
            assert p.poll({A: "off", B: "off", "binary_sensor.c": None}) is True
        info = p.wm.describe(ROOM, CLOSE_DELAY)
        assert info["pending"] is True
        assert info["unlock_in"] is None
        assert info["holding"] == ["binary_sensor.c"]
        # The sensor resolves closed: the existing timer releases at once
        assert p.poll({A: "off", B: "off", "binary_sensor.c": "off"}) is False


def test_confirmed_open_needs_two_consecutive_on_polls():
    with Poller() as p:
        p.poll({A: "on"})
        assert p.wm.confirmed_open(ROOM) is False
        p.poll({A: "on"})
        assert p.wm.confirmed_open(ROOM) is True
        p.poll({A: "off"})  # closed countdown
        assert p.wm.confirmed_open(ROOM) is False
        p.poll({A: "on"})
        assert p.wm.confirmed_open(ROOM) is False
        p.poll({A: "unavailable"})  # dropout holding the last reading
        assert p.wm.confirmed_open(ROOM) is False
        p.poll({A: "on"})
        assert p.wm.confirmed_open(ROOM) is False
        p.poll({A: "on"})
        assert p.wm.confirmed_open(ROOM) is True


def test_privacy_private_wins_and_sticks_through_dropout():
    with Poller() as p:
        p.poll({A: "on"}, public=frozenset({A}))
        assert p.wm.describe(ROOM, 0)["sensors"][A]["private"] is False
        p.poll({A: "unavailable"}, private=frozenset({A}))  # added to occupancy while unavailable
        assert p.wm.describe(ROOM, 0)["last_holders"]["sensors"] == {A: True}
        p.poll({A: "unavailable"})  # no signal: keeps private
        assert p.wm.describe(ROOM, 0)["sensors"][A]["private"] is True
        p.poll({A: "off"}, public=frozenset({A}))  # reliable public reading clears it
        assert p.wm.describe(ROOM, 0)["sensors"][A]["private"] is False


def test_remove_room_clears_diagnostics():
    with Poller() as p:
        p.poll({A: "on"})
        p.poll({A: "on"})
        p.wm.remove_room(ROOM)
        info = p.wm.describe(ROOM, CLOSE_DELAY)
        assert info["observed_at"] is None
        assert info["observed_ago"] is None
        assert info["sensors"] == {}
        assert info["last_holders"] is None
        assert p.wm.confirmed_open(ROOM) is False
