"""What the house meter shows when an AC starts on its own."""

from custom_components.roommind.managers.start_power_learner import WINDOW_S, StartPowerLearner


def _start(learner, base=800.0, peaks=(1500.0, 2200.0, 2000.0), *, load="sala", t=0.0, alone=True):
    learner.started(load, base, t, alone=alone)
    for i, value in enumerate(peaks, start=1):
        learner.reading(value, t + 60 * i)
    return learner.reading(base, t + WINDOW_S + 1)


def test_the_rise_to_the_peak_is_learned_after_the_window():
    learner = StartPowerLearner()
    assert learner.started("sala", 800.0, 0.0, alone=True) is None
    learner.reading(2200.0, 60.0)
    assert learner.estimate("sala") is None
    assert learner.reading(900.0, WINDOW_S + 1) is True
    assert learner.get_state() == {"sala": [1400.0]}


def test_an_estimate_needs_three_starts_and_leans_high():
    learner = StartPowerLearner()
    for i, peak in enumerate((2000.0, 2600.0, 2200.0)):
        _start(learner, peaks=(peak,), t=i * 1000.0)
    assert learner.estimate("sala") == 1800.0  # 1200, 1400, 1800 -> the upper one


def test_starts_together_or_with_another_ac_running_are_not_measured():
    learner = StartPowerLearner()
    learner.started("sala", 800.0, 0.0, alone=True)
    learner.started("studio", 800.0, 5.0, alone=True)
    learner.reading(4300.0, 120.0)
    learner.reading(900.0, WINDOW_S + 10)
    _start(learner, load="camera", alone=False)
    assert learner.get_state() == {}


def test_implausible_rises_are_dropped():
    learner = StartPowerLearner()
    _start(learner, peaks=(850.0,))
    _start(learner, peaks=(9000.0,), t=1000.0)
    assert learner.get_state() == {}


def test_no_reading_no_measurement():
    learner = StartPowerLearner()
    learner.started("sala", None, 0.0, alone=True)
    learner.reading(None, 60.0)
    learner.reading(900.0, WINDOW_S + 1)
    assert learner.get_state() == {}


def test_only_the_last_starts_are_kept_and_bad_state_is_ignored():
    learner = StartPowerLearner()
    for i in range(15):
        _start(learner, peaks=(1000.0 + i,), t=i * 1000.0)
    assert len(learner.get_state()["sala"]) == 10
    restored = StartPowerLearner()
    restored.load_state({"sala": [1500.0, "x", -3, 1700.0], "bad": "x"})
    assert restored.get_state() == {"sala": [1500.0, 1700.0]}
