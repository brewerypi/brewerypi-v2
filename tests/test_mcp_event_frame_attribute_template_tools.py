"""Tests for the event frame attribute template admin tools."""

import asyncio

import pytest
from fastmcp import Client, FastMCP
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from brewerypi import mcp_server
from brewerypi.database import Base
from brewerypi.models import Enterprise, Lookup, LookupValue, Site
from brewerypi.services import (
    create_element_template,
    create_event_frame_template,
    create_measurement_unit,
)


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    """A Fermentation event frame template + an FV Status lookup and unit."""
    engine = create_engine(f"sqlite:///{tmp_path / 'efat.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        ent = Enterprise(abbreviation="E", name="Ent")
        session.add(ent)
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
        session.add_all([ready, empty])
        unit = create_measurement_unit(session, ent.id, "P", "Plato")
        session.commit()
        ids = {
            "ef": ef.id, "status": status.id,
            "ready": ready.id, "empty": empty.id, "unit": unit.id,
        }
    monkeypatch.setattr(mcp_server, "_Session", sessionmaker(engine))
    return ids


def test_create_lookup_typed_with_defaults(seeded):
    at = mcp_server.create_event_frame_attribute_template(
        seeded["ef"], "Status", lookup_id=seeded["status"],
        default_start_lookup_value_id=seeded["ready"],
        default_end_lookup_value_id=seeded["empty"],
    )
    assert at["default_start_lookup_value_id"] == seeded["ready"]
    assert at["default_end_lookup_value_id"] == seeded["empty"]


def test_create_numeric_with_defaults(seeded):
    at = mcp_server.create_event_frame_attribute_template(
        seeded["ef"], "Gravity", measurement_unit_id=seeded["unit"],
        default_start_value=12.5, default_end_value=2.5,
    )
    assert at["default_start_value"] == 12.5


def test_create_crossed_defaults_error(seeded):
    result = mcp_server.create_event_frame_attribute_template(
        seeded["ef"], "Gravity", measurement_unit_id=seeded["unit"],
        default_start_lookup_value_id=seeded["ready"],
    )
    assert "error" in result


def test_update_default(seeded):
    at = mcp_server.create_event_frame_attribute_template(
        seeded["ef"], "Gravity", measurement_unit_id=seeded["unit"],
        default_start_value=12.5,
    )
    updated = mcp_server.update_event_frame_attribute_template(
        at["id"], default_start_value=13.0
    )
    assert updated["default_start_value"] == 13.0


def test_delete_requires_confirm(seeded):
    at = mcp_server.create_event_frame_attribute_template(
        seeded["ef"], "Gravity"
    )
    preview = mcp_server.delete_event_frame_attribute_template(at["id"])
    assert preview.get("confirm_required") is True
    done = mcp_server.delete_event_frame_attribute_template(
        at["id"], confirm=True
    )
    assert done == {"deleted": at["id"]}


def test_all_on_admin_tier():
    async def names(server):
        async with Client(server) as c:
            return {t.name for t in await c.list_tools()}

    admin_only = FastMCP("t")
    mcp_server._register_config_tools(admin_only)
    config = asyncio.run(names(admin_only))
    assert {
        "list_event_frame_attribute_templates",
        "create_event_frame_attribute_template",
        "update_event_frame_attribute_template",
        "delete_event_frame_attribute_template",
    } <= config
    # not on the operator (default) tier
    operator = asyncio.run(names(mcp_server.mcp))
    assert not (
        {
            "create_event_frame_attribute_template",
            "delete_event_frame_attribute_template",
        }
        & operator
    )


# -- calculated attributes ---------------------------------------------------

def _oe_and_gravity(seeded):
    oe = mcp_server.create_event_frame_attribute_template(
        seeded["ef"], "OE", measurement_unit_id=seeded["unit"],
        is_property=True,
    )
    gravity = mcp_server.create_event_frame_attribute_template(
        seeded["ef"], "Gravity", measurement_unit_id=seeded["unit"]
    )
    return oe, gravity


def test_an_admin_defines_adf_and_sees_its_bindings(seeded):
    oe, gravity = _oe_and_gravity(seeded)
    adf = mcp_server.create_event_frame_attribute_template(
        seeded["ef"], "ADF", calculation="(OE - Gravity) / OE * 100"
    )
    assert adf["is_calculated"] is True
    assert adf["calculation"] == "(OE - Gravity) / OE * 100"
    assert adf["inputs"] == [
        {"variable": "Gravity", "attribute_template_id": gravity["id"],
         "name": "Gravity"},
        {"variable": "OE", "attribute_template_id": oe["id"], "name": "OE"},
    ]
    # an ordinary attribute says it is not calculated
    assert (oe["is_calculated"], oe["calculation"], oe["inputs"]) == (
        False, None, []
    )


def test_a_refused_formula_comes_back_as_an_error(seeded):
    _oe_and_gravity(seeded)
    result = mcp_server.create_event_frame_attribute_template(
        seeded["ef"], "ADF", calculation="(OE - FG) / OE * 100"
    )
    assert "FG in the formula names no attribute" in result["error"]


def test_an_admin_changes_a_formula_and_its_inputs(seeded):
    _oe_and_gravity(seeded)
    adf = mcp_server.create_event_frame_attribute_template(
        seeded["ef"], "ADF", calculation="(OE - Gravity) / OE * 100"
    )
    changed = mcp_server.update_event_frame_attribute_template(
        adf["id"],
        calculation="(oe - ae) / oe * 100",
        inputs={"oe": "OE", "ae": "Gravity"},
    )
    assert changed["calculation"] == "(oe - ae) / oe * 100"
    assert [i["variable"] for i in changed["inputs"]] == ["ae", "oe"]


def test_a_batch_type_keeps_calculated_properties_apart(seeded):
    _oe_and_gravity(seeded)
    mcp_server.create_event_frame_attribute_template(
        seeded["ef"], "Batch size", is_property=True
    )
    mcp_server.create_event_frame_attribute_template(
        seeded["ef"], "Extract", is_property=True,
        calculation="Batch_size * OE",
    )
    batch_type = mcp_server.get_event_frame_template(seeded["ef"])
    assert [p["name"] for p in batch_type["properties"]] == \
        ["Batch size", "OE"]
    assert batch_type["calculated_properties"] == [
        {
            "name": "Extract",
            "calculation": "Batch_size * OE",
            "decimal_places": None,
        }
    ]


def test_adf_is_worked_out_from_a_reading_and_goes_when_deleted(seeded):
    from brewerypi.models import Area
    from brewerypi.services import create_element, get_event_frame_template

    _oe_and_gravity(seeded)
    adf = mcp_server.create_event_frame_attribute_template(
        seeded["ef"], "ADF", calculation="(OE - Gravity) / OE * 100"
    )
    with mcp_server._Session() as session:
        batch_type = get_event_frame_template(session, seeded["ef"])
        site_id = batch_type.element_template.site_id
        area = Area(abbreviation="C", name="Cellar", site_id=site_id)
        session.add(area)
        session.flush()
        fv1 = create_element(
            session, batch_type.element_template_id, "FV1",
            tag_area_id=area.id,
        ).id
        session.commit()
    tags = {
        w["name"]: w["tag_id"]
        for w in mcp_server.list_event_frame_attributes(element_id=fv1)
    }
    batch = mcp_server.create_event_frame(
        fv1, seeded["ef"], "FV1 #1", started_at="2026-12-01T08:00:00",
        properties={"OE": 12.0},
    )
    mcp_server.record_tag_value(
        tags["Gravity"], 6.0, observed_at="2026-12-02T08:00:00"
    )
    readings = mcp_server.get_tag_values(tags["ADF"])["readings"]
    assert [(r["observed_at"][:19], r["value"]) for r in readings] == [
        ("2026-12-02T08:00:00", 50.0)
    ]
    assert mcp_server.get_tag_values(tags["ADF"])["decimal_places"] is None
    mcp_server.update_event_frame_attribute_template(
        adf["id"], decimal_places=1
    )
    assert mcp_server.get_tag_values(tags["ADF"])["decimal_places"] == 1
    assert mcp_server.get_tag_values(tags["Gravity"])["decimal_places"] \
        is None
    preview = mcp_server.delete_event_frame_attribute_template(adf["id"])
    assert "and its 1 worked-out value(s)" in preview["message"]
    batch_preview = mcp_server.delete_event_frame(batch["id"])
    assert "except the values calculated for it (ADF)" in (
        batch_preview["message"]
    )


def test_decimal_places_are_set_changed_and_cleared(seeded):
    _oe_and_gravity(seeded)
    made = mcp_server.create_event_frame_attribute_template(
        seeded["ef"], "Twice OE", is_property=True, calculation="OE * 2",
        decimal_places=2,
    )
    assert made["decimal_places"] == 2
    batch_type = mcp_server.get_event_frame_template(seeded["ef"])
    assert batch_type["calculated_properties"][0]["decimal_places"] == 2
    both = mcp_server.update_event_frame_attribute_template(
        made["id"], decimal_places=1, clear_decimal_places=True
    )
    assert both == {
        "error": "give decimal_places or clear_decimal_places, not both"
    }
    changed = mcp_server.update_event_frame_attribute_template(
        made["id"], decimal_places=1
    )
    assert changed["decimal_places"] == 1
    kept = mcp_server.update_event_frame_attribute_template(
        made["id"], description="for the brewers"
    )
    assert kept["decimal_places"] == 1
    cleared = mcp_server.update_event_frame_attribute_template(
        made["id"], clear_decimal_places=True
    )
    assert cleared["decimal_places"] is None


def test_decimal_places_are_refused_on_a_hand_entered_one(seeded):
    refused = mcp_server.create_event_frame_attribute_template(
        seeded["ef"], "Gravity", measurement_unit_id=seeded["unit"],
        decimal_places=1,
    )
    assert refused == {
        "error": "Gravity isn't calculated, so it shows as entered; only a "
        "calculated value takes decimal places"
    }
