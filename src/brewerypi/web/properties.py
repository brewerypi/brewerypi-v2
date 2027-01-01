"""A batch's properties on its pages: their boxes, and saving them.

A property is what a batch is, such as its brand. The start and edit pages
ask for them, and a batch's own page shows them above its measurements with
a box each, running or finished.

On the batch's page every press saves whatever else was typed, so it must
know which properties the person changed. A box therefore carries the value
it was shown with in a hidden ``<name>_was`` field, and only one sent back
different counts. Comparing with what the batch holds now would instead
undo a brand corrected elsewhere while the page sat open on a tablet.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from brewerypi import services
from brewerypi.identity import caller_id
from brewerypi.models import EventFrame, LookupValue, MeasurementUnit
from brewerypi.services import (
    NotFoundError,
    PermissionDeniedError,
    ServiceError,
)
from brewerypi.web.entry import refusal
from brewerypi.web.measurements import batch_properties, property_text

#: A property's form field is this followed by its attribute template's id.
PROPERTY_PREFIX = "property_"


def property_fields(
    session: Session,
    event_frame_template_id: int,
    typed: dict[int, str] | None = None,
    frame: EventFrame | None = None,
) -> list[dict]:
    """A form's property boxes: what was typed, else held, else the default.

    An option the batch holds stays offered even once it is no longer
    selectable, or the form would quietly show it blank.
    """
    held = (
        services.event_frame_property_values(session, frame.id)
        if frame is not None
        else {}
    )
    boxes = []
    for template in services.property_templates(
        session, event_frame_template_id, entered_only=True
    ):
        options = (
            services.selectable_values(session, template.lookup_id)
            if template.lookup_id is not None
            else None
        )
        if typed is not None:
            value = typed.get(template.id, "")
        elif frame is not None:
            value = (
                property_text(held[template.name])
                if template.name in held
                else ""
            )
        else:
            value = _start_default(session, template)
        if options is not None and value and value not in options:
            options = [value, *options]
        boxes.append(
            {
                "id": template.id,
                "name": template.name,
                "required": template.is_required,
                "options": options,
                "value": value,
                "unit": _unit(session, template),
            }
        )
    return boxes


def _start_default(session: Session, template) -> str:
    if template.default_start_lookup_value_id is not None:
        option = session.get(
            LookupValue, template.default_start_lookup_value_id
        )
        return option.name if option is not None else ""
    if template.default_start_value is not None:
        return property_text(template.default_start_value)
    return ""


def typed_properties(
    session: Session, event_frame_template_id: int, fields: dict[str, str]
) -> dict[int, str]:
    """What was typed into each property box, by attribute template id."""
    return {
        template.id: fields.get(f"{PROPERTY_PREFIX}{template.id}", "").strip()
        for template in services.property_templates(
            session, event_frame_template_id, entered_only=True
        )
    }


def _unit(session: Session, template) -> str | None:
    if template.measurement_unit_id is None:
        return None
    return session.get(
        MeasurementUnit, template.measurement_unit_id
    ).abbreviation


def property_rows(
    session: Session,
    frame: EventFrame,
    changed: dict[int, str] | None = None,
) -> list[dict]:
    """A batch page's properties: each with its box, or its calculated text.

    ``changed`` is what was typed on a form being shown again. ``was`` is
    always what the batch holds now, so a box nobody touched shows it too.
    """
    boxes = {
        box["id"]: box
        for box in property_fields(
            session, frame.event_frame_template_id, frame=frame
        )
    }
    rows = []
    for row in batch_properties(session, frame):
        box = boxes.get(row["id"])
        if box is not None:
            box["was"] = box["value"]
            box["value"] = (changed or {}).get(row["id"], box["was"])
            if box["options"] is not None and box["value"]:
                if box["value"] not in box["options"]:
                    box["options"] = [box["value"], *box["options"]]
        rows.append({**row, "box": box})
    return rows


def changed_properties(
    session: Session, frame: EventFrame, fields: dict[str, str]
) -> dict[int, str]:
    """The properties a batch page's form changed, by template id.

    A box the form didn't send is left alone rather than read as cleared.
    """
    changed = {}
    for template_id, value in typed_properties(
        session, frame.event_frame_template_id, fields
    ).items():
        name = f"{PROPERTY_PREFIX}{template_id}"
        if name in fields and value != fields.get(f"{name}_was", "").strip():
            changed[template_id] = value
    return changed


def save_properties(
    session: Session, frame: EventFrame, changed: dict[int, str]
) -> dict[int, str]:
    """Write the changed properties; returns the refusals by template id.

    The caller commits only when there are none, and rolls back otherwise.
    """
    errors = {}
    for template in services.property_templates(
        session, frame.event_frame_template_id, entered_only=True
    ):
        if template.id not in changed:
            continue
        try:
            services.update_event_frame_property(
                session,
                frame.id,
                template.name,
                changed[template.id],
                updated_by_id=caller_id(),
            )
        except (NotFoundError, PermissionDeniedError):
            raise
        except ServiceError as exc:
            errors[template.id] = refusal(exc)
    return errors
