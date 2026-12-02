"""Which heat source a person chose for the house or a room, and until when."""

from custom_components.roommind.utils.heat_source_choice import choose, effective_choice

NOW = 1_000_000.0


def test_without_a_choice_it_is_automatic():
    assert effective_choice({}, {}, NOW) == "auto"


def test_the_house_choice_applies_until_it_ends():
    settings = {"heat_source_choice": {"mode": "radiators", "until": NOW + 60}}
    assert effective_choice(settings, {}, NOW) == "radiators"
    assert effective_choice(settings, {}, NOW + 61) == "auto"


def test_until_changed_has_no_end():
    assert effective_choice({"heat_source_choice": {"mode": "ac", "until": None}}, {}, NOW + 1e9) == "ac"


def test_a_room_choice_comes_before_the_house():
    settings = {"heat_source_choice": {"mode": "radiators", "until": None}}
    room = {"heat_source_choice": {"mode": "auto", "until": None}}
    assert effective_choice(settings, room, NOW) == "auto"
    assert effective_choice(settings, {"heat_source_choice": {"mode": "house"}}, NOW) == "radiators"
    ended = {"heat_source_choice": {"mode": "both", "until": NOW - 1}}
    assert effective_choice(settings, ended, NOW) == "radiators"


def test_unusable_values_are_automatic():
    for value in ("x", {"mode": "fire"}, {"mode": "ac", "until": "soon"}, None):
        assert effective_choice({"heat_source_choice": value}, {}, NOW) == "auto"


def test_a_new_choice_gets_its_end():
    assert choose("radiators", 120, NOW) == {"mode": "radiators", "until": NOW + 7200}
    assert choose("radiators", 0, NOW) == {"mode": "radiators", "until": None}
    assert choose("auto", 120, NOW) == {"mode": "auto", "until": None}
    assert choose("house", 120, NOW) == {"mode": "house", "until": None}
