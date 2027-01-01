"""Tests for the measurement view service."""

import pytest
from sqlalchemy import func, select

from brewerypi.models import MeasurementView, MeasurementViewItem
from brewerypi.services import (
    ConflictError,
    NotFoundError,
    ValidationError,
    create_event_frame_attribute_template,
    create_measurement_view,
    delete_event_frame_attribute_template,
    delete_event_frame_template,
    delete_measurement_view,
    get_measurement_view,
    list_measurement_views,
    update_measurement_view,
    view_measurements,
)


@pytest.fixture
def ctx(flow_ctx):
    """Fermentation with three measurements and a property; Conditioning
    with one measurement."""
    session, ids = flow_ctx
    for key, batch_type, name, is_property in [
        ("gravity", "ferm_t", "Gravity", False),
        ("upper", "ferm_t", "Upper temperature", False),
        ("ph", "ferm_t", "pH", False),
        ("og", "ferm_t", "OG", True),
        ("co2", "cond_t", "CO2", False),
    ]:
        ids[key] = create_event_frame_attribute_template(
            session, ids[batch_type], name, is_property=is_property
        ).id
    return session, ids


def _daily(session, ids, **changes):
    values = {
        "name": "Daily checks",
        "measurement_ids": [ids["upper"], ids["gravity"]],
        **changes,
    }
    return create_measurement_view(session, ids["ferm_t"], **values)


def _names(view):
    return [t.name for t in view_measurements(view)]


def test_create_lists_its_measurements_by_name(ctx):
    session, ids = ctx
    view = _daily(session, ids, name="  Daily checks ")
    assert view.name == "Daily checks"
    assert view.is_default is False
    assert _names(view) == ["Gravity", "Upper temperature"]
    assert list_measurement_views(session, ids["ferm_t"]) == [view]
    assert list_measurement_views(session, ids["cond_t"]) == []


@pytest.mark.parametrize("name", ["", "  ", "All", "all ", "x" * 46])
def test_bad_names_are_refused(ctx, name):
    session, ids = ctx
    with pytest.raises(ValidationError):
        _daily(session, ids, name=name)


def test_a_name_is_used_once_per_batch_type(ctx):
    session, ids = ctx
    view = _daily(session, ids)
    with pytest.raises(ConflictError):
        _daily(session, ids, name="daily CHECKS")
    create_measurement_view(
        session, ids["cond_t"], "Daily checks", [ids["co2"]]
    )
    # changing the capitals of its own name is not a clash
    update_measurement_view(session, view.id, name="Daily Checks")
    assert view.name == "Daily Checks"


@pytest.mark.parametrize("chosen", [[], ["og"], ["co2"], ["gravity", None]])
def test_only_the_batch_types_own_measurements(ctx, chosen):
    session, ids = ctx
    with pytest.raises(ValidationError):
        _daily(session, ids, measurement_ids=[ids.get(k, 999) for k in chosen])
    assert list_measurement_views(session) == []


def test_one_default_per_batch_type(ctx):
    session, ids = ctx
    daily = _daily(session, ids, is_default=True)
    other = create_measurement_view(
        session, ids["cond_t"], "Carbonation", [ids["co2"]], is_default=True
    )
    # Both orders: the newer view takes the default, then the older.
    lab = _daily(session, ids, name="Lab", is_default=True)
    assert (daily.is_default, lab.is_default) == (False, True)
    update_measurement_view(session, daily.id, is_default=True)
    assert (daily.is_default, lab.is_default) == (True, False)
    assert other.is_default is True
    update_measurement_view(session, daily.id, name="Rounds")
    assert daily.is_default is True  # left alone
    update_measurement_view(session, daily.id, is_default=False)
    assert not any(
        v.is_default for v in list_measurement_views(session, ids["ferm_t"])
    )


def test_update_replaces_the_measurements(ctx):
    session, ids = ctx
    view = _daily(session, ids)
    update_measurement_view(
        session, view.id, measurement_ids=[ids["ph"], ids["gravity"]]
    )
    assert _names(view) == ["Gravity", "pH"]
    with pytest.raises(ValidationError):
        update_measurement_view(
            session, view.id, name="Changed", measurement_ids=[]
        )
    assert view.name == "Daily checks"  # refused whole


def test_deleting_a_view_keeps_the_measurements(ctx):
    session, ids = ctx
    view = _daily(session, ids)
    delete_measurement_view(session, view.id)
    with pytest.raises(NotFoundError):
        get_measurement_view(session, view.id)
    assert _daily(session, ids).id  # its measurements are still there


def test_a_deleted_measurement_leaves_its_views(ctx):
    session, ids = ctx
    view = _daily(session, ids)
    delete_event_frame_attribute_template(session, ids["gravity"])
    session.expire_all()
    assert _names(view) == ["Upper temperature"]


def test_a_deleted_batch_type_takes_its_views(ctx):
    session, ids = ctx
    create_measurement_view(
        session, ids["can_t"], "Line",
        [create_event_frame_attribute_template(
            session, ids["can_t"], "Speed"
        ).id],
    )
    delete_event_frame_template(session, ids["can_t"])
    for model in (MeasurementView, MeasurementViewItem):
        assert session.scalar(select(func.count()).select_from(model)) == 0
