"""Tests for mold_manager.py — mold risk detection and prevention manager."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from custom_components.roommind.managers.mold_manager import MoldManager


@pytest.fixture
def mm(hass):
    return MoldManager(hass)


def _settings_prevention_notify(**overrides):
    """Return settings with mold prevention + notification enabled."""
    s = {
        "mold_detection_enabled": True,
        "mold_prevention_enabled": True,
        "mold_prevention_notify_enabled": True,
        "mold_notifications_enabled": True,
        "mold_prevention_notify_targets": ["notify.mobile"],
        "mold_humidity_threshold": 70.0,
        "mold_sustained_minutes": 0,
        "mold_prevention_sustained_minutes": 0,
    }
    s.update(overrides)
    return s


@pytest.mark.asyncio
async def test_warning_must_persist_but_critical_risk_responds_faster():
    from unittest.mock import MagicMock

    manager = MoldManager(MagicMock())
    settings = {
        "mold_prevention_enabled": True,
        "mold_prevention_sustained_minutes": 60,
        "mold_notifications_enabled": False,
    }
    with (
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk") as risk,
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
    ):
        risk.return_value = ("warning", 72.0)
        clock.time.return_value = 1000
        first = await manager.evaluate("studio", "Studio", 25, 65, 20, settings, can_dry=True)
        assert not first.prevention_active
        clock.time.return_value = 4599
        before = await manager.evaluate("studio", "Studio", 25, 65, 20, settings, can_dry=True)
        assert not before.prevention_active
        clock.time.return_value = 4600
        ready = await manager.evaluate("studio", "Studio", 25, 65, 20, settings, can_dry=True)
        assert ready.prevention_active and ready.prevention_strategy == "dry"

        # Critical risk responds after 10 minutes rather than 60.
        risk.return_value = ("critical", 83.0)
        clock.time.return_value = 2000
        urgent = await manager.evaluate("bagno", "Bagno", 23, 75, 5, settings, can_dry=True)
        assert not urgent.prevention_active
        clock.time.return_value = 2600
        urgent = await manager.evaluate("bagno", "Bagno", 23, 75, 5, settings, can_dry=True)
        assert urgent.prevention_active and urgent.prevention_strategy == "dry"


@pytest.mark.asyncio
async def test_prevention_uses_hysteresis_and_minimum_run_time():
    from unittest.mock import MagicMock

    manager = MoldManager(MagicMock())
    settings = {
        "mold_prevention_enabled": True,
        "mold_prevention_sustained_minutes": 0,
        "mold_notifications_enabled": False,
    }
    with (
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk") as risk,
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification"),
    ):
        clock.time.return_value = 1000
        risk.return_value = ("warning", 72.0)
        assert (await manager.evaluate("studio", "Studio", 25, 70, 15, settings, can_dry=True)).prevention_active
        clock.time.return_value = 1300
        risk.return_value = ("ok", 68.0)
        assert (await manager.evaluate("studio", "Studio", 25, 60, 15, settings, can_dry=True)).prevention_active
        risk.return_value = ("ok", 60.0)
        assert (await manager.evaluate("studio", "Studio", 25, 55, 15, settings, can_dry=True)).prevention_active
        clock.time.return_value = 1601
        assert not (await manager.evaluate("studio", "Studio", 25, 55, 15, settings, can_dry=True)).prevention_active
        assert manager._prevention_started == {}


# --- prevention activation notification (lines 143-156) ---


@pytest.mark.asyncio
async def test_prevention_activation_sends_notification(mm):
    """When prevention activates for first time, notification is sent."""
    settings = _settings_prevention_notify()

    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("warning", 75.0),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ) as mock_notify,
    ):
        result = await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=23.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
            can_dry=True,
            celsius_delta_to_ha_fn=lambda x: x,
            ha_temp_unit_str_fn=lambda: "°C",
        )

    assert result.prevention_active is True
    assert mock_notify.call_count >= 1
    # Check that prevention notification was sent (not just detection)
    prevention_call = [c for c in mock_notify.call_args_list if c.kwargs.get("tag_suffix") == "prevention"]
    assert len(prevention_call) == 1


@pytest.mark.asyncio
async def test_prevention_notification_not_sent_without_helper_fns(mm):
    """Prevention notification skipped if celsius_delta_to_ha_fn is None."""
    settings = _settings_prevention_notify()

    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("warning", 75.0),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ) as mock_notify,
    ):
        result = await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=23.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
            can_dry=True,
            celsius_delta_to_ha_fn=None,
            ha_temp_unit_str_fn=None,
        )

    assert result.prevention_active is True
    # Only detection notification, no prevention notification
    prevention_calls = [c for c in mock_notify.call_args_list if c.kwargs.get("tag_suffix") == "prevention"]
    assert len(prevention_calls) == 0


@pytest.mark.asyncio
async def test_prevention_notification_not_sent_on_second_evaluation(mm):
    """Prevention notification only sent on first activation, not repeated."""
    settings = _settings_prevention_notify()

    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("warning", 75.0),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ) as mock_notify,
    ):
        await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=23.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
            can_dry=True,
            celsius_delta_to_ha_fn=lambda x: x,
            ha_temp_unit_str_fn=lambda: "°C",
        )
        mock_notify.reset_mock()

        await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=23.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
            can_dry=True,
            celsius_delta_to_ha_fn=lambda x: x,
            ha_temp_unit_str_fn=lambda: "°C",
        )

    prevention_calls = [c for c in mock_notify.call_args_list if c.kwargs.get("tag_suffix") == "prevention"]
    assert len(prevention_calls) == 0


# --- remove_room (lines 182-185) ---


@pytest.mark.asyncio
async def test_remove_room_clears_state(mm):
    """remove_room cleans up all internal state for a room."""
    settings = _settings_prevention_notify()

    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("warning", 75.0),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ),
    ):
        await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=23.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
            can_dry=True,
            celsius_delta_to_ha_fn=lambda x: x,
            ha_temp_unit_str_fn=lambda: "°C",
        )

    assert "living" in mm._risk_since
    assert mm._prevention_active.get("living") is True

    mm.remove_room("living")

    assert "living" not in mm._risk_since
    assert "living" not in mm._prevention_active


def test_remove_room_no_op_for_unknown(mm):
    """remove_room on unknown area_id does not raise."""
    mm.remove_room("nonexistent")


@pytest.mark.asyncio
async def test_prevention_prefers_dehumidification_above_configured_temperature(mm):
    """A dry-capable heat pump is used only above its configured safe temperature."""
    with patch(
        "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
        return_value=("warning", 75.0),
    ):
        result = await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=22.0,
            current_humidity=75.0,
            outdoor_temp=5.0,
            settings=_settings_prevention_notify(mold_prevention_dry_min_temperature=21.5),
            can_dry=True,
        )

    assert result.prevention_strategy == "dry"


@pytest.mark.asyncio
async def test_prevention_does_not_heat_warm_room_when_dry_is_disabled(mm):
    """Disabling DRY must not trigger heat in a room already at 25°C."""
    with patch(
        "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
        return_value=("warning", 75.0),
    ):
        result = await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=25.0,
            current_humidity=75.0,
            outdoor_temp=5.0,
            settings=_settings_prevention_notify(mold_prevention_dehumidification_enabled=False),
            can_dry=True,
        )

    assert result.prevention_strategy is None
    assert result.prevention_active is False


# --- detection notification (tag_suffix="risk") ---


@pytest.mark.asyncio
async def test_detection_notification_sent_on_risk(mm):
    """When mold risk is detected, a notification with tag_suffix='risk' is sent."""
    settings = {
        "mold_detection_enabled": True,
        "mold_prevention_enabled": False,
        "mold_notifications_enabled": True,
        "mold_humidity_threshold": 70.0,
        "mold_sustained_minutes": 0,
    }

    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("warning", 75.0),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ) as mock_notify,
    ):
        result = await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=18.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
        )

    assert result.risk_level == "warning"
    assert mock_notify.call_count == 1
    assert mock_notify.call_args.kwargs["tag_suffix"] == "risk"


# --- hysteresis deactivation ---


@pytest.mark.asyncio
async def test_hysteresis_deactivation(mm):
    """Prevention deactivates when surface_rh drops below threshold minus hysteresis."""
    settings = _settings_prevention_notify()

    # First call: activate prevention
    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("warning", 75.0),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ),
    ):
        r1 = await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=23.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
            can_dry=True,
            celsius_delta_to_ha_fn=lambda x: x,
            ha_temp_unit_str_fn=lambda: "°C",
        )
    assert r1.prevention_active is True
    assert mm._prevention_active["living"] is True

    # Second call: surface_rh drops well below MOLD_SURFACE_RH_WARNING - MOLD_HYSTERESIS (70 - 5 = 65)
    mm._prevention_started["living"] -= 601  # Minimum runtime has elapsed.
    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("ok", 60.0),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.dismiss_mold_notification",
        ) as mock_dismiss,
    ):
        r2 = await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=21.0,
            current_humidity=50.0,
            outdoor_temp=5.0,
            settings=settings,
            celsius_delta_to_ha_fn=lambda x: x,
            ha_temp_unit_str_fn=lambda: "°C",
        )

    assert r2.prevention_active is False
    assert mm._prevention_active.get("living", False) is False
    # Both risk and prevention notifications dismissed
    assert mock_dismiss.call_count == 2
    dismiss_suffixes = [c[0][2] for c in mock_dismiss.call_args_list]
    assert "risk" in dismiss_suffixes
    assert "prevention" in dismiss_suffixes


# --- sustained_minutes delays notification ---


@pytest.mark.asyncio
async def test_sustained_minutes_delays_notification(mm):
    """With sustained_minutes > 0, notification is not sent until risk persists long enough."""
    settings = {
        "mold_detection_enabled": True,
        "mold_prevention_enabled": False,
        "mold_notifications_enabled": True,
        "mold_humidity_threshold": 70.0,
        "mold_sustained_minutes": 5,
    }

    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("warning", 75.0),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ) as mock_notify,
        patch("custom_components.roommind.managers.mold_manager.time") as mock_time,
    ):
        # First call at t=1000: risk just started
        mock_time.time.return_value = 1000.0
        await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=18.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
        )
        assert mock_notify.call_count == 0, "Should not notify yet (sustained_minutes not met)"

        # Second call at t=1100 (100s later, still < 5 min = 300s)
        mock_time.time.return_value = 1100.0
        await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=18.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
        )
        assert mock_notify.call_count == 0, "Still not sustained long enough"

        # Third call at t=1301 (301s > 300s)
        mock_time.time.return_value = 1301.0
        await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=18.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
        )
        assert mock_notify.call_count == 1, "Now notification should be sent"


# --- dismiss notification on risk clear ---


@pytest.mark.asyncio
async def test_dismiss_notification_on_risk_clear(mm):
    """When risk clears (surface_rh < threshold - hysteresis), dismiss is called."""
    settings = _settings_prevention_notify()

    # Activate prevention first
    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("warning", 75.0),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ),
    ):
        await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=23.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
            can_dry=True,
            celsius_delta_to_ha_fn=lambda x: x,
            ha_temp_unit_str_fn=lambda: "°C",
        )

    # Now clear risk
    mm._prevention_started["living"] -= 601  # Past the minimum run time.
    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("ok", 60.0),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.dismiss_mold_notification",
        ) as mock_dismiss,
    ):
        await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=21.0,
            current_humidity=50.0,
            outdoor_temp=5.0,
            settings=settings,
        )

    # dismiss called for both "risk" and "prevention"
    assert mock_dismiss.call_count == 2


# --- detection disabled skips ---


@pytest.mark.asyncio
async def test_detection_disabled_skips(mm):
    """mold_detection_enabled=False and mold_prevention_enabled=False returns early with no risk."""
    settings = {
        "mold_detection_enabled": False,
        "mold_prevention_enabled": False,
    }

    result = await mm.evaluate(
        area_id="living",
        area_name="Living Room",
        current_temp=18.0,
        current_humidity=90.0,
        outdoor_temp=-5.0,
        settings=settings,
    )

    assert result.risk_level == "ok"
    assert result.surface_rh is None
    assert result.prevention_active is False


# --- no humidity returns early ---


@pytest.mark.asyncio
async def test_no_humidity_returns_early(mm):
    """current_humidity=None returns early with default MoldResult."""
    settings = {
        "mold_detection_enabled": True,
        "mold_prevention_enabled": True,
    }

    result = await mm.evaluate(
        area_id="living",
        area_name="Living Room",
        current_temp=18.0,
        current_humidity=None,
        outdoor_temp=-5.0,
        settings=settings,
    )

    assert result.risk_level == "ok"
    assert result.surface_rh is None
    assert result.prevention_active is False


@pytest.mark.asyncio
async def test_below_warning_never_acts(mm):
    """The old 65 % early zone is gone: below 70 % only advice, never DRY."""
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 0}
    with (
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=("ok", 68.0)),
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
    ):
        for t in (1000, 1000 + 6 * 3600):
            clock.time.return_value = t
            assert not (await mm.evaluate("bed", "Bed", 23, 65, 20, settings, can_dry=True)).prevention_active


@pytest.mark.asyncio
async def test_dry_stops_at_21_and_cannot_restart_during_cooldown(mm):
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 0}
    with (
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=("warning", 73.0)),
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification"),
    ):
        clock.time.return_value = 1000
        start = await mm.evaluate("bed", "Bed", 22, 65, 10, settings, can_dry=True)
        assert start.prevention_active and start.prevention_strategy == "dry"
        clock.time.return_value = 1300
        continue_dry = await mm.evaluate("bed", "Bed", 21.5, 65, 10, settings, can_dry=True)
        assert continue_dry.prevention_active and continue_dry.prevention_strategy == "dry"
        clock.time.return_value = 1600
        stop = await mm.evaluate("bed", "Bed", 21, 65, 10, settings, can_dry=True)
        assert not stop.prevention_active and stop.prevention_strategy is None
        clock.time.return_value = 1700
        assert mm.dry_retry_blocked("bed")
        assert not (await mm.evaluate("bed", "Bed", 23, 65, 10, settings, can_dry=True)).prevention_active
        clock.time.return_value = 5200
        again = await mm.evaluate("bed", "Bed", 23, 65, 10, settings, can_dry=True)
        assert again.prevention_active and again.prevention_strategy == "dry"


@pytest.mark.asyncio
async def test_prevention_never_heats(mm):
    """Below the DRY start temperature, or without DRY at all, nothing is switched on."""
    settings = {
        "mold_prevention_enabled": True,
        "mold_prevention_sustained_minutes": 0,
        # Legacy keys from older installs are ignored.
        "mold_prevention_reheat_enabled": True,
        "mold_prevention_intensity": "strong",
    }
    with patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=("critical", 85.0)):
        for temp in (15.0, 19.0, 21.0, 21.9):
            result = await mm.evaluate("bed", "Bed", temp, 78, 5, settings, can_dry=True)
            assert result.prevention_strategy is None and not result.prevention_active
        # A radiator-only room (no DRY) is never heated for the wall either.
        bath = await mm.evaluate("bagno", "Bagno", 19.0, 78, 5, settings)
        assert bath.prevention_strategy is None and not bath.prevention_active


@pytest.mark.asyncio
async def test_dry_cycle_maximum_runtime_and_retry_pause(mm):
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 0}
    with (
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=("warning", 75.0)),
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification"),
    ):
        clock.time.return_value = 1000
        assert (await mm.evaluate("bed", "Bed", 24, 67, 5, settings, can_dry=True)).prevention_active
        clock.time.return_value = 2800
        assert not (await mm.evaluate("bed", "Bed", 23, 67, 5, settings, can_dry=True)).prevention_active
        clock.time.return_value = 2801
        assert mm.dry_retry_blocked("bed")


@pytest.mark.asyncio
@pytest.mark.parametrize("end_rh,retry_minutes", [(66.5, 180), (64.0, 60)])
async def test_ineffective_dry_waits_longer(mm, end_rh, retry_minutes):
    """A 30-minute DRY that barely lowered the air RH is retried after 3 h, not 1 h."""
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 0}
    with (
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=("warning", 75.0)),
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification"),
    ):
        clock.time.return_value = 1000
        assert (await mm.evaluate("bed", "Bed", 24, 67, 5, settings, can_dry=True)).prevention_active
        clock.time.return_value = 1000 + 30 * 60
        assert not (await mm.evaluate("bed", "Bed", 23, end_rh, 5, settings, can_dry=True)).prevention_active
        clock.time.return_value = 1000 + 30 * 60 + retry_minutes * 60 - 1
        assert mm.dry_retry_blocked("bed")
        clock.time.return_value = 1000 + 30 * 60 + retry_minutes * 60
        assert not mm.dry_retry_blocked("bed")


@pytest.mark.asyncio
async def test_dedicated_dehumidifier_starts_from_65_percent_but_ac_dry_does_not(mm):
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 60}
    with (
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=("ok", 67.0)),
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
    ):
        for t in (1000, 1000 + 3599):
            clock.time.return_value = t
            assert not (await mm.evaluate("bed", "Bed", 18, 60, 10, settings, can_dehumidifier=True)).prevention_active
            assert not (await mm.evaluate("ac", "AC", 24, 60, 10, settings, can_dry=True)).prevention_active
        clock.time.return_value = 1000 + 3600
        dehum = await mm.evaluate("bed", "Bed", 18, 60, 10, settings, can_dehumidifier=True)
        assert dehum.prevention_strategy == "dehumidifier"
        assert not (await mm.evaluate("ac", "AC", 24, 60, 10, settings, can_dry=True)).prevention_active
        # Turning dehumidification off also disables the early start.
        off = {**settings, "mold_prevention_dehumidification_enabled": False}
        assert not (await mm.evaluate("bed", "Bed", 18, 60, 10, off, can_dehumidifier=True)).prevention_active


@pytest.mark.asyncio
async def test_dehumidify_target_is_what_the_wall_needs(mm):
    """Bedroom case: 21 °C, 10 °C outside, cold wall (f=0.6) → air must reach ~46 %, not 55 %."""
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 0}
    with patch("custom_components.roommind.managers.mold_manager.time") as clock:
        clock.time.return_value = 1000
        result = await mm.evaluate("bed", "Bed", 21.0, 60, 10.0, settings, f_rsi=0.6, can_dehumidifier=True)
        assert result.prevention_strategy == "dehumidifier"
        assert 45 <= result.dehumidify_target <= 48
        # A frozen wall never pushes the device below the 45 % floor.
        cold = await mm.evaluate("cold", "Cold", 21.0, 60, 10.0, settings, f_rsi=0.3, can_dehumidifier=True)
        assert cold.dehumidify_target == 45


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "temp,caps,expected",
    [
        (23.0, {"can_dry": True}, "Se il rischio continua il condizionatore"),
        (19.0, {"can_dry": True}, "Tieni chiusa la porta"),
        (19.0, {"can_dehumidifier": True}, "Se il rischio continua il deumidificatore"),
    ],
)
async def test_risk_advice_matches_what_will_really_happen(mm, temp, caps, expected):
    mm.hass.config.language = "it"
    settings = {**_settings_prevention_notify(), "mold_prevention_sustained_minutes": 60}
    send = AsyncMock()
    with (
        patch("custom_components.roommind.managers.mold_manager.async_send_mold_notification", send),
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=("warning", 75.0)),
    ):
        await mm.evaluate("bed", "Bed", temp, 72, 5.0, settings, **caps)
    risk = next(c.kwargs for c in send.call_args_list if c.kwargs["tag_suffix"] == "risk")
    assert expected in risk["message"]


@pytest.mark.asyncio
async def test_night_ac_dry_only_when_serious(mm):
    """At night the AC runs DRY only for a critical wall or a high weekly exposure."""
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 0}
    with patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=("warning", 75.0)):
        quiet = await mm.evaluate("a", "A", 23.0, 78, 5, settings, can_dry=True, night_phase="night")
        assert not quiet.prevention_active
        exposed = await mm.evaluate(
            "b", "B", 23.0, 78, 5, settings, can_dry=True, night_phase="night", exposure_hours=30.0
        )
        assert exposed.prevention_strategy == "dry"
        # A quiet dedicated dehumidifier may already dry a warning wall at night.
        dehum = await mm.evaluate("c", "C", 18.0, 78, 5, settings, can_dehumidifier=True, night_phase="night")
        assert dehum.prevention_strategy == "dehumidifier"
    with patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=("ok", 67.0)):
        # An early-risk wall (65-70 %) waits for the day; by day it is dried.
        early = await mm.evaluate("f", "F", 18.0, 67, 5, settings, can_dehumidifier=True, night_phase="night")
        assert not early.prevention_active
        # A high exposure does not bypass the dedicated unit's night start threshold.
        exposed = await mm.evaluate(
            "i", "I", 18.0, 67, 5, settings, can_dehumidifier=True, night_phase="night", exposure_hours=30.0
        )
        assert not exposed.prevention_active
        day = await mm.evaluate("g", "G", 18.0, 67, 5, settings, can_dehumidifier=True)
        assert day.prevention_strategy == "dehumidifier"
    with patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=("critical", 85.0)):
        critical = await mm.evaluate("d", "D", 23.0, 78, 5, settings, can_dry=True, night_phase="night")
        assert critical.prevention_strategy == "dry"
        dehum = await mm.evaluate("h", "H", 18.0, 78, 5, settings, can_dehumidifier=True, night_phase="night")
        assert dehum.prevention_strategy == "dehumidifier"
        # Even when critical, a room too cold for DRY is not heated at night.
        cold = await mm.evaluate("e", "E", 20.0, 78, 5, settings, can_dry=True, night_phase="night")
        assert not cold.prevention_active


@pytest.mark.asyncio
async def test_quick_outdoor_drop_does_not_trigger_prevention(mm):
    """Last night: 11.6 → 9.0 °C outside in 15 minutes must not wake the bedroom AC."""
    settings = {"mold_detection_enabled": True, "mold_notifications_enabled": False}
    with patch("custom_components.roommind.managers.mold_manager.time") as clock:
        clock.time.return_value = 0
        before = await mm.evaluate("bed", "Bed", 20.8, 57.5, 11.6, settings, f_rsi=0.6)
        clock.time.return_value = 15 * 60
        after = await mm.evaluate("bed", "Bed", 20.8, 57.5, 9.0, settings, f_rsi=0.6)
    # The raw value would have pushed the estimate up by ~5 points.
    assert abs(after.surface_rh - before.surface_rh) < 1.0
    assert after.risk_level == before.risk_level


_EARLY = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 60}


def _humid_rows(start: float, end: float, step: float = 180.0, **overrides):
    """History rows of a humid bedroom: 23.8 °C, 70 %, 20.5 °C outside (surface ≈ 73 %)."""
    row = {"room_temp": "23.8", "current_humidity": "70", "outdoor_temp": "20.5", **overrides}
    rows, ts = [], start
    while ts <= end:
        rows.append({"timestamp": str(ts), **row})
        ts += step
    return rows


@pytest.mark.asyncio
async def test_bootstrap_restores_warning_timer_after_restart(mm):
    now = 100_000.0
    mm.bootstrap("bed", _humid_rows(now - 150 * 60, now - 60), _EARLY, now=now)
    with patch("custom_components.roommind.managers.mold_manager.time") as clock:
        clock.time.return_value = now
        result = await mm.evaluate("bed", "Bed", 23.8, 70, 20.5, _EARLY, can_dry=True)
    assert result.prevention_active and result.prevention_strategy == "dry"


@pytest.mark.asyncio
async def test_bootstrap_ignores_interrupted_or_stale_history(mm):
    now = 100_000.0
    humid_then_dry = (
        _humid_rows(now - 150 * 60, now - 61 * 60)
        + _humid_rows(now - 60 * 60, now - 60 * 60, current_humidity="50")
        + _humid_rows(now - 57 * 60, now - 60)
    )
    mm.bootstrap("dry_spell", humid_then_dry, _EARLY, now=now)
    # A 20-minute hole (e.g. HA was down) means the condition was not observed.
    holed = _humid_rows(now - 150 * 60, now - 71 * 60) + _humid_rows(now - 50 * 60, now - 60)
    mm.bootstrap("hole", holed, _EARLY, now=now)
    # History that stops 20 minutes before startup is not trusted at all.
    mm.bootstrap("stale", _humid_rows(now - 150 * 60, now - 20 * 60), _EARLY, now=now)
    with patch("custom_components.roommind.managers.mold_manager.time") as clock:
        clock.time.return_value = now
        for area in ("dry_spell", "hole", "stale"):
            result = await mm.evaluate(area, area, 23.8, 70, 20.5, _EARLY, can_dry=True)
            assert not result.prevention_active, area


@pytest.mark.asyncio
async def test_open_window_pauses_without_burning_runtime_or_retry_pause(mm):
    now = 100_000.0
    mm.bootstrap("bed", _humid_rows(now - 150 * 60, now - 60), _EARLY, now=now)
    with (
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification"),
    ):
        clock.time.return_value = now
        assert (await mm.evaluate("bed", "Bed", 23.8, 70, 20.5, _EARLY, can_dry=True)).prevention_active
        clock.time.return_value = now + 25 * 60
        paused = await mm.evaluate("bed", "Bed", 23.8, 70, 20.5, _EARLY, can_dry=True, window_open=True)
        assert not paused.prevention_active
        assert not mm.dry_retry_blocked("bed")
        # Closed again 20 min later: a fresh session starts immediately and
        # is not cut by the 30-minute cap of the interrupted one.
        clock.time.return_value = now + 45 * 60
        assert (await mm.evaluate("bed", "Bed", 23.8, 70, 20.5, _EARLY, can_dry=True)).prevention_active
        clock.time.return_value = now + 70 * 60
        assert (await mm.evaluate("bed", "Bed", 23.8, 70, 20.5, _EARLY, can_dry=True)).prevention_active


@pytest.mark.asyncio
async def test_restarted_sessions_and_restart_do_not_repeat_notifications(mm):
    now = 100_000.0
    settings = {**_settings_prevention_notify(), "mold_prevention_sustained_minutes": 60}
    mm.bootstrap("bed", _humid_rows(now - 150 * 60, now - 60, current_humidity="72"), settings, now=now)
    send = AsyncMock()
    with (
        patch("custom_components.roommind.managers.mold_manager.async_send_mold_notification", send),
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification"),
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
    ):
        kwargs = {"can_dry": True, "celsius_delta_to_ha_fn": lambda d: d, "ha_temp_unit_str_fn": lambda: "°C"}
        clock.time.return_value = now
        await mm.evaluate("bed", "Bed", 23.8, 72, 20.5, settings, **kwargs)
        titles = [c.kwargs["title"] for c in send.call_args_list]
        # Risk warning was already sent before the restart; prevention announces once.
        assert titles == ["RoomMind: Mold Prevention"]
        clock.time.return_value = now + 60
        await mm.evaluate("bed", "Bed", 23.8, 72, 20.5, settings, window_open=True, **kwargs)
        clock.time.return_value = now + 120
        await mm.evaluate("bed", "Bed", 23.8, 72, 20.5, settings, **kwargs)
        assert len(send.call_args_list) == 1


@pytest.mark.asyncio
async def test_room_wall_factor_reaches_the_risk_level(mm):
    settings = {"mold_detection_enabled": True, "mold_notifications_enabled": False}
    plain = await mm.evaluate("a", "A", 23.8, 64.5, 10.0, settings)
    corner = await mm.evaluate("b", "B", 23.8, 64.5, 10.0, settings, f_rsi=0.70)
    assert plain.risk_level == "warning" and corner.risk_level == "critical"


@pytest.mark.asyncio
async def test_italian_notifications_tell_what_to_do(mm):
    mm.hass.config.language = "it"
    settings = {**_settings_prevention_notify(), "mold_notification_targets": ["notify.mobile"]}
    send = AsyncMock()
    with (
        patch("custom_components.roommind.managers.mold_manager.async_send_mold_notification", send),
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=("warning", 82.0)),
    ):
        await mm.evaluate(
            "studio",
            "Studio",
            23.0,
            72,
            5.0,
            settings,
            can_dry=True,
            outdoor_humidity=80.0,
            exposure_hours=30.0,
            celsius_delta_to_ha_fn=lambda d: d,
            ha_temp_unit_str_fn=lambda: "°C",
        )
    risk = next(c.kwargs for c in send.call_args_list if c.kwargs["tag_suffix"] == "risk")
    assert risk["title"] == "RoomMind: rischio muffa – Studio"
    assert "82%" in risk["message"] and "Apri le finestre" in risk["message"] and "30 h" in risk["message"]
    prevention = next(c.kwargs for c in send.call_args_list if c.kwargs["tag_suffix"] == "prevention")
    assert prevention["message"].startswith("Avviato il DRY")


# --- Without an outdoor temperature prevention acts on the measured air, not the guess (P4 M1) ---

_PREVENT = {
    "mold_prevention_enabled": True,
    "mold_prevention_sustained_minutes": 0,
    "mold_notifications_enabled": False,
}


@pytest.mark.asyncio
async def test_without_outdoor_the_guessed_wall_does_not_start_dry(mm):
    result = await mm.evaluate("bed", "Bed", 24.0, 65, None, _PREVENT, can_dry=True)
    assert result.risk_level == "warning"  # Shown as before: air 65 % + 10
    assert not result.prevention_active
    assert (result.estimate_reliable, result.prevention_reason) == (False, "estimate_unreliable")


@pytest.mark.asyncio
async def test_without_outdoor_a_humid_air_still_starts_dry(mm):
    result = await mm.evaluate("bed", "Bed", 24.0, 72, None, _PREVENT, can_dry=True)
    assert result.prevention_active and result.prevention_strategy == "dry"
    assert result.prevention_reason is None


@pytest.mark.asyncio
async def test_without_outdoor_a_guessed_critical_wall_does_not_wake_the_night(mm):
    result = await mm.evaluate("bed", "Bed", 24.0, 72, None, _PREVENT, can_dry=True, night_phase="night")
    assert result.risk_level == "critical"  # Guessed 82 %
    assert not result.prevention_active


@pytest.mark.asyncio
async def test_the_reason_needs_prevention_on(mm):
    settings = {**_PREVENT, "mold_prevention_enabled": False, "mold_detection_enabled": True}
    result = await mm.evaluate("bed", "Bed", 24.0, 65, None, settings, can_dry=True)
    assert result.prevention_reason is None
    off = await mm.evaluate("liv", "Liv", 24.0, 65, None, _PREVENT, can_dry=True, automation_enabled=False)
    assert off.prevention_reason is None


@pytest.mark.asyncio
async def test_without_outdoor_a_session_keeps_its_hysteresis_and_minimum_run(mm):
    with (
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification"),
    ):
        clock.time.return_value = 1000
        assert (await mm.evaluate("bed", "Bed", 24.0, 72, None, _PREVENT, can_dry=True)).prevention_active
        clock.time.return_value = 1300
        assert (await mm.evaluate("bed", "Bed", 24.0, 67, None, _PREVENT, can_dry=True)).prevention_active
        assert (await mm.evaluate("bed", "Bed", 24.0, 60, None, _PREVENT, can_dry=True)).prevention_active
        clock.time.return_value = 1601
        assert not (await mm.evaluate("bed", "Bed", 24.0, 64, None, _PREVENT, can_dry=True)).prevention_active


@pytest.mark.asyncio
async def test_bootstrap_without_outdoor_does_not_seed_prevention_from_the_guess(mm):
    now = 100_000.0
    rows = _humid_rows(now - 150 * 60, now - 60, current_humidity="66", outdoor_temp="")
    mm.bootstrap("bed", rows, _EARLY, now=now)
    assert "bed" not in mm._surface_risk_since
    assert "bed" in mm._early_risk_since  # Air 66 % is past the early zone on its own


def _released_mold_manager():
    import importlib.util
    import sys
    from pathlib import Path

    name = "custom_components.roommind.managers._mold_released"
    spec = importlib.util.spec_from_loader(name, loader=None)
    released = importlib.util.module_from_spec(spec)
    released.__package__ = "custom_components.roommind.managers"
    sys.modules[name] = released
    source = (Path(__file__).parent / "released_mold_manager_v1_31_0.py.txt").read_text(encoding="utf-8")
    exec(compile(source, "mold_released.py", "exec"), released.__dict__)
    return released


@pytest.mark.asyncio
@pytest.mark.parametrize("temp", [16.0, 21.0, 24.0])
@pytest.mark.parametrize("rh", [55, 64, 68, 72, 78, 85])
@pytest.mark.parametrize("night", [None, "night"])
async def test_with_an_outdoor_temperature_decisions_are_unchanged(hass, temp, rh, night):
    released = _released_mold_manager()
    results = []
    for module in (released, __import__("custom_components.roommind.managers.mold_manager", fromlist=["x"])):
        manager = module.MoldManager(hass)
        with (
            patch.object(module, "time") as clock,
            patch.object(module, "dismiss_mold_notification"),
            patch.object(module, "async_send_mold_notification", AsyncMock()),
        ):
            out = []
            for t, step_rh in ((0, rh), (1800, rh), (3600, rh - 8)):
                clock.time.return_value = 1000 + t
                r = await manager.evaluate("bed", "Bed", temp, step_rh, 4.0, _PREVENT, can_dry=True, night_phase=night)
                out.append((r.risk_level, r.surface_rh, r.prevention_active, r.prevention_strategy))
            results.append(out)
    assert results[0] == results[1]


async def _night_run(mm, clock, risk, steps, phases=None, exposure=None, extra=None):
    """Feed (seconds, risk_level, surface_rh) steps at night with a dedicated dehumidifier."""
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 0, **(extra or {})}
    out = []
    for t, level, srh in steps:
        clock.time.return_value = 1000 + t
        risk.return_value = (level, srh)
        night = (phases or {}).get(t, "night")
        r = await mm.evaluate(
            "bed", "Bed", 19.0, 60.8, 5, settings, can_dehumidifier=True, night_phase=night, exposure_hours=exposure
        )
        out.append(r.prevention_active)
    return out


@pytest.mark.asyncio
async def test_night_mold_run_of_0052_is_not_cut_after_three_minutes(mm):
    """Real case: wall 70 % at 00:52 started a night run, 69.x % at 00:55 must not stop it."""
    with (
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk") as risk,
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification"),
    ):
        steps = [(0, "warning", 70.0), (180, "ok", 69.4), (1500, "ok", 66.0), (2400, "ok", 65.1), (2580, "ok", 65.0)]
        assert await _night_run(mm, clock, risk, steps) == [True, True, True, True, False]


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", [None, 30.0])
async def test_night_mold_request_ends_at_65_also_with_a_high_exposure(mm, exposure):
    """The minimum run is the dehumidifier manager's (from the unit's ON): the request itself ends at <= 65 %."""
    with (
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk") as risk,
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification"),
    ):
        steps = [(0, "warning", 70.0), (120, "ok", 63.0), (240, "ok", 67.0)]
        assert await _night_run(mm, clock, risk, steps, exposure=exposure) == [True, False, False]


@pytest.mark.asyncio
async def test_night_thresholds_are_settings(mm):
    with (
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk") as risk,
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification"),
    ):
        band = {"mold_night_start_rh": 72.0, "mold_night_hysteresis": 3.0}
        steps = [(0, "warning", 71.0), (60, "warning", 72.0), (120, "ok", 69.1), (180, "ok", 69.0)]
        assert await _night_run(mm, clock, risk, steps, extra=band) == [False, True, True, False]


@pytest.mark.asyncio
async def test_night_mold_oscillating_around_70_does_not_restart_below_it(mm):
    with (
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk") as risk,
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification"),
    ):
        steps = [
            (0, "warning", 70.0),
            (700, "ok", 64.0),  # stopped at the lower threshold
            (900, "ok", 69.9),  # back near 70: no new run
            (1100, "ok", 67.0),
            (1300, "warning", 70.0),  # a new run only at 70
        ]
        assert await _night_run(mm, clock, risk, steps) == [True, False, False, False, True]


@pytest.mark.asyncio
async def test_day_mold_run_continues_into_the_night_until_65(mm):
    with (
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk") as risk,
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification"),
    ):
        phases = {0: None, 900: "night", 1200: "night"}
        steps = [(0, "ok", 67.0), (900, "ok", 66.0), (1200, "ok", 64.0)]
        assert await _night_run(mm, clock, risk, steps, phases=phases) == [True, True, False]


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["window_open", "automation_off", "no_reading"])
async def test_night_mold_run_safety_stops_before_minimum_run(mm, stop):
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 0}
    with (
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=("warning", 72.0)),
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification"),
    ):
        clock.time.return_value = 1000
        r = await mm.evaluate("bed", "Bed", 19.0, 62, 5, settings, can_dehumidifier=True, night_phase="night")
        assert r.prevention_active
        clock.time.return_value = 1060
        kwargs = {"window_open": stop == "window_open", "automation_enabled": stop != "automation_off"}
        humidity = None if stop == "no_reading" else 62
        r = await mm.evaluate(
            "bed", "Bed", 19.0, humidity, 5, settings, can_dehumidifier=True, night_phase="night", **kwargs
        )
        assert not r.prevention_active


@pytest.mark.asyncio
async def test_after_restart_a_night_run_resumes_only_at_70(hass):
    """Prevention state is not persisted: a fresh manager at night waits for the start threshold."""
    with (
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk") as risk,
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
    ):
        fresh = MoldManager(hass)
        assert await _night_run(fresh, clock, risk, [(0, "ok", 68.0), (60, "warning", 70.5)]) == [False, True]


@pytest.mark.asyncio
async def test_night_request_matures_at_a_configured_start_below_65(mm):
    with (
        patch("custom_components.roommind.managers.mold_manager.calculate_mold_risk") as risk,
        patch("custom_components.roommind.managers.mold_manager.time") as clock,
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification"),
    ):
        band = {"mold_night_start_rh": 62.0}
        steps = [(0, "ok", 62.0), (60, "ok", 60.0), (120, "ok", 57.1), (180, "ok", 57.0)]
        assert await _night_run(mm, clock, risk, steps, extra=band) == [True, True, True, False]
        # By day the dedicated unit still starts at 65 %.
        day = MoldManager(mm.hass)
        assert await _night_run(day, clock, risk, [(0, "ok", 62.0)], phases={0: None}, extra=band) == [False]
