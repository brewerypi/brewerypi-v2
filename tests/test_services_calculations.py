"""Tests for checking and binding formulas, and the hands-off guards.

The ``world`` fixture is shared with the tests of the services that keep
hands off a calculated value (tag values, properties, wiring, templates).
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from brewerypi.database import Base
from brewerypi.models import Area, Enterprise, Lookup, Site
from brewerypi.services import (
    ValidationError,
    calculated_template_for_tag,
    calculation_inputs,
    calculations_using,
    check_calculation,
    create_element,
    create_element_template,
    create_event_frame_attribute_template,
    create_event_frame_template,
    create_measurement_unit,
    list_event_frame_attributes,
)
from brewerypi.services.calculations import (
    check_property_not_calculated,
    check_tag_not_calculated,
)

ADF = "(OE - Gravity) / OE * 100"


@pytest.fixture
def world():
    """An exclusive Fermenter with FV1 (tags in the Cellar area) and a
    Fermentation holding: OE (property, °P), Gravity (°P), SG (specific
    gravity), Lower temperature (°C), Batch size (property, bbl), Yeast
    generation (property, no unit) and Status (a list).

    Yields (session, ids); ids holds every template by name, plus the
    units, the site, the area and FV1.
    """
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        ent = Enterprise(abbreviation="E", name="Ent")
        session.add(ent)
        session.flush()
        site = Site(
            abbreviation="S", name="Site", enterprise_id=ent.id,
            timezone="UTC",
        )
        session.add(site)
        session.flush()
        area = Area(abbreviation="C", name="Cellar", site_id=site.id)
        status = Lookup(enterprise_id=ent.id, name="FV Status")
        session.add_all([area, status])
        session.flush()
        units = {
            symbol: create_measurement_unit(session, ent.id, symbol, name).id
            for symbol, name in (
                ("°P", "Degree Plato"),
                ("SG", "Specific gravity"),
                ("%", "Percent"),
                ("°C", "Degree Celsius"),
                ("bbl", "Barrel"),
            )
        }
        fermenter = create_element_template(session, site.id, "Fermenter")
        fermentation = create_event_frame_template(
            session, fermenter.id, "Fermentation"
        )
        ids = {
            "site": site.id,
            "area": area.id,
            "ent": ent.id,
            "fermenter": fermenter.id,
            "fermentation": fermentation.id,
            "units": units,
            "status_list": status.id,
        }
        for name, unit, is_property in (
            ("OE", "°P", True),
            ("Gravity", "°P", False),
            ("SG", "SG", False),
            ("Lower temperature", "°C", False),
            ("Batch size", "bbl", True),
            ("Yeast generation", None, True),
        ):
            ids[name] = create_event_frame_attribute_template(
                session,
                fermentation.id,
                name,
                measurement_unit_id=units[unit] if unit else None,
                is_property=is_property,
            ).id
        ids["Status"] = create_event_frame_attribute_template(
            session, fermentation.id, "Status", lookup_id=status.id
        ).id
        ids["fv1"] = create_element(
            session, fermenter.id, "FV1", tag_area_id=area.id
        ).id
        yield session, ids


def adf(session, ids, **kwargs):
    """Create ADF (%) on the Fermentation."""
    return create_event_frame_attribute_template(
        session,
        ids["fermentation"],
        "ADF",
        measurement_unit_id=ids["units"]["%"],
        calculation=ADF,
        **kwargs,
    )


def check(session, ids, calculation, name="X", is_property=False,
          inputs=None):
    return check_calculation(
        session, ids["fermentation"], name, is_property, calculation, inputs
    )


# -- checking a formula -------------------------------------------------------

def test_adf_binds_each_name_to_the_attribute_of_that_name(world):
    session, ids = world
    text, bound = check(session, ids, f" {ADF} ")
    assert text == ADF
    assert {v: t.id for v, t in bound.items()} == {
        "OE": ids["OE"], "Gravity": ids["Gravity"]
    }


def test_underscores_stand_for_spaces(world):
    session, ids = world
    _, bound = check(session, ids, "Lower_temperature * 1.8 + 32")
    assert bound["Lower_temperature"].id == ids["Lower temperature"]


def test_inputs_bind_a_name_to_a_differently_named_attribute(world):
    session, ids = world
    _, bound = check(
        session, ids, "(oe - ae) / oe * 100",
        inputs={"oe": "OE", "ae": "Gravity"},
    )
    assert bound["ae"].id == ids["Gravity"]


def test_an_input_the_formula_does_not_use_is_refused(world):
    session, ids = world
    with pytest.raises(ValidationError) as refused:
        check(session, ids, ADF, inputs={"FG": "Gravity"})
    assert "not used in the formula: FG" in str(refused.value)


def test_a_name_that_names_no_attribute_is_refused(world):
    session, ids = world
    with pytest.raises(ValidationError) as refused:
        check(session, ids, "(OE - FG) / OE * 100")
    message = str(refused.value)
    assert "FG in the formula names no attribute" in message
    assert "Gravity" in message  # lists what there is


def test_a_formula_that_is_not_arithmetic_is_refused(world):
    session, ids = world
    with pytest.raises(ValidationError):
        check(session, ids, "OE ** 2")


def test_an_attribute_is_not_calculated_from_itself(world):
    session, ids = world
    with pytest.raises(ValidationError) as refused:
        check(session, ids, "ADF + Gravity", name="ADF")
    assert "itself" in str(refused.value)


def test_a_list_is_not_an_input(world):
    session, ids = world
    with pytest.raises(ValidationError) as refused:
        check(session, ids, "Status + 1")
    assert "chosen from a list" in str(refused.value)


def test_a_calculated_value_is_not_an_input_yet(world):
    session, ids = world
    adf(session, ids)
    with pytest.raises(ValidationError) as refused:
        check(session, ids, "ADF * Gravity")
    assert "ADF is itself calculated" in str(refused.value)


def test_a_calculated_property_uses_properties_only(world):
    session, ids = world
    _, bound = check(
        session, ids, "Batch_size * OE", name="Extract", is_property=True
    )
    assert set(bound) == {"Batch_size", "OE"}
    with pytest.raises(ValidationError) as refused:
        check(session, ids, ADF, name="Final ADF", is_property=True)
    assert "Gravity is a measurement" in str(refused.value)


def test_a_calculated_measurement_follows_a_measurement(world):
    session, ids = world
    with pytest.raises(ValidationError) as refused:
        check(session, ids, "Batch_size * OE")
    assert "calculated property instead" in str(refused.value)


def test_a_calculated_measurement_follows_one_measurement_for_now(world):
    session, ids = world
    with pytest.raises(ValidationError) as refused:
        check(session, ids, "Gravity * SG")
    assert "one measurement for now" in str(refused.value)


def test_subtracting_different_units_is_refused(world):
    session, ids = world
    with pytest.raises(ValidationError) as refused:
        check(
            session, ids, "(OE - SG) / OE * 100",
            inputs={"OE": "OE", "SG": "SG"},
        )
    assert "different units" in str(refused.value)
    # a property with no unit is a unit of its own
    with pytest.raises(ValidationError):
        check(
            session, ids, "Yeast_generation + OE", name="Y",
            is_property=True,
        )


# -- what binding leaves behind -----------------------------------------------

def test_bindings_and_who_uses_an_input(world):
    session, ids = world
    template = adf(session, ids)
    assert [(v, t.name) for v, t in calculation_inputs(session, template)] \
        == [("Gravity", "Gravity"), ("OE", "OE")]
    assert [t.name for t in calculations_using(session, ids["OE"])] == \
        ["ADF"]
    assert calculations_using(session, ids["SG"]) == []


def test_a_calculated_measurement_is_found_by_its_tag(world):
    session, ids = world
    template = adf(session, ids)
    [wiring] = [
        w for w in list_event_frame_attributes(session, element_id=ids["fv1"])
        if w.event_frame_attribute_template_id == template.id
    ]
    assert calculated_template_for_tag(session, wiring.tag_id) == template
    gravity = next(
        w for w in list_event_frame_attributes(session, element_id=ids["fv1"])
        if w.event_frame_attribute_template_id == ids["Gravity"]
    )
    assert calculated_template_for_tag(session, gravity.tag_id) is None


# -- hands off ----------------------------------------------------------------

def test_the_refusal_says_what_to_correct_instead(world):
    session, ids = world
    template = adf(session, ids)
    wiring = list_event_frame_attributes(
        session, event_frame_attribute_template_id=template.id
    )[0]
    with pytest.raises(ValidationError) as refused:
        check_tag_not_calculated(session, wiring.tag_id)
    assert str(refused.value) == (
        "ADF is calculated from Gravity and OE and can't be entered or "
        "changed by hand; correct Gravity or OE instead"
    )


def test_a_calculated_property_is_hands_off_too(world):
    session, ids = world
    extract = create_event_frame_attribute_template(
        session, ids["fermentation"], "Extract", is_property=True,
        calculation="Batch_size * OE",
    )
    with pytest.raises(ValidationError) as refused:
        check_property_not_calculated(session, extract)
    assert "Extract is calculated from Batch size and OE" in \
        str(refused.value)
