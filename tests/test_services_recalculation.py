"""Tests for the calculation engine: calculated values follow their inputs.

The ``world`` fixture comes from the calculations' tests: an exclusive
Fermenter with FV1 (tags in the Cellar), and a Fermentation holding OE
(property, °P), Gravity (°P) and Batch size (property, bbl), among others.
ADF is ``(OE - Gravity) / OE * 100``.
"""

# The world fixture is imported from the calculations' tests, and a test
# taking it as an argument shadows the import by design.
# ruff: noqa: F811

from datetime import datetime

from sqlalchemy import select

from brewerypi.models import EventFrameProperty, Tag, TagValue
from brewerypi.services import (
    close_event_frame,
    create_element,
    create_event_frame,
    create_event_frame_attribute_template,
    delete_element,
    delete_event_frame,
    delete_event_frame_attribute_template,
    delete_tag_value,
    event_frame_property_values,
    list_event_frame_attributes,
    record_tag_value,
    reopen_event_frame,
    update_event_frame,
    update_event_frame_attribute_template,
    update_event_frame_property,
    update_tag_value,
)
from tests.test_services_calculations import adf, world  # noqa: F401


def at(day, hour=8):
    return datetime(2026, 12, day, hour)


def tag_of(session, ids, name, element="fv1"):
    """The id of the tag behind one of FV1's batch measurements."""
    return next(
        w.tag_id
        for w in list_event_frame_attributes(
            session, element_id=ids[element]
        )
        if w.event_frame_attribute_template.name == name
    )


def series(session, ids, name="ADF", element="fv1"):
    """A measurement's readings on FV1 as [(time, value)], oldest first."""
    return [
        (r.observed_at, round(r.value, 6))
        for r in session.scalars(
            select(TagValue)
            .where(TagValue.tag_id == tag_of(session, ids, name, element))
            .order_by(TagValue.observed_at)
        )
    ]


def gravity(session, ids, when, value, element="fv1"):
    return record_tag_value(
        session, tag_of(session, ids, "Gravity", element), when, value
    )


def ferment(session, ids, name="FV1 #1", start=at(1), oe=12.0, **kwargs):
    return create_event_frame(
        session,
        ids["fv1"],
        ids["fermentation"],
        name,
        started_at=start,
        properties={"OE": oe} if oe is not None else None,
        **kwargs,
    )


# -- a calculated measurement follows its measurement ------------------------


def test_each_gravity_reading_gives_an_adf_point_at_its_time(world):
    session, ids = world
    adf(session, ids)
    ferment(session, ids)
    gravity(session, ids, at(2), 6.0)
    gravity(session, ids, at(5), 2.4)
    assert series(session, ids) == [(at(2), 50.0), (at(5), 80.0)]


def test_a_calculated_point_has_no_author(world):
    session, ids = world
    adf(session, ids)
    ferment(session, ids)
    record_tag_value(
        session, tag_of(session, ids, "Gravity"), at(2), 6.0,
        recorded_by_id=None,
    )
    point = session.scalars(
        select(TagValue).where(
            TagValue.tag_id == tag_of(session, ids, "ADF")
        )
    ).one()
    assert (point.recorded_by_id, point.updated_by_id) == (None, None)


def test_readings_outside_the_batch_give_nothing(world):
    session, ids = world
    adf(session, ids)
    frame = ferment(session, ids, start=at(2))
    close_event_frame(session, frame.id, ended_at=at(6))
    gravity(session, ids, at(1), 12.0)  # before it started
    gravity(session, ids, at(9), 2.0)  # after it ended
    assert series(session, ids) == []


def test_both_ends_of_the_window_count(world):
    session, ids = world
    adf(session, ids)
    frame = ferment(session, ids, start=at(2))
    close_event_frame(session, frame.id, ended_at=at(6))
    gravity(session, ids, at(2), 12.0)
    gravity(session, ids, at(6), 3.0)
    assert series(session, ids) == [(at(2), 0.0), (at(6), 75.0)]


def test_correcting_a_reading_replaces_its_point(world):
    session, ids = world
    adf(session, ids)
    ferment(session, ids)
    reading = gravity(session, ids, at(2), 6.0)
    update_tag_value(session, reading.id, value=3.0)
    assert series(session, ids) == [(at(2), 75.0)]
    update_tag_value(session, reading.id, observed_at=at(3).isoformat())
    assert series(session, ids) == [(at(3), 75.0)]


def test_moving_a_reading_out_of_the_batch_removes_its_point(world):
    session, ids = world
    adf(session, ids)
    frame = ferment(session, ids, start=at(2))
    close_event_frame(session, frame.id, ended_at=at(6))
    reading = gravity(session, ids, at(3), 6.0)
    update_tag_value(session, reading.id, observed_at=at(8).isoformat())
    assert series(session, ids) == []


def test_moving_a_reading_from_one_batch_into_the_next(world):
    session, ids = world
    adf(session, ids)
    first = ferment(session, ids, start=at(1))
    close_event_frame(session, first.id, ended_at=at(4))
    ferment(session, ids, "FV1 #2", start=at(5), oe=16.0)
    reading = gravity(session, ids, at(3), 6.0)
    assert series(session, ids) == [(at(3), 50.0)]
    update_tag_value(session, reading.id, observed_at=at(6).isoformat())
    assert series(session, ids) == [(at(6), 62.5)]


def test_deleting_a_reading_removes_its_point(world):
    session, ids = world
    adf(session, ids)
    ferment(session, ids)
    reading = gravity(session, ids, at(2), 6.0)
    gravity(session, ids, at(3), 3.0)
    delete_tag_value(session, reading.id)
    assert series(session, ids) == [(at(3), 75.0)]


def test_one_batch_never_touches_another(world):
    session, ids = world
    adf(session, ids)
    first = ferment(session, ids, start=at(1))
    gravity(session, ids, at(2), 6.0)
    close_event_frame(session, first.id, ended_at=at(4))
    ferment(session, ids, "FV1 #2", start=at(5), oe=16.0)
    gravity(session, ids, at(6), 4.0)
    assert series(session, ids) == [(at(2), 50.0), (at(6), 75.0)]


# -- a property input -------------------------------------------------------


def test_no_oe_means_no_adf_until_it_is_set(world):
    session, ids = world
    adf(session, ids)
    frame = ferment(session, ids, oe=None)
    gravity(session, ids, at(2), 6.0)
    assert series(session, ids) == []
    update_event_frame_property(session, frame.id, "OE", 12.0)
    assert series(session, ids) == [(at(2), 50.0)]


def test_changing_oe_rewrites_the_series_and_clearing_it_removes_it(world):
    session, ids = world
    adf(session, ids)
    frame = ferment(session, ids)
    gravity(session, ids, at(2), 6.0)
    gravity(session, ids, at(3), 3.0)
    update_event_frame_property(session, frame.id, "OE", 15.0)
    assert series(session, ids) == [(at(2), 60.0), (at(3), 80.0)]
    update_event_frame_property(session, frame.id, "OE", None)
    assert series(session, ids) == []


def test_an_oe_of_zero_gives_no_adf(world):
    session, ids = world
    adf(session, ids)
    ferment(session, ids, oe=0.0)
    gravity(session, ids, at(2), 6.0)
    assert series(session, ids) == []


def test_gravity_above_oe_is_written_as_it_comes_out(world):
    session, ids = world
    adf(session, ids)
    ferment(session, ids)
    gravity(session, ids, at(2), 13.2)
    assert series(session, ids) == [(at(2), -10.0)]


# -- the batch's window -----------------------------------------------------


def test_closing_a_batch_drops_points_past_its_end(world):
    session, ids = world
    adf(session, ids)
    frame = ferment(session, ids)
    gravity(session, ids, at(2), 6.0)
    gravity(session, ids, at(5), 3.0)
    close_event_frame(session, frame.id, ended_at=at(4))
    assert series(session, ids) == [(at(2), 50.0)]


def test_reopening_a_batch_brings_them_back(world):
    session, ids = world
    adf(session, ids)
    frame = ferment(session, ids)
    gravity(session, ids, at(2), 6.0)
    gravity(session, ids, at(5), 3.0)
    close_event_frame(session, frame.id, ended_at=at(4))
    reopen_event_frame(session, frame.id)
    assert series(session, ids) == [(at(2), 50.0), (at(5), 75.0)]


def test_moving_the_start_or_end_follows_the_new_window(world):
    session, ids = world
    adf(session, ids)
    frame = ferment(session, ids)
    for day, value in ((2, 6.0), (4, 4.5), (6, 3.0)):
        gravity(session, ids, at(day), value)
    close_event_frame(session, frame.id, ended_at=at(7))
    update_event_frame(session, frame.id, started_at=at(3))
    assert series(session, ids) == [(at(4), 62.5), (at(6), 75.0)]
    update_event_frame(session, frame.id, ended_at=at(5))
    assert series(session, ids) == [(at(4), 62.5)]
    update_event_frame(session, frame.id, started_at=at(1), ended_at=None)
    assert series(session, ids) == [
        (at(2), 50.0), (at(4), 62.5), (at(6), 75.0)
    ]


def test_a_batch_started_in_the_past_picks_up_its_readings(world):
    session, ids = world
    adf(session, ids)
    gravity(session, ids, at(2), 6.0)
    ferment(session, ids, start=at(1))
    assert series(session, ids) == [(at(2), 50.0)]


def test_deleting_a_batch_takes_its_points_and_leaves_the_readings(world):
    session, ids = world
    adf(session, ids)
    first = ferment(session, ids, start=at(1))
    gravity(session, ids, at(2), 6.0)
    close_event_frame(session, first.id, ended_at=at(4))
    ferment(session, ids, "FV1 #2", start=at(5), oe=16.0)
    gravity(session, ids, at(6), 4.0)
    delete_event_frame(session, first.id)
    assert series(session, ids) == [(at(6), 75.0)]
    assert series(session, ids, "Gravity") == [(at(2), 6.0), (at(6), 4.0)]


# -- saving and changing a formula ------------------------------------------


def test_saving_a_formula_fills_in_past_batches(world):
    session, ids = world
    first = ferment(session, ids, start=at(1))
    gravity(session, ids, at(2), 6.0)
    close_event_frame(session, first.id, ended_at=at(4))
    ferment(session, ids, "FV1 #2", start=at(5), oe=16.0)
    gravity(session, ids, at(6), 4.0)
    adf(session, ids)
    assert series(session, ids) == [(at(2), 50.0), (at(6), 75.0)]


def test_changing_a_formula_recalculates_all_of_history(world):
    session, ids = world
    template = adf(session, ids)
    first = ferment(session, ids, start=at(1))
    gravity(session, ids, at(2), 6.0)
    close_event_frame(session, first.id, ended_at=at(4))
    ferment(session, ids, "FV1 #2", start=at(5), oe=16.0)
    gravity(session, ids, at(6), 4.0)
    update_event_frame_attribute_template(
        session, template.id, calculation="(OE - Gravity) / OE"
    )
    assert series(session, ids) == [(at(2), 0.5), (at(6), 0.75)]


def test_new_equipment_is_filled_in_once_its_tags_exist(world):
    session, ids = world
    adf(session, ids)
    fv2 = create_element(session, ids["fermenter"], "FV2")
    frame = create_event_frame(
        session, fv2.id, ids["fermentation"], "FV2 #1",
        started_at=at(1), properties={"OE": 12.0},
    )
    assert frame.id
    # no tag area: nothing to record on and nothing to write
    assert list_event_frame_attributes(session, element_id=fv2.id) == []
    from brewerypi.services import update_element

    update_element(session, fv2.id, tag_area_id=ids["area"])
    ids["fv2"] = fv2.id
    gravity(session, ids, at(2), 6.0, element="fv2")
    assert series(session, ids, element="fv2") == [(at(2), 50.0)]


# -- removing a calculated measurement ---------------------------------------


def test_deleting_the_equipment_takes_the_calculated_tag(world):
    session, ids = world
    adf(session, ids)
    ferment(session, ids)
    gravity(session, ids, at(2), 6.0)
    adf_tag = tag_of(session, ids, "ADF")
    gravity_tag = tag_of(session, ids, "Gravity")
    delete_element(session, ids["fv1"])
    assert session.get(Tag, adf_tag) is None
    # the hand-entered reading stays: a historian keeps what was measured
    assert session.get(Tag, gravity_tag) is not None


def test_deleting_a_calculated_measurement_takes_its_tag(world):
    session, ids = world
    template = adf(session, ids)
    ferment(session, ids)
    gravity(session, ids, at(2), 6.0)
    adf_tag = tag_of(session, ids, "ADF")
    delete_event_frame_attribute_template(session, template.id)
    assert session.get(Tag, adf_tag) is None
    assert session.scalar(
        select(TagValue.id).where(TagValue.tag_id == adf_tag)
    ) is None


# -- a calculated property ---------------------------------------------------


def extract(session, ids):
    return create_event_frame_attribute_template(
        session, ids["fermentation"], "Extract", is_property=True,
        calculation="Batch_size * OE",
    )


def test_a_calculated_property_follows_its_inputs(world):
    session, ids = world
    extract(session, ids)
    frame = create_event_frame(
        session, ids["fv1"], ids["fermentation"], "FV1 #1",
        started_at=at(1), properties={"OE": 12.0, "Batch size": 30.0},
    )
    assert event_frame_property_values(session, frame.id)["Extract"] == 360
    update_event_frame_property(session, frame.id, "OE", 15.0)
    assert event_frame_property_values(session, frame.id)["Extract"] == 450
    update_event_frame_property(session, frame.id, "Batch size", None)
    assert "Extract" not in event_frame_property_values(session, frame.id)


def test_a_calculated_property_is_filled_in_for_past_batches(world):
    session, ids = world
    frame = create_event_frame(
        session, ids["fv1"], ids["fermentation"], "FV1 #1",
        started_at=at(1), properties={"OE": 12.0, "Batch size": 30.0},
    )
    close_event_frame(session, frame.id, ended_at=at(4))
    extract(session, ids)
    row = session.scalars(
        select(EventFrameProperty).where(
            EventFrameProperty.event_frame_id == frame.id,
            EventFrameProperty.value == 360,
        )
    ).one()
    assert row.recorded_by_id is None

