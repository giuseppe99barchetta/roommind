"""Heating rate learned per heat source (P1): beside the EKF, never changing it."""

from __future__ import annotations

import importlib.util
import math
import random
import subprocess
import sys
from pathlib import Path

import pytest

from custom_components.roommind.const import (
    SOURCE_RESPONSE_MIN_SAMPLES,
    SOURCE_RESPONSE_SEGMENT_MINUTES,
    SOURCE_RESPONSE_SETTLE_MINUTES,
)
from custom_components.roommind.control.source_response import SourceResponse
from custom_components.roommind.control.thermal_model import RoomModelManager, ThermalEKF

BASE = "b01b1453"  # v1.28.0, before P1
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def old_thermal_model(tmp_path_factory):
    """The released thermal model, loaded from git as its own module."""
    source = subprocess.run(
        ["git", "show", f"{BASE}:custom_components/roommind/control/thermal_model.py"],
        cwd=REPO,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if source.returncode != 0:
        pytest.skip(f"{BASE} is not in this checkout")
    path = tmp_path_factory.mktemp("old") / "thermal_model_old.py"
    # Its relative import of the constants points at the current package (unchanged ones)
    path.write_text(
        source.stdout.replace("from ..const import", "from custom_components.roommind.const import"),
        encoding="utf-8",
    )
    spec = importlib.util.spec_from_file_location("thermal_model_old", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["thermal_model_old"] = module
    spec.loader.exec_module(module)
    return module


def _steps(seed=1, n=400):
    """A recorded mix of idle, heating, cooling, sun and occupancy batches (3 min each)."""
    rng = random.Random(seed)
    T, T_out = 18.0, 6.0
    steps = []
    for i in range(n):
        mode = ("idle", "heating", "heating", "idle", "cooling")[(i // 40) % 5]
        pf = 1.0 if mode != "idle" else 0.0
        u = {"heating": 2.0, "cooling": -2.5}.get(mode, 0.0) * pf
        T = T_out + u / 0.12 + (T - T_out - u / 0.12) * math.exp(-0.12 * 0.05) + rng.gauss(0, 0.05)
        steps.append(
            {
                "T": round(T, 2),
                "T_out": T_out,
                "mode": mode,
                "pf": pf,
                "q_solar": 0.4 if 100 < i < 160 else 0.0,
                "q_occupancy": 1.0 if i % 7 == 0 else 0.0,
                "fractions": (1.0, 0.0) if (i // 40) % 2 else (0.0, 1.0),
            }
        )
    return steps


def _replay(ekf, steps, *, fractions):
    for step in steps:
        ekf.update(
            step["T"],
            step["T_out"],
            step["mode"],
            3.0,
            power_fraction=step["pf"],
            q_solar=step["q_solar"],
            q_occupancy=step["q_occupancy"],
            **({"source_fractions": step["fractions"]} if fractions else {}),
        )
    return ekf


@pytest.mark.parametrize("fractions", [False, True])
def test_the_ekf_is_identical_to_the_released_one(old_thermal_model, fractions):
    """Single-source rooms (no fractions) and rooms with both sources learn the very same EKF."""
    steps = _steps()
    old = _replay(old_thermal_model.ThermalEKF(), steps, fractions=False)
    new = _replay(ThermalEKF(), steps, fractions=fractions)
    assert new._x == old._x
    assert new._P == old._P
    assert new.confidence == old.confidence
    assert vars(new.get_model()) == {**vars(old.get_model()), "Q_residual": None}
    assert (new._source is not None) is fractions


def test_a_model_saved_now_loads_in_the_released_version(old_thermal_model):
    """Rolling back keeps the learned model: the released loader ignores the new key."""
    new = _replay(ThermalEKF(), _steps(), fractions=True)
    saved = new.to_dict()
    assert "source_response" in saved
    old = old_thermal_model.ThermalEKF.from_dict(saved)
    assert old._x == new._x
    assert old._P == new._P


def test_a_released_model_loads_unchanged_and_learns_sources_from_its_rate():
    released = _replay(ThermalEKF(), _steps(), fractions=False).to_dict()
    ekf = ThermalEKF.from_dict(released)
    assert ekf._source is None
    assert ekf.to_dict() == released  # nothing added until the room learns per source
    learner = ekf.source_learner()
    assert learner.b == [ekf._x[2], ekf._x[2]]
    assert ekf._x == ThermalEKF.from_dict(released)._x


def _room(*, alpha=0.1, rad=0.3, ac=2.0, T0=17.5, T_out=8.0, seed=3):
    """A simulated room: radiator and AC rates apart, a little sensor noise."""
    rng = random.Random(seed)
    state = {"T": T0}

    def step(pf_rad, pf_ac, minutes=3.0):
        u = rad * pf_rad + ac * pf_ac
        dt = minutes / 60
        state["T"] = T_out + u / alpha + (state["T"] - T_out - u / alpha) * math.exp(-alpha * dt)
        return round(state["T"] + rng.gauss(0, 0.03), 2)

    return step


def _learn(ekf, step, fractions, batches, *, T_out=8.0):
    for _ in range(batches):
        pf = max(fractions)
        ekf.update(
            step(*fractions), T_out, "heating" if pf > 0 else "idle", 3.0, power_fraction=pf, source_fractions=fractions
        )


def _trained_room(**room):
    """Idle hours first (the EKF's alpha), then each source alone for hours."""
    ekf = ThermalEKF()
    step = _room(**room)
    _learn(ekf, step, (0.0, 0.0), 160)
    for _ in range(3):
        _learn(ekf, step, (1.0, 0.0), 50)
        _learn(ekf, step, (0.0, 0.0), 30)
        _learn(ekf, step, (0.0, 1.0), 50)
        _learn(ekf, step, (0.0, 0.0), 30)
    return ekf


def test_each_source_learns_its_own_rate():
    """The bedroom: the radiator behind the door barely heats, the AC does."""
    ekf = _trained_room()
    rad = ekf.source_estimate("radiators")
    ac = ekf.source_estimate("ac")
    assert rad.status == ac.status == "ok"
    assert rad.samples >= SOURCE_RESPONSE_MIN_SAMPLES
    assert rad.rate < 0.6
    assert ac.rate > 1.4
    assert ac.rate > 3 * rad.rate


def test_batches_with_both_sources_learn_only_their_sum():
    ekf = ThermalEKF()
    step = _room()
    _learn(ekf, step, (0.0, 0.0), 160)
    _learn(ekf, step, (1.0, 1.0), 300)
    rad, ac = ekf.source_estimate("radiators"), ekf.source_estimate("ac")
    assert rad.status == ac.status == "learning"  # no exclusive batch: neither is known
    assert rad.samples == ac.samples == 0
    assert ekf._source.n_mixed > 0
    assert rad.rate + ac.rate == pytest.approx(2.3, abs=0.5)  # the sum is learned


def test_a_fresh_mix_waits_before_it_learns():
    """Warm-up and the other source's afterglow stay out: the first minutes of a mix teach nothing."""
    ekf = ThermalEKF()
    step = _room()
    _learn(ekf, step, (0.0, 0.0), 10)
    settle_batches = int(SOURCE_RESPONSE_SETTLE_MINUTES // 3)
    _learn(ekf, step, (1.0, 0.0), settle_batches)
    assert ekf._source.n == [0, 0]
    _learn(ekf, step, (1.0, 0.0), 2)
    assert ekf._source.n[0] == 0  # settled, but its first segment is not complete
    _learn(ekf, step, (1.0, 0.0), int(SOURCE_RESPONSE_SEGMENT_MINUTES // 3))
    assert ekf._source.n[0] > 0
    _learn(ekf, step, (0.0, 1.0), settle_batches + 3)  # the switch starts over
    assert ekf._source.n[1] == 0


@pytest.mark.parametrize("pause", ["idle", "window", "sync"])
def test_a_pause_starts_the_settle_time_over(pause):
    ekf = ThermalEKF()
    step = _room()
    _learn(ekf, step, (0.0, 0.0), 2)
    _learn(ekf, step, (1.0, 0.0), 20)
    learned = ekf._source.n[0]
    assert learned > 0
    if pause == "idle":
        _learn(ekf, step, (0.0, 0.0), 1)
    elif pause == "window":
        ekf.update_window_open(17.0, 8.0, 3.0)
    else:
        ekf.sync_temperature(17.0)
    _learn(ekf, step, (1.0, 0.0), 12)  # one segment's worth, but the mix settles again first
    assert ekf._source.n[0] == learned


def test_resetting_one_source_keeps_the_other_and_the_ekf():
    ekf = _trained_room()
    x, ac = list(ekf._x), ekf.source_estimate("ac")
    ekf.reset_source("radiators")
    rad = ekf.source_estimate("radiators")
    assert rad.rate == pytest.approx(ekf._x[2])
    assert rad.samples == 0
    assert rad.status == "no_data"
    assert ekf.source_estimate("ac") == ac
    assert ekf._x == x


def test_the_learned_rates_survive_a_restart():
    ekf = _trained_room()
    loaded = ThermalEKF.from_dict(ekf.to_dict())
    for source in ("radiators", "ac"):
        assert loaded.source_estimate(source) == ekf.source_estimate(source)


@pytest.mark.parametrize(
    "stored",
    [
        None,
        "x",
        {"b": [1.0]},
        {"b": [1.0, 2.0], "P": [[1.0]], "n": [0, 0]},
        {"b": [float("nan"), 1.0], "P": [[1.0, 0.0], [0.0, 1.0]], "n": [0, 0]},
        {"b": [1.0, 2.0], "P": [[1.0, 0.0], [0.0, 1.0]], "n": [0, 0], "n_mixed": "x"},
        {"b": [1.0, 2.0], "P": [[1.0, 0.0], [0.0, 1.0]], "n": [float("inf"), 0]},
    ],
)
def test_a_damaged_entry_is_dropped_not_the_model(stored):
    data = _replay(ThermalEKF(), _steps(n=50), fractions=False).to_dict()
    data["source_response"] = stored
    ekf = ThermalEKF.from_dict(data)
    assert ekf._source is None
    assert ekf._x == ThermalEKF.from_dict({k: v for k, v in data.items() if k != "source_response"})._x
    assert SourceResponse.from_dict(stored, rate_min=0.1, rate_max=200.0, q_drift=0.005) is None


def _manager(ekf):
    manager = RoomModelManager()
    manager._estimators["bed"] = ekf
    return manager


def test_the_controller_plans_with_the_known_rate_of_the_source_that_heats():
    ekf = _trained_room()
    manager = _manager(ekf)
    blended = manager.get_model("bed")
    rad, ac = ekf.source_estimate("radiators"), ekf.source_estimate("ac")
    assert ekf.confidence >= 0.5
    for hint, rate in (("ac", ac.rate), ("radiators", rad.rate), ("both", rad.rate + ac.rate)):
        manager.set_source_hint("bed", hint)
        model = manager.get_control_model("bed")
        assert model.Q_heat == pytest.approx(rate)
        assert model.residual_rate == pytest.approx(rad.rate)  # afterglow is the radiators'
        assert model.U == blended.U
    manager.set_source_hint("bed", None)
    assert vars(manager.get_control_model("bed")) == vars(blended)


def test_an_unknown_rate_keeps_the_blended_model():
    ekf = ThermalEKF()
    step = _room()
    _learn(ekf, step, (0.0, 0.0), 160)
    _learn(ekf, step, (0.0, 1.0), 20)  # some AC data, not enough
    manager = _manager(ekf)
    manager.set_source_hint("bed", "ac")
    assert ekf.source_estimate("ac").status == "learning"
    assert vars(manager.get_control_model("bed")) == vars(manager.get_model("bed"))
    assert manager.known_source_rate("bed", "ac") is None


def test_a_weak_room_model_keeps_known_rates_unused():
    ekf = _trained_room()
    manager = _manager(ekf)
    ekf._n_idle = ekf._n_heating = 0  # as if the room's model had little data
    assert ekf.confidence < 0.5
    assert manager.known_source_rate("bed", "radiators") is None


def test_the_info_names_each_source():
    info = _trained_room().source_response_info()
    assert set(info) == {"radiators", "ac", "mixed_samples"}
    assert info["radiators"]["status"] == "ok"
    assert info["radiators"]["hold"] < info["ac"]["hold"]
    assert ThermalEKF().source_response_info()["ac"]["status"] == "no_data"


def test_a_stored_covariance_is_kept_positive_definite():
    stored = {"b": [1.0, 2.0], "P": [[1.0, 5.0], [5.0, 1.0]], "n": [0, 0]}
    learner = SourceResponse.from_dict(stored, rate_min=0.1, rate_max=200.0, q_drift=0.005)
    (p00, p01), (_, p11) = learner.P
    assert p00 * p11 - p01 * p01 > 0
