import time
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from custom_components.roommind.const import MOLD_RISK_WARNING
from custom_components.roommind.managers.energy_manager import EnergyManager, _RateStats
from custom_components.roommind.managers.mold_manager import MoldManager


class _State:
    def __init__(self, state, attrs=None):
        self.state = state
        self.attributes = attrs or {}


def _hass(states):
    hass = MagicMock()
    hass.states.get.side_effect = states.get
    return hass


def test_energy_manager_integrates_and_learns_power():
    states = {
        "sensor.ac_power": _State("500", {"unit_of_measurement": "W"}),
        "climate.ac": _State("cool", {"hvac_modes": ["off", "cool", "dry"]}),
    }
    manager = EnergyManager(_hass(states))
    room = {"devices": [{"entity_id": "climate.ac", "type": "ac", "power_sensor_entity_id": "sensor.ac_power"}]}
    rs = {"current_temp": 28.0, "current_humidity": 60.0, "target_temp": 26.0, "mode": "cooling"}
    base = 1_700_000_000.0
    result = None
    for i in range(8):
        result = manager.update_room("studio", room, rs, 32.0, now=base + i * 60)
    assert result is not None
    assert result["ac_power_w"] == 500.0
    assert result["ac_energy_today_kwh"] > 0
    assert result["energy_mode"] == "cooling"
    assert result["energy_learning_samples"] >= 6
    assert result["predicted_power_w"] is not None
    assert result["energy_prediction_confidence"] == "medium"
    assert 500 < manager.budget_power_w("studio", "cooling", 1000) < 1000


def test_budget_automatically_uses_learned_peak_over_manual_fallback():
    """The saved nominal is a fallback, not a floor or required input."""
    manager = EnergyManager(MagicMock())
    rows = [
        {"timestamp": 1_700_000_000 + n * 60, "energy_mode": "cooling", "ac_power_w": watts}
        for n, watts in enumerate((350, 420, 500, 430, 380, 450, 470, 490))
    ]
    manager.bootstrap("sala", rows)
    assert manager.budget_power_estimate("sala", "cooling", 1000) == (650.0, "learned", 8)
    assert manager.budget_power_estimate("sala", "cooling", 0) == (650.0, "learned", 8)


def test_budget_learns_separately_per_mode_and_falls_back_safely():
    manager = EnergyManager(MagicMock())
    manager.bootstrap(
        "studio",
        [{"timestamp": 1_700_000_000 + n * 60, "energy_mode": "cooling", "ac_power_w": 400} for n in range(6)]
        + [{"timestamp": 1_700_010_000 + n * 60, "energy_mode": "heating", "ac_power_w": 1000} for n in range(6)]
        + [{"timestamp": 1_700_020_000, "energy_mode": "dry", "ac_power_w": 200}],
    )
    assert manager.budget_power_estimate("studio", "cooling", 700) == (520.0, "learned", 6)
    assert manager.budget_power_estimate("studio", "heating", 700) == (1300.0, "learned", 6)
    assert manager.budget_power_estimate("studio", "dry", 700) == (700.0, "fallback", 1)
    assert manager.budget_power_estimate("studio", "dry", 0) == (0.0, "unknown", 1)
    assert manager.budget_power_estimate("studio", "fan_only", 0) == (0.0, "unknown", 0)


def test_budget_history_bootstrap_deduplicates_overlapping_recordings():
    """Daily and detailed RoomMind history can contain the same timestamp."""
    manager = EnergyManager(MagicMock())
    rows = [{"timestamp": 1_700_000_000 + n * 60, "energy_mode": "cooling", "ac_power_w": 300} for n in range(3)]
    manager.bootstrap("camera", rows + rows)
    assert manager.budget_power_estimate("camera", "cooling", 700) == (700.0, "fallback", 3)


def test_budget_requires_observation_spanning_five_minutes():
    """Six 30-second cycles are not sufficient to establish a safe peak."""
    manager = EnergyManager(MagicMock())
    rows = [{"timestamp": 1_700_000_000 + n * 30, "energy_mode": "cooling", "ac_power_w": 400} for n in range(6)]
    manager.bootstrap("sala", rows)
    assert manager.budget_power_estimate("sala", "cooling", 1000) == (1000.0, "fallback", 6)


def test_budget_never_learns_standby_or_missing_sensor_samples():
    manager = EnergyManager(MagicMock())
    manager.bootstrap(
        "camera",
        [
            {"timestamp": 1_700_000_000 + n * 60, "energy_mode": "cooling", "ac_power_w": power}
            for n, power in enumerate((0, 0, 5, 0, 5, 0, 0, 0))
        ],
    )
    assert manager.budget_power_estimate("camera", "cooling", 800) == (800.0, "fallback", 0)
    assert manager.budget_power_estimate("camera", "cooling", 0) == (0.0, "unknown", 0)


def test_budget_does_not_learn_from_stale_power_while_ac_is_off():
    states = {
        "sensor.ac_power": _State("600", {"unit_of_measurement": "W"}),
        "climate.ac": _State("off"),
    }
    manager = EnergyManager(_hass(states))
    room = {"devices": [{"entity_id": "climate.ac", "type": "ac", "power_sensor_entity_id": "sensor.ac_power"}]}
    for n in range(8):
        manager.update_room(
            "studio", room, {"mode": "cooling", "target_temp": 23, "current_temp": 28}, 32, now=1700000000 + n * 60
        )
    assert manager.budget_power_estimate("studio", "cooling", 700) == (700.0, "fallback", 0)


def test_budget_does_not_learn_partial_multi_ac_room_power():
    states = {
        "sensor.ac1_power": _State("400", {"unit_of_measurement": "W"}),
        "climate.ac1": _State("cool"),
        "climate.ac2": _State("cool"),
    }
    manager = EnergyManager(_hass(states))
    room = {
        "devices": [
            {"entity_id": "climate.ac1", "type": "ac", "power_sensor_entity_id": "sensor.ac1_power"},
            {"entity_id": "climate.ac2", "type": "ac", "power_sensor_entity_id": "sensor.ac2_power"},
        ]
    }
    for n in range(8):
        manager.update_room(
            "sala", room, {"mode": "cooling", "target_temp": 23, "current_temp": 28}, 32, now=1700000000 + n * 60
        )
    assert manager.budget_power_estimate("sala", "cooling", 1000) == (1000.0, "fallback", 0)


def test_energy_manager_converts_kw_sensor():
    states = {
        "sensor.ac_power": _State("0.72", {"unit_of_measurement": "kW"}),
        "climate.ac": _State("cool", {"hvac_modes": ["cool"]}),
    }
    manager = EnergyManager(_hass(states))
    power, configured, _ = manager.read_power_breakdown(
        {"devices": [{"entity_id": "climate.ac", "type": "ac", "power_sensor_entity_id": "sensor.ac_power"}]}
    )
    assert configured == 1
    assert power == pytest.approx(720.0)


def test_energy_manager_treats_fan_only_as_idle_without_learning_or_prediction():
    states = {
        "sensor.ac_power": _State("75", {"unit_of_measurement": "W"}),
        "climate.ac": _State("fan_only", {"hvac_modes": ["off", "fan_only"]}),
    }
    manager = EnergyManager(_hass(states))
    room = {
        "heat_pump_power_watts": 900,
        "devices": [{"entity_id": "climate.ac", "type": "ac", "power_sensor_entity_id": "sensor.ac_power"}],
    }
    room_state = {"current_temp": 25.0, "current_humidity": 55.0, "target_temp": 23.0, "mode": "idle"}

    result = None
    for index in range(8):
        result = manager.update_room("studio", room, room_state, 30.0, now=1_700_000_000.0 + index * 60)

    assert result is not None
    assert result["energy_mode"] == "idle"
    assert result["energy_learning_samples"] == 0
    assert result["predicted_power_w"] is None
    assert result["predicted_energy_1h_kwh"] is None
    assert result["energy_prediction_confidence"] is None
    assert manager._rooms["studio"].models == {}
    assert manager.predict_power("studio", "fan_only", 25.0, 23.0, 30.0, 55.0, 900)[0] is None


@pytest.mark.parametrize(
    ("samples", "expected"),
    [(0, "low"), (5, "low"), (6, "medium"), (23, "medium"), (24, "high")],
)
def test_energy_prediction_confidence_tracks_learned_sample_count(samples, expected):
    assert EnergyManager.prediction_confidence(500.0, samples) == expected


def test_energy_prediction_confidence_is_unavailable_without_a_prediction():
    assert EnergyManager.prediction_confidence(None, 42) is None


_T0 = 1_700_000_000.0


class _ThermalRig:
    """Drive EnergyManager with 30 s cycles and independent room-sensor reports."""

    def __init__(self, mode="heating", power="500"):
        self.mode = mode
        self.ac = _State({"heating": "heat", "cooling": "cool"}[mode])
        self.power = _State(power, {"unit_of_measurement": "W"})
        self.sensor = _State("unknown", {"unit_of_measurement": "°C"})
        self.states = {"climate.ac": self.ac, "sensor.ac_power": self.power, "sensor.room": self.sensor}
        self.manager = EnergyManager(_hass(self.states))
        self.room = {
            "temperature_sensor": "sensor.room",
            "heat_pump_power_watts": 500,
            "devices": [{"entity_id": "climate.ac", "type": "ac", "power_sensor_entity_id": "sensor.ac_power"}],
        }
        self.room_state = {"current_temp": 20.0, "target_temp": 21.0, "mode": mode}
        self.outdoor = 10.0
        self.now = _T0
        self.report(20.0)
        self.result = self.cycle(0)

    def report(self, temp, ts=None):
        self.sensor.state = str(temp)
        self.sensor.last_reported = datetime.fromtimestamp(self.now if ts is None else ts, UTC)

    def cycle(self, seconds=30):
        self.now += seconds
        self.result = self.manager.update_room("studio", self.room, self.room_state, self.outdoor, now=self.now)
        return self.result

    def report_after(self, seconds, temp):
        """Cycle every 30 s up to a new sensor report, then process that report."""
        end = self.now + seconds
        while self.now + 30 < end:
            self.cycle()
        self.now = end
        self.report(temp)
        return self.cycle(0)

    def anchor(self, temp=20.0):
        return self.report_after(30, temp)

    def window(self, delta, *, step=300):
        """One closed window with three more reports that rises or falls by *delta*."""
        start = float(self.sensor.state)
        for index in range(1, 4):
            self.report_after(step, round(start + delta * index / 3, 4))
        return self.result

    def seed(self, *, n=12, mean=2.0, outdoor_delta=10.0):
        self.manager._rooms["studio"].rate_models[self.mode] = _RateStats(n, mean, outdoor_delta)

    @property
    def samples(self):
        model = self.manager._rooms["studio"].rate_models.get(self.mode)
        return model.n if model else 0


def test_thermal_rate_uses_sensor_reports_not_coordinator_cycles():
    rig = _ThermalRig()
    rig.anchor(19.7)
    start = rig.now
    for seconds, temp in ((300, 19.8), (300, 20.0), (280, 20.1), (444, 20.4)):
        assert rig.result["ac_thermal_rate_c_per_h"] is None
        rig.report_after(seconds, temp)
    assert rig.now - start == 1324
    assert rig.result["ac_thermal_rate_c_per_h"] == pytest.approx(1.90, abs=0.01)
    assert rig.samples == 1
    for _ in range(10):
        rig.cycle()
    assert rig.samples == 1
    assert rig.result["ac_thermal_rate_c_per_h"] == pytest.approx(1.90, abs=0.01)


@pytest.mark.parametrize(
    ("mode", "delta", "expected"),
    [
        ("heating", 0.0, 0.0),
        ("heating", -0.3, -1.2),
        ("heating", 0.3, 1.2),
        ("cooling", -0.3, 1.2),
        ("cooling", 0.3, -1.2),
    ],
)
def test_thermal_window_learns_flat_negative_and_mode_signed_rates(mode, delta, expected):
    rig = _ThermalRig(mode)
    rig.anchor()
    assert rig.window(delta)["ac_thermal_rate_c_per_h"] == pytest.approx(expected)
    assert rig.samples == 1
    assert rig.manager._rooms["studio"].rate_models[mode].mean == pytest.approx(expected)


def test_thermal_windows_do_not_overlap():
    rig = _ThermalRig()
    rig.anchor()
    rig.window(0.3)
    assert rig.samples == 1
    rig.report_after(300, 20.4)
    assert rig.samples == 1
    rig.report_after(300, 20.5)
    rig.report_after(300, 20.6)
    assert rig.samples == 2


def test_slow_reports_close_within_26_minutes():
    rig = _ThermalRig()
    rig.anchor()
    start = rig.now
    rig.report_after(660, 20.1)
    assert rig.result["ac_thermal_rate_c_per_h"] is None
    rig.report_after(660, 20.2)
    assert rig.result["ac_thermal_rate_c_per_h"] is not None
    assert rig.now - start <= 26 * 60


def test_two_reports_are_not_enough_evidence():
    rig = _ThermalRig()
    rig.seed()
    rig.anchor()
    result = rig.report_after(900, 20.0)
    assert result["ac_thermal_rate_c_per_h"] is None
    assert result["ac_efficiency_evidence"] == "insufficient"
    assert result["ac_efficiency_status"] == "normal"


def test_silence_over_15_minutes_is_missing_evidence_not_a_flat_room():
    rig = _ThermalRig()
    rig.seed()
    rig.anchor()
    rig.window(0.5)
    assert rig.result["ac_efficiency_evidence"] == "sufficient"
    for _ in range(31):
        rig.cycle()
    assert rig.result["ac_thermal_rate_c_per_h"] is None
    assert rig.result["ac_efficiency_evidence"] == "insufficient"
    assert rig.result["ac_efficiency_status"] == "normal"
    assert rig.samples == 13


def test_report_gap_between_cycles_restarts_the_window():
    rig = _ThermalRig()
    rig.anchor()
    rig.report_after(300, 20.1)
    while rig.now < rig.sensor.last_reported.timestamp() + 900:
        rig.cycle()
    rig.now += 10
    rig.report(20.2)
    rig.cycle(0)
    assert rig.result["ac_thermal_rate_c_per_h"] is None
    assert rig.manager._rooms["studio"].thermal.anchor_ts is None


def _change_mode(rig):
    rig.ac.state = "cool"


def _change_target(rig):
    rig.room_state["target_temp"] = 22.0


def _physical_mismatch(rig):
    rig.ac.state = "off"


def _defrost(rig):
    rig.ac.attributes["hvac_action"] = "defrosting"


def _open_window(rig):
    rig.room_state["window_open"] = True


def _window_recovery(rig):
    rig.room_state["window_recovery_progress"] = 0.5


def _unavailable(rig):
    rig.sensor.state = "unavailable"


def _non_finite(rig):
    rig.sensor.state = "nan"


def _backwards(rig):
    rig.report(20.5, rig.now - 120)


def _future(rig):
    rig.report(20.5, rig.now + 120)


def _no_timestamp(rig):
    rig.sensor.last_reported = None


def _cycle_gap(rig):
    rig.now += 301
    rig.report(20.5)


@pytest.mark.parametrize(
    "disturb",
    [
        _change_mode,
        _change_target,
        _physical_mismatch,
        _defrost,
        _open_window,
        _window_recovery,
        _unavailable,
        _non_finite,
        _backwards,
        _future,
        _no_timestamp,
        _cycle_gap,
    ],
)
def test_contaminated_windows_reset_the_verdict_but_keep_the_baseline(disturb):
    rig = _ThermalRig()
    rig.seed()
    rig.anchor()
    rig.window(0.0)
    rig.window(0.0)
    assert rig.result["ac_efficiency_status"] == "possible_issue"
    samples = rig.samples
    disturb(rig)
    result = rig.cycle()
    assert result["ac_thermal_rate_c_per_h"] is None
    assert result["ac_efficiency_status"] == "normal"
    assert result["ac_efficiency_reason"] is None
    assert result["ac_efficiency_evidence"] == "insufficient"
    assert rig.samples == samples


def test_report_from_before_a_reset_never_anchors_a_window():
    rig = _ThermalRig()
    rig.anchor()
    rig.room_state["target_temp"] = 22.0
    rig.cycle()
    for _ in range(3):
        rig.cycle()
    assert rig.manager._rooms["studio"].thermal.anchor_ts is None
    rig.report_after(60, 20.2)
    assert rig.manager._rooms["studio"].thermal.anchor_ts == rig.now


@pytest.mark.parametrize("sensor", ["", "climate.ac", "sensor.missing"])
def test_thermal_rate_needs_an_external_room_sensor(sensor):
    rig = _ThermalRig()
    rig.room["temperature_sensor"] = sensor
    rig.ac.last_reported = datetime.fromtimestamp(rig.now, UTC)
    rig.anchor()
    assert rig.window(0.3)["ac_thermal_rate_c_per_h"] is None
    assert rig.samples == 0


def test_thermal_rate_falls_back_to_last_updated_and_converts_fahrenheit():
    rig = _ThermalRig()
    rig.sensor.attributes["unit_of_measurement"] = "°F"
    rig.anchor(68.0)
    for _ in range(3):
        rig.report_after(300, float(rig.sensor.state) + 0.18)
    assert rig.result["ac_thermal_rate_c_per_h"] == pytest.approx(1.2)

    rig = _ThermalRig()
    del rig.sensor.last_reported
    rig.sensor.last_updated = datetime.fromtimestamp(rig.now, UTC)
    rig.cycle()
    for index in range(4):
        rig.cycle(300)
        rig.sensor.state = str(20.0 + index / 10)
        rig.sensor.last_updated = datetime.fromtimestamp(rig.now, UTC)
        rig.cycle(0)
    assert rig.result["ac_thermal_rate_c_per_h"] == pytest.approx(1.2)


def test_efficiency_needs_two_low_windows_and_a_normal_one_clears_it():
    rig = _ThermalRig()
    rig.seed()
    rig.anchor()
    result = rig.window(0.0)
    assert result["ac_efficiency_status"] == "normal"
    assert result["ac_efficiency_evidence"] == "sufficient"
    result = rig.window(0.0)
    assert result["ac_efficiency_status"] == "possible_issue"
    assert result["ac_efficiency_reason"] == "same_power_low_response"
    result = rig.window(0.5)
    assert result["ac_efficiency_status"] == "normal"
    assert result["ac_efficiency_reason"] is None


def test_quantization_margin_protects_a_borderline_window():
    rig = _ThermalRig()
    rig.seed(mean=2.0)
    rig.anchor()
    # 0.2 C in 15 min is 0.8 C/h: below half the mean, but within sensor resolution of it.
    for _ in range(2):
        assert rig.window(0.2)["ac_efficiency_status"] == "normal"


def test_quantization_margin_covers_sensors_that_report_in_0_2_steps():
    rig = _ThermalRig()
    rig.seed(mean=3.9)
    rig.anchor()
    # 0.3 C in 15 min is 1.2 C/h. One hidden 0.2 C step would lift it above half the mean (1.95).
    for _ in range(2):
        assert rig.window(0.3)["ac_efficiency_status"] == "normal"


@pytest.mark.parametrize("case", ["low_power", "partial", "unmetered_ac", "outdoor", "baseline_mean", "baseline_n"])
def test_non_comparable_windows_never_raise_an_issue(case):
    rig = _ThermalRig()
    rig.seed()
    if case == "low_power":
        rig.manager.predict_power = MagicMock(return_value=(500.0, 10))
        rig.power.state = "200"
    elif case == "partial":
        rig.room["devices"].append(
            {"entity_id": "climate.ac2", "type": "ac", "power_sensor_entity_id": "sensor.unavailable"}
        )
    elif case == "unmetered_ac":
        rig.room["devices"].append({"entity_id": "climate.ac2", "type": "ac"})
    elif case == "outdoor":
        rig.outdoor = 0.0
    elif case == "baseline_mean":
        rig.seed(mean=-1.0)
    else:
        rig.seed(n=11)
        rig.manager._rooms["studio"].rate_models["heating"].add = MagicMock()
    rig.anchor()
    for _ in range(3):
        result = rig.window(0.0)
        assert result["ac_efficiency_status"] == "normal"
        assert result["ac_efficiency_evidence"] == "insufficient"


def test_one_unmeasured_cycle_makes_the_whole_window_non_comparable():
    rig = _ThermalRig()
    rig.seed()
    rig.anchor()
    rig.power.state = "unavailable"
    rig.cycle()
    rig.power.state = "500"
    assert rig.window(0.0)["ac_efficiency_evidence"] == "insufficient"
    assert rig.samples == 12
    assert rig.window(0.0)["ac_efficiency_status"] == "normal"


def test_outdoor_mismatch_still_updates_the_baseline():
    rig = _ThermalRig()
    rig.seed()
    rig.outdoor = 0.0
    rig.anchor()
    rig.window(0.5)
    assert rig.samples == 13


def test_low_power_windows_do_not_train_the_baseline():
    rig = _ThermalRig()
    rig.manager.predict_power = MagicMock(return_value=(500.0, 10))
    rig.power.state = "200"
    rig.anchor()
    assert rig.window(0.5)["ac_thermal_rate_c_per_h"] == pytest.approx(2.0)
    assert rig.samples == 0


def test_republished_stale_value_cannot_be_told_from_a_flat_room():
    """Known limit: a cloud poll that rewrites an old value looks like a fresh report."""
    rig = _ThermalRig()
    rig.anchor(20.0)
    for _ in range(3):
        rig.report_after(300, 20.0)
    assert rig.result["ac_thermal_rate_c_per_h"] == 0.0


def test_restart_forgets_the_efficiency_baseline():
    rig = _ThermalRig()
    rig.seed()
    rig.anchor()
    rig.window(0.5)
    rig.manager = EnergyManager(rig.manager.hass)
    result = rig.cycle()
    assert result["ac_efficiency_samples"] == 0
    assert result["ac_thermal_rate_c_per_h"] is None
    assert result["ac_efficiency_evidence"] == "insufficient"


@pytest.mark.asyncio
async def test_mold_prevention_prefers_dry_in_warm_weather(monkeypatch):
    manager = MoldManager(MagicMock())
    monkeypatch.setattr(
        "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
        lambda *_: (MOLD_RISK_WARNING, 82.0),
    )
    result = await manager.evaluate(
        "studio",
        "Studio",
        27.0,
        72.0,
        29.0,
        {"mold_prevention_enabled": True, "mold_humidity_threshold": 65, "mold_prevention_sustained_minutes": 0},
        can_dry=True,
        automation_enabled=True,
    )
    assert result.prevention_active is True
    assert result.prevention_strategy == "dry"


@pytest.mark.asyncio
async def test_mold_prevention_never_heats_in_cold_weather(monkeypatch):
    manager = MoldManager(MagicMock())
    monkeypatch.setattr(
        "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
        lambda *_: (MOLD_RISK_WARNING, 82.0),
    )
    result = await manager.evaluate(
        "bedroom",
        "Bedroom",
        19.0,
        72.0,
        5.0,
        {"mold_prevention_enabled": True, "mold_humidity_threshold": 65, "mold_prevention_sustained_minutes": 0},
        can_dry=True,
        automation_enabled=True,
    )
    assert result.prevention_strategy is None
    assert result.prevention_active is False


@pytest.mark.asyncio
async def test_mold_prevention_does_not_act_when_automation_disabled(monkeypatch):
    manager = MoldManager(MagicMock())
    monkeypatch.setattr(
        "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
        lambda *_: (MOLD_RISK_WARNING, 82.0),
    )
    result = await manager.evaluate(
        "studio",
        "Studio",
        27.0,
        72.0,
        29.0,
        {"mold_prevention_enabled": True, "mold_humidity_threshold": 65, "mold_prevention_sustained_minutes": 0},
        can_dry=True,
        automation_enabled=False,
    )
    assert result.prevention_active is False
    assert result.prevention_strategy is None


def test_energy_manager_tracks_and_predicts_device_breakdown():
    from unittest.mock import MagicMock

    from custom_components.roommind.managers.energy_manager import EnergyManager

    hass = MagicMock()
    power = MagicMock(state="0.45", attributes={"unit_of_measurement": "kW"})
    climate = MagicMock(state="cool", attributes={})
    hass.states.get.side_effect = {"sensor.ac_power": power, "climate.ac": climate}.get
    manager = EnergyManager(hass)
    room = {
        "heat_pump_power_watts": 700,
        "devices": [
            {
                "entity_id": "climate.ac",
                "type": "ac",
                "power_sensor_entity_id": "sensor.ac_power",
            }
        ],
    }
    room_state = {"current_temp": 28, "target_temp": 25, "current_humidity": 60, "commanded_mode": "cooling"}
    for i in range(8):
        result = manager.update_room("sala", room, room_state, 32, now=1_700_000_000 + i * 60)
    assert result["ac_device_power_w"] == {"climate.ac": 450.0}
    assert result["predicted_device_power_w"]["climate.ac"] > 0
    predicted, samples = manager.predict_power("sala", "cooling", 28, 25, 32, 60, 700)
    assert predicted is not None and predicted > 0
    assert samples >= 6


def test_energy_manager_bootstraps_device_breakdown_from_history(tmp_path):
    """Per-device learning is restored from RoomMind history after restart."""
    from unittest.mock import MagicMock

    from custom_components.roommind.managers.energy_manager import EnergyManager
    from custom_components.roommind.utils.history_store import HistoryStore

    store = HistoryStore(str(tmp_path / "history"))
    base = time.time()
    for index in range(6):
        store.record(
            "sala",
            {
                "ac_power_w": 450,
                "ac_device_power_w": {"climate.ac": 450},
                "energy_mode": "cooling",
                "room_temp": 28,
                "target_temp": 25,
                "outdoor_temp": 32,
                "current_humidity": 60,
            },
            timestamp=base + index * 60,
        )

    manager = EnergyManager(MagicMock())
    manager.bootstrap("sala", store.read_detail("sala"))

    prediction = manager.predict_device_power("sala", "cooling", 28, 25, 32, 60)
    assert prediction["climate.ac"] > 0


def test_energy_day_follows_ha_timezone_not_os():
    """The energy day rolls over at HA-timezone midnight, whatever the OS TZ is (A7)."""
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    from homeassistant.util import dt as dt_util

    # UTC+14: noon UTC on Jan 1 is already Jan 2 for HA, but still Jan 1 for any
    # realistic OS timezone of a test/CI machine.
    dt_util.set_default_time_zone(ZoneInfo("Pacific/Kiritimati"))
    ts = datetime(2026, 1, 1, 12, 0, tzinfo=UTC).timestamp()

    manager = EnergyManager(MagicMock())
    manager.update_room("studio", {}, {}, None, now=ts)
    assert manager._rooms["studio"].day_key == "2026-01-02"

    boot = EnergyManager(MagicMock())
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(dt_util, "now", lambda time_zone=None: datetime.fromtimestamp(ts, ZoneInfo("Pacific/Kiritimati")))
        boot.bootstrap(
            "studio",
            [
                {"timestamp": ts - 600, "ac_power_w": 1000, "mode": "cooling"},
                {"timestamp": ts, "ac_power_w": 1000, "mode": "cooling"},
                # 11:00 UTC Jan 1 = 01:00 Jan 2 in Kiritimati → still today for HA
                {"timestamp": ts - 3600, "ac_power_w": 1000, "mode": "cooling"},
            ],
        )
    assert boot._rooms["studio"].day_key == "2026-01-02"
    # 900 s (capped gap) + 600 s at 1 kW
    assert boot._rooms["studio"].energy_today_kwh == pytest.approx(1500 / 3600)
