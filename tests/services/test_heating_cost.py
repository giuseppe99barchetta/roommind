"""Compare what a kWh of heat costs from the boiler and from the ACs."""

import pytest

from custom_components.roommind.services.heating_cost import compare_costs

FULL = {
    "energy_price_per_kwh": 0.25,
    "gas_price_per_m3": 1.0,
    "gas_kwh_per_m3": 10.0,
    "boiler_efficiency_percent": 80,  # 0.125 per kWh of heat: the ACs need a COP of 2
    "heat_pump_cop_warm": 4.0,
    "heat_pump_cop_cold": 1.2,  # 0.2 per degree
}


def test_the_costs_and_the_temperature_where_they_are_equal():
    result = compare_costs(FULL, 2.0)
    assert result["boiler_cost"] == pytest.approx(0.125)
    assert result["break_even_cop"] == pytest.approx(2.0)
    assert result["cop"] == pytest.approx(3.0)
    assert result["ac_cost"] == pytest.approx(0.0833, abs=1e-4)
    assert result["break_even_outdoor"] == pytest.approx(-3.0)
    assert result["cheaper"] == "ac"
    assert result["missing"] == []


@pytest.mark.parametrize(("outdoor", "cheaper"), [(-6.0, "boiler"), (-3.0, "similar"), (5.0, "ac")])
def test_a_small_difference_counts_as_similar(outdoor, cheaper):
    assert compare_costs(FULL, outdoor)["cheaper"] == cheaper


def test_nothing_is_assumed_for_missing_values():
    result = compare_costs({}, 5.0)
    assert result["missing"] == [
        "energy_price_per_kwh",
        "gas_price_per_m3",
        "boiler_efficiency_percent",
        "heat_pump_cop_warm",
        "heat_pump_cop_cold",
    ]
    for key in ("boiler_cost", "ac_cost", "break_even_cop", "break_even_outdoor", "cop", "cheaper"):
        assert result[key] is None


def test_the_needed_cop_works_without_the_cop_of_the_ac():
    settings = {**FULL, "heat_pump_cop_warm": 0, "heat_pump_cop_cold": 0}
    result = compare_costs(settings, 5.0)
    assert result["break_even_cop"] == pytest.approx(2.0)
    assert result["cop"] is result["ac_cost"] is result["cheaper"] is None


def test_the_cop_is_not_extended_into_colder_weather():
    assert compare_costs(FULL, -8.0)["cop"] is None
    assert compare_costs(FULL, 15.0)["cop"] == pytest.approx(4.0)  # careful: no better than at 7 °C
    assert compare_costs(FULL, None)["cop"] is None


@pytest.mark.parametrize("gas_price", [0.4, 5.0])
def test_no_equal_temperature_when_one_source_is_always_cheaper(gas_price):
    assert compare_costs({**FULL, "gas_price_per_m3": gas_price}, 2.0)["break_even_outdoor"] is None


def test_equal_cops_give_no_equal_temperature():
    assert compare_costs({**FULL, "heat_pump_cop_cold": 4.0}, 2.0)["break_even_outdoor"] is None


def test_the_usual_energy_content_of_gas_is_the_default():
    settings = {key: value for key, value in FULL.items() if key != "gas_kwh_per_m3"}
    assert compare_costs(settings, 2.0)["boiler_cost"] == pytest.approx(1 / (10.69 * 0.8), abs=1e-4)
