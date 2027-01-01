"""Service-layer CRUD for measurement views.

A view is a named choice of one batch type's own measurements, such as a
Fermentation's "Daily checks", that narrows the list on a batch's page. It
is shared by everyone at the site. "All" is not a view and is never stored:
it is what a batch shows without one, so it can't be lost, renamed or go
out of date. One view per batch type may be the default; with none, "All"
is.

Callers own the transaction; these functions ``flush`` but never commit.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from brewerypi.models import (
    EventFrameAttributeTemplate,
    MeasurementView,
    MeasurementViewItem,
)
from brewerypi.services._validation import clean_str
from brewerypi.services.event_frame_templates import get_event_frame_template
from brewerypi.services.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)

#: What a batch shows without a view; no view can take the name.
ALL_MEASUREMENTS = "All"


def list_measurement_views(
    session: Session, event_frame_template_id: int | None = None
) -> list[MeasurementView]:
    """Return views by name, optionally one batch type's."""
    stmt = select(MeasurementView).order_by(
        MeasurementView.name, MeasurementView.id
    )
    if event_frame_template_id is not None:
        stmt = stmt.where(
            MeasurementView.event_frame_template_id == event_frame_template_id
        )
    return list(session.scalars(stmt).all())


def get_measurement_view(session: Session, view_id: int) -> MeasurementView:
    """Return one view, or raise NotFoundError."""
    view = session.get(MeasurementView, view_id)
    if view is None:
        raise NotFoundError(f"no measurement view with id {view_id}")
    return view


def view_measurements(
    view: MeasurementView,
) -> list[EventFrameAttributeTemplate]:
    """The measurements a view shows, by name, as a batch lists them."""
    return sorted(
        (item.event_frame_attribute_template for item in view.items),
        key=lambda t: t.name,
    )


def create_measurement_view(
    session: Session,
    event_frame_template_id: int,
    name: str,
    measurement_ids: Iterable[int],
    is_default: bool = False,
) -> MeasurementView:
    """Create a view of a batch type's measurements.

    ``measurement_ids`` are event frame attribute templates of that batch
    type, at least one and no properties. Making it the default takes the
    default from any other view of the batch type.
    """
    get_event_frame_template(session, event_frame_template_id)
    name = _clean_name(session, event_frame_template_id, name)
    chosen = _check_measurements(
        session, event_frame_template_id, measurement_ids
    )
    if is_default:
        _clear_default(session, event_frame_template_id)
    view = MeasurementView(
        event_frame_template_id=event_frame_template_id,
        name=name,
        is_default=bool(is_default),
        items=[
            MeasurementViewItem(event_frame_attribute_template=t)
            for t in chosen
        ],
    )
    session.add(view)
    session.flush()
    return view


def update_measurement_view(
    session: Session,
    view_id: int,
    name: str | None = None,
    measurement_ids: Iterable[int] | None = None,
    is_default: bool | None = None,
) -> MeasurementView:
    """Change a view; what is None stays as it is.

    ``measurement_ids`` replaces the whole list. ``is_default=False`` on
    the default view leaves the batch type opening on "All".
    """
    view = get_measurement_view(session, view_id)
    if name is not None:
        name = _clean_name(
            session, view.event_frame_template_id, name, exclude_id=view.id
        )
    chosen = (
        _check_measurements(
            session, view.event_frame_template_id, measurement_ids
        )
        if measurement_ids is not None
        else None
    )
    if name is not None:
        view.name = name
    if chosen is not None:
        wanted = {t.id for t in chosen}
        held = {i.event_frame_attribute_template_id for i in view.items}
        for item in list(view.items):
            if item.event_frame_attribute_template_id not in wanted:
                view.items.remove(item)
        view.items.extend(
            MeasurementViewItem(event_frame_attribute_template=t)
            for t in chosen
            if t.id not in held
        )
    if is_default is not None:
        if is_default and not view.is_default:
            _clear_default(session, view.event_frame_template_id)
        view.is_default = bool(is_default)
    session.flush()
    return view


def delete_measurement_view(session: Session, view_id: int) -> None:
    """Delete a view. Measurements and readings are untouched."""
    session.delete(get_measurement_view(session, view_id))
    session.flush()


def _clear_default(session: Session, event_frame_template_id: int) -> None:
    """Take the default off whichever view has it.

    Flushed on its own: the database allows one default per batch type, so
    the old one must go before the new one is written.
    """
    for view in list_measurement_views(session, event_frame_template_id):
        if view.is_default:
            view.is_default = False
    session.flush()


def _clean_name(
    session: Session,
    event_frame_template_id: int,
    name: str,
    exclude_id: int | None = None,
) -> str:
    """Names are compared ignoring case: two buttons must read apart."""
    name = clean_str(name, "name", 45)
    if name.casefold() == ALL_MEASUREMENTS.casefold():
        raise ValidationError(
            f"{ALL_MEASUREMENTS!r} is always offered and shows every "
            "measurement; give this view another name"
        )
    for view in list_measurement_views(session, event_frame_template_id):
        if view.id != exclude_id and view.name.casefold() == name.casefold():
            raise ConflictError(
                f"a view named {view.name!r} already exists on this batch "
                "type"
            )
    return name


def _check_measurements(
    session: Session, event_frame_template_id: int, ids: Iterable[int]
) -> list[EventFrameAttributeTemplate]:
    chosen = []
    for template_id in dict.fromkeys(ids):
        template = session.get(EventFrameAttributeTemplate, template_id)
        if (
            template is None
            or template.event_frame_template_id != event_frame_template_id
        ):
            raise ValidationError(
                f"no measurement with id {template_id} on this batch type; "
                "a view holds its batch type's own measurements only"
            )
        if template.is_property:
            raise ValidationError(
                f"{template.name} is a property, which is always shown; a "
                "view holds measurements only"
            )
        chosen.append(template)
    if not chosen:
        raise ValidationError("choose at least one measurement")
    return chosen
