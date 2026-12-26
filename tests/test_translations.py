"""strings.json and translations/en.json must describe the same keys (U4)."""

import json
from pathlib import Path

import pytest

from custom_components.roommind.coordinator import _SUPPORT_REASONS
from custom_components.roommind.managers.boiler_manager import SMART_CONTROL_STATES, SUPPORT_USABLE_STATES

ROOT = Path(__file__).parent.parent / "custom_components" / "roommind"


def _keys(data: dict, prefix: str = "") -> set[str]:
    keys: set[str] = set()
    for key, value in data.items():
        keys |= _keys(value, f"{prefix}{key}.") if isinstance(value, dict) else {prefix + key}
    return keys


def test_en_translation_matches_strings():
    strings = json.loads((ROOT / "strings.json").read_text(encoding="utf-8"))
    english = json.loads((ROOT / "translations" / "en.json").read_text(encoding="utf-8"))
    assert _keys(english) == _keys(strings)


@pytest.mark.parametrize("language", ["de", "en", "fr", "it"])
def test_the_panel_names_every_support_valve_state(language):
    """The panel builds these keys from the state the boiler manager reports."""
    locale = json.loads((ROOT.parents[1] / "frontend/src/locales" / f"{language}.json").read_text(encoding="utf-8"))
    valve_states = {"unavailable", "opening_limited", "position_unknown", "no_feedback", "off", "not_heating"}
    states = SUPPORT_USABLE_STATES | SMART_CONTROL_STATES | set(_SUPPORT_REASONS) | valve_states
    assert [state for state in sorted(states) if not locale.get(f"insights.boiler.valve_{state}")] == []
