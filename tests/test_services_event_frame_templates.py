"""Tests for the event frame template service functions."""

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from brewerypi.database import Base
from brewerypi.models import Enterprise, Site
from brewerypi.services import (
    ConflictError,
    NotFoundError,
    ValidationError,
    allowed_flow_templates,
    create_element_template,
    create_event_frame_template,
    delete_event_frame_template,
    get_event_frame_template,
    list_event_frame_templates,
    required_flow_ends,
    update_event_frame_template,
)


@pytest.fixture
def ctx():
    """A Brewhouse element template with a Mash Mixer child; a standalone
    Fermenter template. Yields (session, ids)."""
    engine = create_engine("sqlite:///:memory:")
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
        bh = create_element_template(session, site.id, "Brewhouse")
        mm = create_element_template(
            session, site.id, "Mash Mixer", parent_id=bh.id
        )
        ferm = create_element_template(session, site.id, "Fermenter")
        yield session, {"bh": bh.id, "mm": mm.id, "ferm": ferm.id}


def test_create_top_level(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    assert brew.id is not None
    assert brew.parent_id is None
    assert brew.step_order == 1


def test_create_nested_follows_a1(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    mashing = create_event_frame_template(
        session, ids["mm"], "Mashing", step_order=1, parent_id=brew.id
    )
    assert mashing.parent_id == brew.id


def test_a1_violation_rejected(ctx):
    session, ids = ctx
    # Brew is on Brewhouse; a child whose element template is the Fermenter
    # (not a child of Brewhouse) violates the mirror
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    with pytest.raises(ValidationError):
        create_event_frame_template(
            session, ids["ferm"], "Bogus", step_order=1, parent_id=brew.id
        )


def test_top_level_on_any_element_template(ctx):
    session, ids = ctx
    # a top-level event frame template may sit on a non-top-level element
    # template (Fermentation directly on the Fermenter)
    ferm_ef = create_event_frame_template(
        session, ids["ferm"], "Fermentation"
    )
    assert ferm_ef.parent_id is None


def test_create_unknown_parent(ctx):
    session, ids = ctx
    with pytest.raises(NotFoundError):
        create_event_frame_template(
            session, ids["mm"], "Mashing", step_order=1, parent_id=9999
        )


def test_duplicate_name_per_element_template(ctx):
    session, ids = ctx
    create_event_frame_template(session, ids["bh"], "Brew")
    with pytest.raises(ConflictError):
        create_event_frame_template(session, ids["bh"], "Brew")


def test_same_name_on_different_element_templates_ok(ctx):
    session, ids = ctx
    create_event_frame_template(session, ids["bh"], "Cleaning")
    # a different element template may reuse the name
    create_event_frame_template(session, ids["ferm"], "Cleaning")


def test_update_rename_and_reparent(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    mashing = create_event_frame_template(session, ids["mm"], "Mashing")
    assert mashing.parent_id is None
    update_event_frame_template(session, mashing.id, parent_id=brew.id)
    assert get_event_frame_template(session, mashing.id).parent_id == \
        brew.id
    update_event_frame_template(session, mashing.id, name="Mash In")
    assert get_event_frame_template(session, mashing.id).name == "Mash In"


def test_update_make_top_level(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    mashing = create_event_frame_template(
        session, ids["mm"], "Mashing", step_order=2, parent_id=brew.id
    )
    update_event_frame_template(session, mashing.id, parent_id=None)
    promoted = get_event_frame_template(session, mashing.id)
    assert promoted.parent_id is None
    # promoting resets the order: a process-level template is step 1
    assert promoted.step_order == 1


def test_update_reparent_a1_violation(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    ferm_ef = create_event_frame_template(session, ids["ferm"], "Ferm")
    # Fermenter isn't a child of Brewhouse -> can't nest under Brew
    with pytest.raises(ValidationError):
        update_event_frame_template(
            session, ferm_ef.id, parent_id=brew.id
        )


def test_delete_leaf(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    delete_event_frame_template(session, brew.id)
    with pytest.raises(NotFoundError):
        get_event_frame_template(session, brew.id)


def test_delete_refused_with_children(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    create_event_frame_template(
        session, ids["mm"], "Mashing", step_order=1, parent_id=brew.id
    )
    with pytest.raises(ValidationError):
        delete_event_frame_template(session, brew.id)


def test_list_filters(ctx):
    session, ids = ctx
    create_event_frame_template(session, ids["bh"], "Brew")
    create_event_frame_template(session, ids["bh"], "Cleaning")
    rows = list_event_frame_templates(
        session, element_template_id=ids["bh"]
    )
    assert {r.name for r in rows} == {"Brew", "Cleaning"}


def test_nesting_requires_a_step_order(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    with pytest.raises(ValidationError):
        create_event_frame_template(
            session, ids["mm"], "Mashing", parent_id=brew.id
        )


def test_top_level_step_order_must_be_one(ctx):
    session, ids = ctx
    with pytest.raises(ValidationError):
        create_event_frame_template(
            session, ids["bh"], "Brew", step_order=2
        )


def test_step_order_below_one_refused(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    with pytest.raises(ValidationError):
        create_event_frame_template(
            session, ids["mm"], "Mashing", step_order=0, parent_id=brew.id
        )


def test_duplicate_step_order_under_one_parent_refused(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    create_event_frame_template(
        session, ids["mm"], "Mashing", step_order=1, parent_id=brew.id
    )
    with pytest.raises(ConflictError):
        create_event_frame_template(
            session, ids["mm"], "Lautering", step_order=1, parent_id=brew.id
        )


def test_same_step_order_under_different_parents_ok(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    cip = create_event_frame_template(session, ids["bh"], "CIP")
    create_event_frame_template(
        session, ids["mm"], "Mashing", step_order=1, parent_id=brew.id
    )
    # step 1 of the CIP is a different slot from step 1 of the Brew
    rinse = create_event_frame_template(
        session, ids["mm"], "Rinse", step_order=1, parent_id=cip.id
    )
    assert rinse.step_order == 1


def test_top_level_templates_all_hold_step_one(ctx):
    session, ids = ctx
    # two processes on the same equipment: neither is a step inside the
    # other, so both are 1 and there is nothing to collide
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    cip = create_event_frame_template(session, ids["bh"], "CIP")
    assert (brew.step_order, cip.step_order) == (1, 1)


def test_update_step_order(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    mashing = create_event_frame_template(
        session, ids["mm"], "Mashing", step_order=1, parent_id=brew.id
    )
    create_event_frame_template(
        session, ids["mm"], "Lautering", step_order=2, parent_id=brew.id
    )
    with pytest.raises(ConflictError):
        update_event_frame_template(session, mashing.id, step_order=2)
    update_event_frame_template(session, mashing.id, step_order=3)
    assert get_event_frame_template(session, mashing.id).step_order == 3


def test_update_keeps_step_order_when_renaming(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    mashing = create_event_frame_template(
        session, ids["mm"], "Mashing", step_order=2, parent_id=brew.id
    )
    update_event_frame_template(session, mashing.id, name="Mash In")
    assert get_event_frame_template(session, mashing.id).step_order == 2


def test_reparent_into_a_taken_step_refused(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    cip = create_event_frame_template(session, ids["bh"], "CIP")
    create_event_frame_template(
        session, ids["mm"], "Mashing", step_order=1, parent_id=brew.id
    )
    rinse = create_event_frame_template(
        session, ids["mm"], "Rinse", step_order=1, parent_id=cip.id
    )
    # moving Rinse under Brew would put it in Mashing's slot
    with pytest.raises(ConflictError):
        update_event_frame_template(session, rinse.id, parent_id=brew.id)
    # ...unless it is given a free one
    update_event_frame_template(
        session, rinse.id, parent_id=brew.id, step_order=2
    )
    moved = get_event_frame_template(session, rinse.id)
    assert (moved.parent_id, moved.step_order) == (brew.id, 2)


def test_list_children_in_step_order(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    create_event_frame_template(
        session, ids["mm"], "Mashing", step_order=1, parent_id=brew.id
    )
    create_event_frame_template(
        session, ids["mm"], "Boil", step_order=3, parent_id=brew.id
    )
    create_event_frame_template(
        session, ids["mm"], "Lautering", step_order=2, parent_id=brew.id
    )
    rows = list_event_frame_templates(session, parent_id=brew.id)
    # process order, not alphabetical
    assert [r.name for r in rows] == ["Mashing", "Lautering", "Boil"]


def test_a_step_can_name_the_end_its_parent_is(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    mashing = create_event_frame_template(
        session, ids["mm"], "Mashing", step_order=1, parent_id=brew.id
    )
    cooling = create_event_frame_template(
        session, ids["mm"], "Wort cooling",
        step_order=2, parent_id=brew.id, parent_flow="source",
    )
    # a step that moves nothing has no flow; one that does records which end
    assert mashing.parent_flow is None
    assert cooling.parent_flow == "source"


def test_parent_flow_must_be_a_known_end(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    with pytest.raises(ValidationError, match="parent_flow must be one of"):
        create_event_frame_template(
            session, ids["mm"], "Wort cooling",
            step_order=1, parent_id=brew.id, parent_flow="sideways",
        )


def test_top_level_template_cannot_have_a_parent_flow(ctx):
    session, ids = ctx
    with pytest.raises(ValidationError, match="top-level"):
        create_event_frame_template(
            session, ids["bh"], "Brew", parent_flow="source"
        )


def test_update_sets_and_clears_parent_flow(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    cooling = create_event_frame_template(
        session, ids["mm"], "Wort cooling", step_order=1, parent_id=brew.id
    )
    update_event_frame_template(session, cooling.id, parent_flow="source")
    assert cooling.parent_flow == "source"
    # untouched by an unrelated update
    update_event_frame_template(session, cooling.id, name="Knockout")
    assert cooling.parent_flow == "source"
    update_event_frame_template(session, cooling.id, parent_flow=None)
    assert cooling.parent_flow is None


def test_promoting_to_top_level_clears_parent_flow(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    cooling = create_event_frame_template(
        session, ids["mm"], "Wort cooling",
        step_order=1, parent_id=brew.id, parent_flow="source",
    )
    promoted = update_event_frame_template(
        session, cooling.id, parent_id=None
    )
    assert promoted.parent_flow is None
    with pytest.raises(ValidationError, match="top-level"):
        update_event_frame_template(
            session, cooling.id, parent_flow="source"
        )


# -- allowed sources and destinations ---------------------------------------

def _names(template, role):
    return [t.name for t in allowed_flow_templates(template, role)]


def test_allowed_ends_default_to_none_and_are_replaced_whole(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    ferm = create_event_frame_template(session, ids["ferm"], "Fermentation")
    move = create_event_frame_template(
        session, ids["ferm"], "Move",
        allowed_source_template_ids=[ferm.id, brew.id, ferm.id],
        allowed_destination_template_ids=[ferm.id],
    )
    assert _names(brew, "source") == _names(brew, "destination") == []
    assert _names(move, "source") == ["Brew", "Fermentation"]
    update_event_frame_template(
        session, move.id, allowed_source_template_ids=[brew.id, move.id]
    )
    session.expire_all()
    assert _names(move, "source") == ["Brew", "Move"]
    assert _names(move, "destination") == ["Fermentation"]  # left alone
    update_event_frame_template(
        session, move.id, allowed_source_template_ids=[]
    )
    session.expire_all()
    assert _names(move, "source") == []


def test_an_end_the_parent_fills_in_has_no_list(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    with pytest.raises(ValidationError, match="always the batch it runs"):
        create_event_frame_template(
            session, ids["mm"], "Wort cooling",
            step_order=1, parent_id=brew.id, parent_flow="source",
            allowed_source_template_ids=[brew.id],
        )
    cooling = create_event_frame_template(
        session, ids["mm"], "Wort cooling", step_order=1, parent_id=brew.id,
        allowed_source_template_ids=[brew.id],
        allowed_destination_template_ids=[brew.id],
    )
    update_event_frame_template(session, cooling.id, parent_flow="source")
    assert _names(cooling, "source") == []
    assert _names(cooling, "destination") == ["Brew"]


def test_allowed_ends_must_exist_at_the_same_site(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    enterprise_id = session.scalars(select(Enterprise.id)).one()
    other = Site(
        abbreviation="S2", name="Site 2",
        enterprise_id=enterprise_id, timezone="UTC",
    )
    session.add(other)
    session.flush()
    far = create_element_template(session, other.id, "Fermenter")
    far_ferm = create_event_frame_template(session, far.id, "Fermentation")
    with pytest.raises(ValidationError, match="at another site"):
        update_event_frame_template(
            session, brew.id, allowed_destination_template_ids=[far_ferm.id]
        )
    with pytest.raises(NotFoundError):
        update_event_frame_template(
            session, brew.id, allowed_destination_template_ids=[9999]
        )


def test_deleting_a_type_takes_the_rules_naming_it(ctx):
    session, ids = ctx
    ferm = create_event_frame_template(session, ids["ferm"], "Fermentation")
    brew = create_event_frame_template(
        session, ids["bh"], "Brew",
        allowed_destination_template_ids=[ferm.id],
    )
    delete_event_frame_template(session, ferm.id)
    session.expire_all()
    assert _names(brew, "destination") == []


# -- required sources and destinations --------------------------------------

def test_an_end_must_allow_something_to_be_required(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    with pytest.raises(ValidationError, match="can't be required"):
        create_event_frame_template(
            session, ids["ferm"], "Fermentation", is_source_required=True
        )
    ferm = create_event_frame_template(
        session, ids["ferm"], "Fermentation",
        allowed_source_template_ids=[brew.id], is_source_required=True,
    )
    assert required_flow_ends(ferm) == ["source"]
    with pytest.raises(ValidationError, match="can't be required"):
        update_event_frame_template(
            session, ferm.id, is_destination_required=True
        )


def test_a_required_ends_list_cant_be_emptied_alone(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    ferm = create_event_frame_template(
        session, ids["ferm"], "Fermentation",
        allowed_source_template_ids=[brew.id], is_source_required=True,
    )
    session.commit()
    with pytest.raises(ValidationError, match="can't be required"):
        update_event_frame_template(
            session, ferm.id, allowed_source_template_ids=[]
        )
    session.rollback()
    update_event_frame_template(
        session, ferm.id,
        allowed_source_template_ids=[], is_source_required=False,
    )
    assert required_flow_ends(ferm) == []


def test_an_end_the_parent_fills_in_is_never_required(ctx):
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    cooling = create_event_frame_template(
        session, ids["mm"], "Wort cooling", step_order=1, parent_id=brew.id,
        allowed_source_template_ids=[brew.id], is_source_required=True,
    )
    update_event_frame_template(session, cooling.id, parent_flow="source")
    assert cooling.is_source_required is False
    with pytest.raises(ValidationError, match="doesn't need to be required"):
        update_event_frame_template(
            session, cooling.id, is_source_required=True
        )


def test_deleting_the_last_allowed_type_stops_requiring_it(ctx):
    """Otherwise no batch of the type could ever start again."""
    session, ids = ctx
    brew = create_event_frame_template(session, ids["bh"], "Brew")
    ferm = create_event_frame_template(
        session, ids["ferm"], "Fermentation",
        allowed_source_template_ids=[brew.id], is_source_required=True,
    )
    delete_event_frame_template(session, brew.id)
    session.expire_all()
    assert required_flow_ends(ferm) == []
    update_event_frame_template(session, ferm.id, name="Ferm")
