"""A group runs at most N heads at once; slots are held until the devices show the truth."""

from __future__ import annotations

import pytest

from custom_components.roommind.managers import compressor_group_manager as module
from custom_components.roommind.managers.compressor_group_manager import CompressorGroupManager

A, B, C = "climate.a", "climate.b", "climate.c"


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(module, "monotonic", lambda: now[0])
    return now


def _group(cap=2, **extra):
    manager = CompressorGroupManager()
    manager.load_groups(
        [{"id": "g", "name": "Outdoor", "members": [A, B, C], "max_active_members": cap, "min_off_minutes": 5, **extra}]
    )
    return manager


def test_without_a_cap_nothing_changes(clock):
    manager = _group(cap=0)
    manager.update_member(A, True)
    manager.update_member(B, True)
    assert manager.activation_block_reason(C) is None


def test_a_full_group_refuses_a_third_but_never_a_member_it_counts(clock):
    manager = _group()
    manager.update_member(A, True)
    manager.update_member(B, True)
    assert manager.activation_block_reason(C) == "max_active"
    assert not manager.check_can_activate(C)
    assert manager.check_can_activate(A)


def test_a_claim_takes_the_last_slot_and_is_given_back_if_never_sent(clock):
    manager = _group()
    manager.update_member(A, True)
    manager.claim(B, "room_b")
    assert manager.activation_block_reason(C) == "max_active"
    manager.drop_planned("room_b")
    assert manager.activation_block_reason(C) is None


def test_a_sent_start_keeps_its_slot_until_it_shows_or_expires(clock):
    manager = _group()
    manager.update_member(A, True)
    manager.dispatch(B, "room_b")
    manager.drop_planned("room_b")  # Sent: a cycle's cleanup does not touch it
    assert manager.activation_block_reason(C) == "max_active"
    clock[0] += 179
    assert manager.activation_block_reason(C) == "max_active"
    clock[0] += 2
    assert manager.activation_block_reason(C) is None


def test_a_failed_off_keeps_the_slot_until_a_known_state_shows_it_off(clock):
    """Cap 2, A and B on, A's OFF fails: C must wait, also while A is unavailable."""
    manager = _group()
    manager.update_member(A, True)
    manager.update_member(B, True)
    manager.stop_member(A, confirmed=False)
    assert manager.activation_block_reason(C) == "max_active"
    manager.observe(A, known=False, active=False)  # unavailable
    assert manager.activation_block_reason(C) == "max_active"
    manager.observe(A, known=True, active=False)
    assert manager.activation_block_reason(C) is None


def test_the_off_time_starts_at_the_confirmed_stop(clock):
    """A failed OFF at minute 0, the real stop at minute 6: the full 5 minutes count from minute 6."""
    manager = _group(cap=0)
    manager.update_member(A, True)
    manager.stop_member(A, confirmed=False)
    assert manager.activation_block_reason(B) == "min_off"  # It may have stopped: no joining
    clock[0] += 360
    manager.observe(A, known=True, active=False, stopped_at=clock[0])
    assert manager.activation_block_reason(B) == "min_off"
    clock[0] += 299
    assert manager.activation_block_reason(B) == "min_off"
    clock[0] += 2
    assert manager.activation_block_reason(B) is None


def test_a_stopping_head_has_no_minimum_run(clock):
    manager = _group(cap=0)
    manager.update_member(A, True)
    manager.stop_member(A, confirmed=False)
    assert not manager.check_must_stay_active(A)


def test_after_a_restart_running_heads_are_counted_once(clock):
    manager = _group()
    manager.seed_running({A, B})
    assert manager.activation_block_reason(C) == "max_active"
    manager.stop_member(A, confirmed=True)
    manager.seed_running({A, B})  # Only once
    assert manager.activation_block_reason(C) is None


def test_a_head_started_elsewhere_takes_a_slot(clock):
    manager = _group()
    manager.update_member(A, True)
    manager.observe(B, known=True, active=True)
    assert manager.activation_block_reason(C) == "max_active"


def test_a_late_report_never_turns_a_stop_back_into_a_run(clock):
    """Cloud lag: the head still shows heat after RoomMind stopped it. No new minimum run."""
    manager = _group(cap=0)
    manager.update_member(A, True)
    clock[0] += 1000
    manager.stop_member(A, confirmed=False)
    manager.observe(A, known=True, active=True)
    assert not manager.check_must_stay_active(A)
    manager.stop_member(A, confirmed=False)  # Next cycle, still showing heat
    assert manager.activation_block_reason(B) == "min_off"
    manager.observe(A, known=True, active=False, stopped_at=clock[0])
    assert manager.activation_block_reason(B) == "min_off"
    clock[0] += 301
    assert manager.activation_block_reason(B) is None


def test_a_remote_start_holds_a_slot_without_a_minimum_run(clock):
    manager = _group(cap=1)
    manager.observe(A, known=True, active=True)
    assert not manager.check_must_stay_active(A)
    assert manager.activation_block_reason(B) == "max_active"
    manager.stop_member(A, confirmed=False)  # Its room idles it; still showing on
    assert manager.activation_block_reason(B) == "max_active"
    manager.observe(A, known=True, active=False, stopped_at=clock[0])
    assert manager.activation_block_reason(B) == "min_off"


def test_a_sent_start_keeps_its_claim_until_the_device_shows_it():
    from custom_components.roommind.managers.compressor_group_manager import CompressorGroupManager

    manager = CompressorGroupManager()
    manager.load_groups([{"id": "g", "name": "g", "members": ["a", "b"], "max_active_members": 1}])
    manager.dispatch("a", "room")
    manager.update_member("a", True)  # Commanded on, not seen yet
    assert manager.has_claim("a")
    manager.observe("a", True, True)
    assert not manager.has_claim("a")
    assert manager.activation_block_reason("b") == "max_active"


def test_a_claimed_head_seen_running_keeps_its_slot_after_the_claim_expires(monkeypatch):
    from custom_components.roommind.managers import compressor_group_manager as module
    from custom_components.roommind.managers.compressor_group_manager import CompressorGroupManager

    clock = [1000.0]
    monkeypatch.setattr(module, "monotonic", lambda: clock[0])
    manager = CompressorGroupManager()
    manager.load_groups([{"id": "g", "name": "g", "members": ["a", "b"], "max_active_members": 1}])
    manager.dispatch("a", "room")
    manager.observe("a", True, True)  # Seen running before any room tracked it
    clock[0] += 1000
    assert manager.activation_block_reason("b") == "max_active"


def _clocked(monkeypatch, members=("a", "b"), cap=0):
    from custom_components.roommind.managers import compressor_group_manager as module
    from custom_components.roommind.managers.compressor_group_manager import CompressorGroupManager

    clock = [1000.0]
    monkeypatch.setattr(module, "monotonic", lambda: clock[0])
    manager = CompressorGroupManager()
    manager.load_groups(
        [{"id": "g", "name": "g", "members": list(members), "max_active_members": cap, "min_off_minutes": 5}]
    )
    return manager, clock


def test_a_stop_under_way_is_not_undone_by_its_start_claim(monkeypatch):
    manager, _ = _clocked(monkeypatch, cap=2)
    manager.dispatch("a", "room")
    manager.update_member("a", True)
    manager.stop_member("a", confirmed=False)  # OFF sent, the cloud still shows heat
    manager.observe("a", True, True)
    assert manager.is_stopping("a")


@pytest.mark.parametrize("order", [("a", "b"), ("b", "a")])
def test_min_off_counts_from_the_latest_stop_in_any_order(monkeypatch, order):
    manager, clock = _clocked(monkeypatch)
    for eid in ("a", "b"):
        manager.update_member(eid, True)  # A run from 1000
    stops = {"a": 1060.0, "b": 1300.0}  # Minutes 1 and 5, both seen off later
    clock[0] = 1350.0
    for eid in order:
        manager.update_member(eid, False, stops[eid])
    clock[0] = 1360.0  # One minute after the later stop, minimum off 5 minutes
    assert not manager.check_can_activate("a")
    clock[0] = 1300.0 + 301
    assert manager.check_can_activate("a")


@pytest.mark.parametrize("order", [("a", "b"), ("b", "a")])
def test_remote_heads_seen_off_count_min_off_from_the_latest_stop(monkeypatch, order):
    manager, clock = _clocked(monkeypatch)
    for eid in ("a", "b"):
        manager.observe(eid, True, True)  # Started from their app
    stops = {"a": 1060.0, "b": 1300.0}
    clock[0] = 1350.0
    for eid in order:
        manager.observe(eid, True, False, stops[eid])
    clock[0] = 1360.0
    assert not manager.check_can_activate("a")
