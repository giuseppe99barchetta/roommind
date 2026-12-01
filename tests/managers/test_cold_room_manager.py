"""When a room alert is due, repeated and over."""

from custom_components.roommind.managers.cold_room_manager import REPEAT_S, ColdRoomManager

MINUTE = 60


def _update(manager, minute, temp, *, stale=False, threshold=15.0, delay=30):
    return manager.update("room", temp, stale, threshold, delay * MINUTE, minute * MINUTE)


def test_an_alert_needs_the_whole_delay():
    manager = ColdRoomManager()
    assert _update(manager, 0, 14.0) == {}
    assert _update(manager, 29, 14.0) == {}
    assert _update(manager, 30, 14.0) == {"cold": True}
    assert _update(manager, 31, 14.0) == {}


def test_a_warm_moment_starts_the_delay_again():
    manager = ColdRoomManager()
    _update(manager, 0, 14.0)
    _update(manager, 20, 15.5)
    _update(manager, 21, 14.0)
    assert _update(manager, 50, 14.0) == {}
    assert _update(manager, 51, 14.0) == {"cold": True}


def test_it_ends_half_a_degree_above_the_limit_and_can_start_again():
    manager = ColdRoomManager()
    _update(manager, 0, 14.0)
    _update(manager, 30, 14.0)
    assert _update(manager, 31, 15.4) == {}
    assert _update(manager, 32, 15.5) == {"cold": False}
    _update(manager, 33, 14.0)
    assert _update(manager, 63, 14.0) == {"cold": True}


def test_exactly_at_the_limit_is_not_cold():
    manager = ColdRoomManager()
    _update(manager, 0, 15.0)
    assert _update(manager, 60, 15.0) == {}


def test_it_repeats_while_the_room_stays_cold():
    manager = ColdRoomManager()
    _update(manager, 0, 14.0)
    _update(manager, 30, 14.0)
    repeat = 30 + REPEAT_S / MINUTE
    assert _update(manager, repeat - 1, 14.0) == {}
    assert _update(manager, repeat, 14.0) == {"cold": True}


def test_a_missing_or_old_reading_has_its_own_alert():
    for temp, stale in ((None, False), (18.0, True)):
        manager = ColdRoomManager()
        _update(manager, 0, temp, stale=stale)
        assert _update(manager, 30, temp, stale=stale) == {"no_reading": True}
        assert _update(manager, 31, 18.0) == {"no_reading": False}


def test_a_missing_reading_does_not_end_a_cold_alert():
    manager = ColdRoomManager()
    _update(manager, 0, 14.0)
    _update(manager, 30, 14.0)
    assert _update(manager, 31, None) == {}
    assert _update(manager, 32, 16.0) == {"cold": False}


def test_a_sensor_that_comes_and_goes_does_not_alert_each_time():
    manager = ColdRoomManager()
    _update(manager, 0, None)
    assert _update(manager, 30, None) == {"no_reading": True}
    assert _update(manager, 31, 18.0) == {"no_reading": False}
    _update(manager, 32, None)
    assert _update(manager, 70, None) == {}
    assert _update(manager, 30 + REPEAT_S / MINUTE, None) == {"no_reading": True}


def test_no_limit_switches_both_alerts_off():
    manager = ColdRoomManager()
    _update(manager, 0, 14.0)
    _update(manager, 30, 14.0)
    assert _update(manager, 31, 14.0, threshold=0) == {"cold": False}
    assert _update(manager, 99, None, threshold=0) == {}


def test_a_removed_room_is_forgotten():
    manager = ColdRoomManager()
    _update(manager, 0, 14.0)
    _update(manager, 30, 14.0)
    assert manager.forget_except({"other"}) == {("room", "cold")}
    assert _update(manager, 31, 14.0) == {}
