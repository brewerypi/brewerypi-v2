"""The calculation engine: keeping calculated values in step with inputs.

A calculated attribute (``services.calculations``) holds a formula over a
batch's other attributes. This module is the one writer of its results
(*Calculated measurements* in ``docs/design-decisions.md``):

- a calculated PROPERTY is one value per batch, kept as the batch's
  ``EventFrameProperty`` row, or no row when the formula has no answer
  (an input not set, division by zero);
- a calculated MEASUREMENT is a series on its own tag: one reading at each
  of the measurement input's readings inside the batch's window, both ends
  counted, as the batch page counts them.

Recalculation REPLACES a batch's results rather than adjusting them, so the
result is the same however often it runs and always reflects corrected
data. It runs in the caller's transaction, synchronously: whatever changed
an input recalculates before it commits, all or nothing. The write paths
call in here:

- readings recorded, corrected or deleted -> ``recalculate_for_readings``;
- a property set, changed or cleared, a batch started, closed, reopened or
  its window moved -> ``recalculate_batch`` (with the old window, so
  results that fell outside the new one go);
- a batch deleted -> ``clear_batch``;
- a formula saved or changed -> ``recalculate_batch_type``;
- a calculated measurement or one of its inputs wired onto, or unwired
  from, a piece of equipment -> ``recalculate_element`` and
  ``clear_calculated_tag``.

Calculated values have no author: ``recorded_by_id`` is NULL, and the
template's calculated flag says why.

Each function takes an open Session; callers own the transaction. These
functions ``flush`` but never commit.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from brewerypi import formulas
from brewerypi.models import (
    CalculationInput,
    EventFrame,
    EventFrameAttribute,
    EventFrameAttributeTemplate,
    EventFrameProperty,
    TagValue,
)

Window = tuple[datetime, datetime | None]


def recalculate_batch(
    session: Session, frame: EventFrame, *earlier: Window
) -> None:
    """Recalculate every calculated value of one batch.

    ``earlier`` names windows the batch had before this change: results
    inside them are removed too, so a batch whose end moved earlier loses
    the points now past its end.
    """
    calculated = _calculated_templates(
        session, frame.event_frame_template_id
    )
    if not calculated:
        return
    properties = _property_values(session, frame.id)
    for template in calculated:
        if template.is_property:
            _replace_property(session, frame, template, properties)
        else:
            _replace_series(session, frame, template, properties, earlier)
    session.flush()


def recalculate_for_readings(
    session: Session, tag_id: int, instants: Iterable[datetime]
) -> None:
    """Recalculate the batches that a change to readings on a tag touches.

    ``instants`` are the readings' times, before and after a correction:
    a reading moved from one batch into another changes both.
    """
    instants = list(instants)
    wirings = session.scalars(
        select(EventFrameAttribute).where(
            EventFrameAttribute.tag_id == tag_id,
            EventFrameAttribute.event_frame_attribute_template_id.in_(
                select(CalculationInput.input_template_id)
            ),
        )
    ).all()
    for wiring in wirings:
        input_template = session.get(
            EventFrameAttributeTemplate,
            wiring.event_frame_attribute_template_id,
        )
        for frame in _frames_at(
            session,
            wiring.element_id,
            input_template.event_frame_template_id,
            instants,
        ):
            recalculate_batch(session, frame)


def recalculate_element(
    session: Session, element_id: int, event_frame_template_id: int
) -> None:
    """Recalculate every batch of one type on one piece of equipment."""
    for frame in session.scalars(
        select(EventFrame).where(
            EventFrame.element_id == element_id,
            EventFrame.event_frame_template_id == event_frame_template_id,
        )
    ):
        recalculate_batch(session, frame)


def recalculate_batch_type(
    session: Session, event_frame_template_id: int
) -> None:
    """Recalculate every batch of one type: a formula was saved or changed,
    so past batches are filled in and none mixes two formulas."""
    for frame in session.scalars(
        select(EventFrame).where(
            EventFrame.event_frame_template_id == event_frame_template_id
        )
    ):
        recalculate_batch(session, frame)


def clear_batch(session: Session, frame: EventFrame) -> None:
    """Remove a batch's calculated readings, before the batch is deleted.

    Its calculated properties go with the batch by cascade; its readings
    would not, since a batch doesn't own its readings. A calculated
    reading has no meaning without its batch.
    """
    for template in _calculated_templates(
        session, frame.event_frame_template_id
    ):
        if template.is_property:
            continue
        wiring = _wiring(session, frame.element_id, template.id)
        if wiring is not None:
            _delete_in(session, wiring.tag_id, [_window(frame)])
    session.flush()


def clear_calculated_tag(session: Session, tag_id: int) -> None:
    """Remove every reading on a calculated measurement's tag, before it is
    unwired: only the engine wrote them, and once unwired nothing would
    keep them right or keep hands off them."""
    session.execute(delete(TagValue).where(TagValue.tag_id == tag_id))
    session.flush()


def calculated_reading_count(session: Session, template_id: int) -> int:
    """How many readings a calculated measurement holds, on all equipment:
    what deleting it would take with it."""
    return session.scalar(
        select(func.count())
        .select_from(TagValue)
        .join(
            EventFrameAttribute,
            EventFrameAttribute.tag_id == TagValue.tag_id,
        )
        .where(
            EventFrameAttribute.event_frame_attribute_template_id
            == template_id
        )
    ) or 0


def is_calculation_input(
    session: Session, attribute_template_id: int
) -> bool:
    """Whether any formula uses this attribute template."""
    return (
        session.scalar(
            select(CalculationInput.id).where(
                CalculationInput.input_template_id == attribute_template_id
            )
        )
        is not None
    )


# -- internals ---------------------------------------------------------------


def _calculated_templates(
    session: Session, event_frame_template_id: int
) -> list[EventFrameAttributeTemplate]:
    return list(
        session.scalars(
            select(EventFrameAttributeTemplate)
            .where(
                EventFrameAttributeTemplate.event_frame_template_id
                == event_frame_template_id,
                EventFrameAttributeTemplate.is_calculated.is_(True),
            )
            .order_by(EventFrameAttributeTemplate.id)
        ).all()
    )


def _property_values(session: Session, frame_id: int) -> dict[int, float]:
    """A batch's numeric property values, by attribute template id."""
    return {
        row.event_frame_attribute_template_id: row.value
        for row in session.scalars(
            select(EventFrameProperty).where(
                EventFrameProperty.event_frame_id == frame_id,
                EventFrameProperty.value.is_not(None),
            )
        )
    }


def _replace_property(
    session: Session,
    frame: EventFrame,
    template: EventFrameAttributeTemplate,
    properties: dict[int, float],
) -> None:
    formula = formulas.parse(template.calculation)
    result = formulas.evaluate(
        formula,
        {
            row.variable: properties.get(row.input_template_id)
            for row in template.calculation_inputs
        },
    )
    row = session.scalars(
        select(EventFrameProperty).where(
            EventFrameProperty.event_frame_id == frame.id,
            EventFrameProperty.event_frame_attribute_template_id
            == template.id,
        )
    ).first()
    if result is None:
        if row is not None:
            session.delete(row)
    elif row is None:
        session.add(
            EventFrameProperty(
                event_frame_id=frame.id,
                event_frame_attribute_template_id=template.id,
                value=result,
            )
        )
    else:
        row.value = result


def _replace_series(
    session: Session,
    frame: EventFrame,
    template: EventFrameAttributeTemplate,
    properties: dict[int, float],
    earlier: Iterable[Window],
) -> None:
    wiring = _wiring(session, frame.element_id, template.id)
    if wiring is None:
        return  # no tag on this equipment yet: nowhere to write
    window = _window(frame)
    _delete_in(session, wiring.tag_id, [window, *earlier])
    formula = formulas.parse(template.calculation)
    values: dict[str, float | None] = {}
    followed = None
    for row in template.calculation_inputs:
        source = session.get(
            EventFrameAttributeTemplate, row.input_template_id
        )
        if source.is_property:
            values[row.variable] = properties.get(source.id)
        else:
            followed = (row.variable, source)
    if followed is None:
        return
    variable, source = followed
    source_wiring = _wiring(session, frame.element_id, source.id)
    if source_wiring is None:
        return
    for observed_at, value in session.execute(
        _in_window(
            select(TagValue.observed_at, TagValue.value).where(
                TagValue.tag_id == source_wiring.tag_id,
                TagValue.value.is_not(None),
            ),
            window,
        ).order_by(TagValue.observed_at, TagValue.id)
    ):
        result = formulas.evaluate(formula, {**values, variable: value})
        if result is not None:
            session.add(
                TagValue(
                    tag_id=wiring.tag_id,
                    observed_at=observed_at,
                    value=result,
                )
            )


def _wiring(
    session: Session, element_id: int, template_id: int
) -> EventFrameAttribute | None:
    return session.scalars(
        select(EventFrameAttribute).where(
            EventFrameAttribute.element_id == element_id,
            EventFrameAttribute.event_frame_attribute_template_id
            == template_id,
        )
    ).first()


def _window(frame: EventFrame) -> Window:
    return (frame.started_at, frame.ended_at)


def _in_window(stmt, window: Window):
    """Limit a TagValue query to a window, both ends counted."""
    start, end = window
    stmt = stmt.where(TagValue.observed_at >= start)
    if end is not None:
        stmt = stmt.where(TagValue.observed_at <= end)
    return stmt


def _delete_in(
    session: Session, tag_id: int, windows: Iterable[Window]
) -> None:
    # Pending writes must reach the database before a bulk delete, or a
    # result added earlier in this transaction would survive it.
    session.flush()
    for window in windows:
        session.execute(
            _in_window(
                delete(TagValue).where(TagValue.tag_id == tag_id), window
            )
        )


def _frames_at(
    session: Session,
    element_id: int,
    event_frame_template_id: int,
    instants: list[datetime],
) -> list[EventFrame]:
    """The batches of one type on one piece of equipment whose window holds
    any of these instants."""
    if not instants:
        return []
    return list(
        session.scalars(
            select(EventFrame).where(
                EventFrame.element_id == element_id,
                EventFrame.event_frame_template_id
                == event_frame_template_id,
                or_(
                    *(
                        (EventFrame.started_at <= at)
                        & (
                            EventFrame.ended_at.is_(None)
                            | (EventFrame.ended_at >= at)
                        )
                        for at in instants
                    )
                ),
            )
        ).all()
    )
