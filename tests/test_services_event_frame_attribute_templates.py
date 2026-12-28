"""Tests for event frame attribute template services and guard extensions."""

# The world fixture is imported from the calculations' tests, and a test
# naming it as a parameter "redefines" it.
# ruff: noqa: F811

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from brewerypi.database import Base
from brewerypi.models import (
    CalculationInput,
    Enterprise,
    Lookup,
    LookupValue,
    Site,
    Tag,
)
from brewerypi.services import (
    ConflictError,
    NotFoundError,
    ValidationError,
    create_element_template,
    create_event_frame_attribute_template,
    create_event_frame_template,
    create_measurement_unit,
    delete_event_frame_attribute_template,
    delete_event_frame_template,
    delete_lookup,
    delete_lookup_value,
    delete_measurement_unit,
    get_event_frame_attribute_template,
    list_event_frame_attribute_templates,
    list_event_frame_attributes,
    update_event_frame_attribute_template,
)
from tests.test_services_calculations import ADF, adf, world  # noqa: F401


@pytest.fixture
def ctx():
    """Enterprise with a Fermentation event frame template; an FV Status
    lookup (Ready to fill / Empty) and a Plato unit. Yields (session, ids)."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        ent = Enterprise(abbreviation="E", name="Ent")
        ent2 = Enterprise(abbreviation="E2", name="Ent Two")
        session.add_all([ent, ent2])
        session.flush()
        site = Site(
            abbreviation="S", name="Site",
            enterprise_id=ent.id, timezone="UTC",
        )
        session.add(site)
        session.flush()
        ferm_t = create_element_template(session, site.id, "Fermenter")
        ef = create_event_frame_template(session, ferm_t.id, "Fermentation")
        status = Lookup(enterprise_id=ent.id, name="FV Status")
        session.add(status)
        session.flush()
        ready = LookupValue(
            lookup_id=status.id, name="Ready to fill", is_selectable=True
        )
        empty = LookupValue(
            lookup_id=status.id, name="Empty", is_selectable=True
        )
        disabled = LookupValue(
            lookup_id=status.id, name="N/A", is_selectable=False
        )
        session.add_all([ready, empty, disabled])
        unit = create_measurement_unit(session, ent.id, "P", "Plato")
        foreign_lookup = Lookup(enterprise_id=ent2.id, name="Other")
        session.add(foreign_lookup)
        session.flush()
        yield session, {
            "site": site.id,
            "ef": ef.id,
            "status": status.id,
            "ready": ready.id,
            "empty": empty.id,
            "disabled": disabled.id,
            "unit": unit.id,
            "foreign_lookup": foreign_lookup.id,
        }


def test_create_numeric_with_float_defaults(ctx):
    session, ids = ctx
    at = create_event_frame_attribute_template(
        session, ids["ef"], "Gravity",
        measurement_unit_id=ids["unit"],
        default_start_value=12.5, default_end_value=2.5,
    )
    assert at.default_start_value == 12.5
    assert at.default_end_value == 2.5


def test_create_lookup_with_value_defaults(ctx):
    session, ids = ctx
    at = create_event_frame_attribute_template(
        session, ids["ef"], "Status", lookup_id=ids["status"],
        default_start_lookup_value_id=ids["ready"],
        default_end_lookup_value_id=ids["empty"],
    )
    assert at.default_start_lookup_value_id == ids["ready"]
    assert at.default_end_lookup_value_id == ids["empty"]


def test_reject_both_types(ctx):
    session, ids = ctx
    with pytest.raises(ValidationError):
        create_event_frame_attribute_template(
            session, ids["ef"], "X",
            lookup_id=ids["status"], measurement_unit_id=ids["unit"],
        )


def test_reject_float_default_on_lookup_attr(ctx):
    session, ids = ctx
    with pytest.raises(ValidationError):
        create_event_frame_attribute_template(
            session, ids["ef"], "Status", lookup_id=ids["status"],
            default_start_value=12.5,
        )


def test_reject_lookup_default_on_numeric_attr(ctx):
    session, ids = ctx
    with pytest.raises(ValidationError):
        create_event_frame_attribute_template(
            session, ids["ef"], "Gravity",
            measurement_unit_id=ids["unit"],
            default_start_lookup_value_id=ids["ready"],
        )


def test_reject_default_from_wrong_lookup(ctx):
    session, ids = ctx
    # a value from a different lookup can't be a default here
    other_val_lookup = ids["foreign_lookup"]  # noqa: F841
    with pytest.raises((ValidationError, NotFoundError)):
        create_event_frame_attribute_template(
            session, ids["ef"], "Status", lookup_id=ids["status"],
            default_start_lookup_value_id=99999,
        )


def test_reject_non_selectable_default(ctx):
    session, ids = ctx
    with pytest.raises(ValidationError):
        create_event_frame_attribute_template(
            session, ids["ef"], "Status", lookup_id=ids["status"],
            default_start_lookup_value_id=ids["disabled"],
        )


def test_reject_foreign_lookup(ctx):
    session, ids = ctx
    with pytest.raises(ValidationError):
        create_event_frame_attribute_template(
            session, ids["ef"], "X", lookup_id=ids["foreign_lookup"]
        )


def test_duplicate_name(ctx):
    session, ids = ctx
    create_event_frame_attribute_template(session, ids["ef"], "Gravity")
    with pytest.raises(ConflictError):
        create_event_frame_attribute_template(session, ids["ef"], "Gravity")


def test_name_rejects_dot(ctx):
    session, ids = ctx
    with pytest.raises(ValidationError):
        create_event_frame_attribute_template(session, ids["ef"], "OG.FG")


def test_update_name_and_default(ctx):
    session, ids = ctx
    at = create_event_frame_attribute_template(
        session, ids["ef"], "Gravity",
        measurement_unit_id=ids["unit"], default_start_value=12.5,
    )
    update_event_frame_attribute_template(
        session, at.id, name="OG", default_start_value=13.0
    )
    got = get_event_frame_attribute_template(session, at.id)
    assert got.name == "OG"
    assert got.default_start_value == 13.0


def test_update_clear_default(ctx):
    session, ids = ctx
    at = create_event_frame_attribute_template(
        session, ids["ef"], "Gravity",
        measurement_unit_id=ids["unit"], default_start_value=12.5,
    )
    update_event_frame_attribute_template(
        session, at.id, default_start_value=None
    )
    assert get_event_frame_attribute_template(
        session, at.id
    ).default_start_value is None


def test_update_default_type_mismatch_rejected(ctx):
    session, ids = ctx
    at = create_event_frame_attribute_template(
        session, ids["ef"], "Status", lookup_id=ids["status"],
    )
    # can't set a numeric default on a lookup-typed attribute
    with pytest.raises(ValidationError):
        update_event_frame_attribute_template(
            session, at.id, default_start_value=5.0
        )


def test_list_and_delete(ctx):
    session, ids = ctx
    a = create_event_frame_attribute_template(session, ids["ef"], "Gravity")
    create_event_frame_attribute_template(session, ids["ef"], "pH")
    assert len(
        list_event_frame_attribute_templates(
            session, event_frame_template_id=ids["ef"]
        )
    ) == 2
    delete_event_frame_attribute_template(session, a.id)
    assert len(
        list_event_frame_attribute_templates(
            session, event_frame_template_id=ids["ef"]
        )
    ) == 1


# -- guard extensions ------------------------------------------------------

def test_delete_lookup_refused_when_ef_attr_uses_it(ctx):
    session, ids = ctx
    create_event_frame_attribute_template(
        session, ids["ef"], "Status", lookup_id=ids["status"]
    )
    with pytest.raises(ValidationError):
        delete_lookup(session, ids["status"])


def test_delete_unit_refused_when_ef_attr_uses_it(ctx):
    session, ids = ctx
    create_event_frame_attribute_template(
        session, ids["ef"], "Gravity", measurement_unit_id=ids["unit"]
    )
    with pytest.raises(ValidationError):
        delete_measurement_unit(session, ids["unit"])


def test_delete_lookup_value_refused_when_default(ctx):
    session, ids = ctx
    create_event_frame_attribute_template(
        session, ids["ef"], "Status", lookup_id=ids["status"],
        default_start_lookup_value_id=ids["ready"],
    )
    with pytest.raises(ValidationError):
        delete_lookup_value(session, ids["ready"])


# -- batch measurements need exclusive equipment ---------------------------
#
# Readings are a batch's by time alone, so batches that overlap on
# non-exclusive equipment would share every reading of a measurement. Such a
# batch type holds properties; its measurements go on steps.

def _brew_on_a_brewhouse(session, ids):
    brewhouse = create_element_template(
        session, ids["site"], "Brewhouse", exclusive=False
    )
    return create_event_frame_template(session, brewhouse.id, "Brew").id


def test_a_measurement_on_non_exclusive_equipment_is_refused(ctx):
    session, ids = ctx
    brew = _brew_on_a_brewhouse(session, ids)
    with pytest.raises(ValidationError) as refused:
        create_event_frame_attribute_template(
            session, brew, "Gravity", measurement_unit_id=ids["unit"]
        )
    message = str(refused.value)
    assert "'Brewhouse' is not exclusive" in message
    assert "step" in message and "property" in message
    assert list_event_frame_attribute_templates(session, brew) == []


def test_a_property_on_non_exclusive_equipment_is_allowed(ctx):
    session, ids = ctx
    brew = _brew_on_a_brewhouse(session, ids)
    size = create_event_frame_attribute_template(
        session, brew, "Batch size", is_property=True
    )
    assert size.is_property is True


def test_a_measurement_on_exclusive_equipment_is_allowed(ctx):
    session, ids = ctx
    gravity = create_event_frame_attribute_template(
        session, ids["ef"], "Gravity", measurement_unit_id=ids["unit"]
    )
    assert gravity.is_property is False


# -- calculated attributes ---------------------------------------------------
#
# A formula over the batch type's other attributes; written only by the
# calculation engine. Checking the formula itself is tested with
# ``services.calculations``; these cover creating, changing and deleting.

def test_a_calculated_measurement_is_stored_bound_and_wired(world):
    session, ids = world
    template = adf(session, ids)
    assert template.is_calculated is True
    assert template.calculation == ADF
    assert [(row.variable, row.input_template_id)
            for row in template.calculation_inputs] == [
        ("Gravity", ids["Gravity"]), ("OE", ids["OE"])
    ]
    # it is a measurement, so FV1 gets a tag of its own for it
    [wiring] = list_event_frame_attributes(
        session, event_frame_attribute_template_id=template.id
    )
    assert wiring.owns_tag is True
    assert session.get(Tag, wiring.tag_id).name == "FV1.ADF"


def test_a_calculated_property_has_no_tag(world):
    session, ids = world
    extract = create_event_frame_attribute_template(
        session, ids["fermentation"], "Extract", is_property=True,
        calculation="Batch_size * OE",
    )
    assert extract.is_calculated and extract.is_property
    assert list_event_frame_attributes(
        session, event_frame_attribute_template_id=extract.id
    ) == []


@pytest.mark.parametrize(
    "extra, refused_for",
    [
        ({"lookup_id": "status_list"}, "chosen from a list"),
        ({"is_property": True, "is_required": True}, "can't be required"),
        ({"default_start_value": 0.0}, "no start or end default"),
        ({"default_end_value": 80.0}, "no start or end default"),
    ],
)
def test_a_calculated_attribute_is_numeric_and_never_entered(
    world, extra, refused_for
):
    session, ids = world
    if extra.get("lookup_id") == "status_list":
        extra = {"lookup_id": ids["status_list"]}
    with pytest.raises(ValidationError) as refused:
        create_event_frame_attribute_template(
            session, ids["fermentation"], "X",
            calculation="OE * 2" if extra.get("is_property") else ADF,
            **extra,
        )
    assert refused_for in str(refused.value)


def test_a_refused_formula_creates_nothing(world):
    session, ids = world
    before = len(list_event_frame_attribute_templates(
        session, ids["fermentation"]
    ))
    with pytest.raises(ValidationError):
        create_event_frame_attribute_template(
            session, ids["fermentation"], "ADF", calculation="(OE - FG) / OE"
        )
    assert len(list_event_frame_attribute_templates(
        session, ids["fermentation"]
    )) == before


def test_inputs_without_a_formula_are_refused(world):
    session, ids = world
    with pytest.raises(ValidationError) as refused:
        create_event_frame_attribute_template(
            session, ids["fermentation"], "X", inputs={"a": "OE"}
        )
    assert "give the formula too" in str(refused.value)


def test_changing_the_formula_rebinds_it(world):
    session, ids = world
    template = adf(session, ids)
    update_event_frame_attribute_template(
        session, template.id,
        calculation="(oe - ae) / oe * 100",
        inputs={"oe": "OE", "ae": "Gravity"},
    )
    assert template.calculation == "(oe - ae) / oe * 100"
    assert [row.variable for row in template.calculation_inputs] == \
        ["ae", "oe"]


def test_a_refused_change_keeps_the_formula(world):
    session, ids = world
    template = adf(session, ids)
    with pytest.raises(ValidationError):
        update_event_frame_attribute_template(
            session, template.id, calculation="Gravity * SG"
        )
    session.refresh(template)
    assert template.calculation == ADF


def test_only_a_calculated_attribute_has_a_formula_to_change(world):
    session, ids = world
    with pytest.raises(ValidationError) as refused:
        update_event_frame_attribute_template(
            session, ids["Gravity"], calculation="SG * 1"
        )
    assert "fixed when it is created" in str(refused.value)


def test_a_calculated_attribute_takes_no_default_or_requirement_later(
    world,
):
    session, ids = world
    template = adf(session, ids)
    with pytest.raises(ValidationError):
        update_event_frame_attribute_template(
            session, template.id, default_start_value=0.0
        )
    extract = create_event_frame_attribute_template(
        session, ids["fermentation"], "Extract", is_property=True,
        calculation="Batch_size * OE",
    )
    with pytest.raises(ValidationError):
        update_event_frame_attribute_template(
            session, extract.id, is_required=True
        )


def test_renaming_an_input_keeps_the_formula_working(world):
    session, ids = world
    template = adf(session, ids)
    update_event_frame_attribute_template(
        session, ids["Gravity"], name="Apparent extract"
    )
    names = {row.variable: row.input_template.name
             for row in template.calculation_inputs}
    assert names == {"Gravity": "Apparent extract", "OE": "OE"}
    assert template.calculation == ADF


def test_an_input_cannot_be_deleted_while_a_formula_uses_it(world):
    session, ids = world
    template = adf(session, ids)
    with pytest.raises(ValidationError) as refused:
        delete_event_frame_attribute_template(session, ids["OE"])
    assert "while ADF is calculated from it" in str(refused.value)
    # the calculation goes with its bindings, and then the input can too
    delete_event_frame_attribute_template(session, template.id)
    assert session.scalars(select(CalculationInput)).all() == []
    delete_event_frame_attribute_template(session, ids["OE"])


def test_deleting_the_batch_type_takes_formulas_and_inputs_together(world):
    session, ids = world
    adf(session, ids)
    delete_event_frame_template(session, ids["fermentation"])
    assert session.scalars(select(CalculationInput)).all() == []
    assert list_event_frame_attribute_templates(
        session, ids["fermentation"]
    ) == []
