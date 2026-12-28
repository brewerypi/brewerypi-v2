"""Tests for parsing, evaluating and unit-checking formulas."""

import pytest

from brewerypi.formulas import (
    MAX_LENGTH,
    FormulaError,
    check_units,
    evaluate,
    parse,
)

ADF = "(OE - Gravity) / OE * 100"


def test_adf_parses_and_names_its_inputs():
    formula = parse(f"  {ADF}  ")
    assert formula.text == ADF
    assert formula.variables == {"OE", "Gravity"}


def test_adf_in_plato():
    # OE 12 °P, AE 2.4 °P: 9.6 / 12 = 80 %, not 9.6 / 11 = 87.3 %
    assert evaluate(parse(ADF), {"OE": 12.0, "Gravity": 2.4}) == \
        pytest.approx(80.0)


def test_precedence_brackets_and_signs():
    assert evaluate(parse("a + b * 2"), {"a": 1, "b": 3}) == 7
    assert evaluate(parse("(a + b) * 2"), {"a": 1, "b": 3}) == 8
    assert evaluate(parse("-a + +b"), {"a": 1, "b": 3}) == 2
    assert evaluate(parse("a / 4"), {"a": 1}) == 0.25


def test_a_gravity_above_oe_gives_a_negative_value():
    assert evaluate(parse(ADF), {"OE": 12.0, "Gravity": 12.6}) == \
        pytest.approx(-5.0)


@pytest.mark.parametrize(
    "values",
    [
        {"OE": 0.0, "Gravity": 2.0},  # division by zero
        {"OE": None, "Gravity": 2.0},  # an input with no value
        {"Gravity": 2.0},  # an input missing altogether
    ],
)
def test_no_value_where_the_formula_has_none(values):
    assert evaluate(parse(ADF), values) is None


def test_no_value_for_a_result_that_is_not_finite():
    assert evaluate(parse("a * 1e308 * 10"), {"a": 1.0}) is None


@pytest.mark.parametrize(
    "text",
    [
        "OE ** 2",  # power
        "OE % 2",  # remainder
        "OE // 2",  # floor division
        "abs(OE)",  # a call
        "OE.real",  # an attribute
        "OE[0]",  # a subscript
        "OE > 2",  # a comparison
        "OE if OE else 1",  # a conditional
        "lambda: OE",
        "'OE'",  # a string
        "True + OE",  # a boolean
        "__import__('os')",
        "~OE",  # bitwise not
    ],
)
def test_anything_but_arithmetic_is_refused(text):
    with pytest.raises(FormulaError):
        parse(text)


@pytest.mark.parametrize("text", ["", "   ", "(OE - ", "OE = 1", "Lower temp"])
def test_malformed_formulas_are_refused(text):
    with pytest.raises(FormulaError):
        parse(text)


def test_a_name_with_a_space_points_at_underscores():
    with pytest.raises(FormulaError) as refused:
        parse("Lower temperature - 1")
    assert "Lower_temperature" in str(refused.value)


def test_a_constant_is_not_a_formula():
    with pytest.raises(FormulaError) as refused:
        parse("2 * 50")
    assert "constant" in str(refused.value)


def test_length_is_bounded():
    with pytest.raises(FormulaError):
        parse("a" + " + a" * MAX_LENGTH)


def test_same_units_may_be_subtracted():
    check_units(parse(ADF), {"OE": "°P", "Gravity": "°P"})


def test_different_units_may_not_be_subtracted():
    with pytest.raises(FormulaError) as refused:
        check_units(parse(ADF), {"OE": "°P", "Gravity": "SG"})
    assert "OE and Gravity are in different units" in str(refused.value)


def test_no_unit_is_a_unit_of_its_own():
    with pytest.raises(FormulaError):
        check_units(parse("a + b"), {"a": "°P", "b": None})


def test_multiplying_and_dividing_combine_anything():
    check_units(parse("Volume * Gravity / 100"), {
        "Volume": "bbl", "Gravity": "°P"
    })


def test_a_number_takes_the_unit_of_what_it_is_added_to():
    check_units(parse("(OG - SG) / (OG - 1)"), {"OG": "SG", "SG": "SG"})
    with pytest.raises(FormulaError):
        check_units(parse("1 + OE - SG"), {"OE": "°P", "SG": "SG"})
