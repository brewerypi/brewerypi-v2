"""Calculated attributes: binding a formula's names, and keeping hands off.

A calculated attribute template (``is_calculated``) carries a formula, such
as ADF's ``(OE - Gravity) / OE * 100``. Each name in it is bound, by a
``CalculationInput`` row, to another attribute template of the same batch
type. Binding by id, not by matching names in the text, keeps a formula
working when an input is renamed and lets the input's RESTRICT refuse its
deletion. The formula itself is parsed by ``brewerypi.formulas``.

The inputs decide what kind of result a formula may have (*Two kinds of
result* in ``docs/design-decisions.md``): a calculated PROPERTY, one value
per batch, uses properties only; a calculated MEASUREMENT, a series of
readings, uses exactly one measurement (one series to follow) and any
number of properties.

Nobody writes a calculated value but the calculation engine: the reading
and property write paths call ``check_tag_not_calculated`` /
``check_property_not_calculated`` and refuse, naming the inputs to correct.

Each function takes an open Session and raises the service exceptions on
rule violations. Callers own the transaction; these functions ``flush`` but
never commit.
"""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session

from brewerypi import formulas
from brewerypi.models import (
    CalculationInput,
    EventFrameAttribute,
    EventFrameAttributeTemplate,
)
from brewerypi.services.exceptions import ValidationError


def check_calculation(
    session: Session,
    event_frame_template_id: int,
    name: str,
    is_property: bool,
    calculation: str,
    inputs: Mapping[str, str] | None = None,
) -> tuple[str, dict[str, EventFrameAttributeTemplate]]:
    """Check a formula for an attribute, writing nothing.

    Returns the formula as it will be stored and what each of its names
    stands for. ``inputs`` maps a formula name to the name of the attribute
    it stands for on the same batch type. A name left out stands for the
    attribute of that name, with underscores for spaces
    (``Lower_temperature`` is "Lower temperature"). Refused: a formula that
    is not plain arithmetic; a name that names no attribute, or an input
    nothing in the formula uses; an input that is a list, is itself
    calculated, or is the attribute itself; the wrong mix of properties and
    measurements for the result's kind; and adding or subtracting values in
    different units.
    """
    try:
        formula = formulas.parse(calculation)
    except formulas.FormulaError as exc:
        raise ValidationError(str(exc)) from exc
    given = dict(inputs or {})
    unused = sorted(set(given) - formula.variables)
    if unused:
        raise ValidationError(
            "these inputs are not used in the formula: "
            + ", ".join(unused)
        )
    siblings = {
        t.name: t
        for t in session.scalars(
            select(EventFrameAttributeTemplate).where(
                EventFrameAttributeTemplate.event_frame_template_id
                == event_frame_template_id
            )
        )
    }
    bound = {
        variable: _resolve(name, siblings, variable, given.get(variable))
        for variable in sorted(formula.variables)
    }
    _check_kind(name, is_property, bound)
    try:
        formulas.check_units(
            formula,
            {v: t.measurement_unit_id for v, t in bound.items()},
        )
    except formulas.FormulaError as exc:
        raise ValidationError(str(exc)) from exc
    return formula.text, bound


def bind_calculation(
    session: Session,
    template: EventFrameAttributeTemplate,
    calculation: str,
    inputs: Mapping[str, str] | None = None,
) -> list[CalculationInput]:
    """Check a calculated template's formula and bind it, replacing any
    earlier binding. See ``check_calculation`` for what is refused."""
    text, bound = check_calculation(
        session,
        template.event_frame_template_id,
        template.name,
        template.is_property,
        calculation,
        inputs,
    )
    template.calculation = text
    template.calculation_inputs.clear()
    session.flush()
    template.calculation_inputs.extend(
        CalculationInput(variable=v, input_template_id=t.id)
        for v, t in bound.items()
    )
    session.flush()
    return list(template.calculation_inputs)


def calculation_inputs(
    session: Session, template: EventFrameAttributeTemplate
) -> list[tuple[str, EventFrameAttributeTemplate]]:
    """A calculated template's bindings as (name, input template), by name."""
    return [
        (row.variable, session.get(
            EventFrameAttributeTemplate, row.input_template_id
        ))
        for row in template.calculation_inputs
    ]


def calculations_using(
    session: Session, input_template_id: int
) -> list[EventFrameAttributeTemplate]:
    """The calculated templates whose formula uses this one, by name."""
    return list(
        session.scalars(
            select(EventFrameAttributeTemplate)
            .join(
                CalculationInput,
                CalculationInput.event_frame_attribute_template_id
                == EventFrameAttributeTemplate.id,
            )
            .where(CalculationInput.input_template_id == input_template_id)
            .order_by(EventFrameAttributeTemplate.name)
        ).all()
    )


def calculated_template_for_tag(
    session: Session, tag_id: int
) -> EventFrameAttributeTemplate | None:
    """The calculated measurement a tag holds, if it holds one."""
    return session.scalars(
        select(EventFrameAttributeTemplate)
        .join(
            EventFrameAttribute,
            EventFrameAttribute.event_frame_attribute_template_id
            == EventFrameAttributeTemplate.id,
        )
        .where(
            EventFrameAttribute.tag_id == tag_id,
            EventFrameAttributeTemplate.is_calculated.is_(True),
        )
    ).first()


def decimal_places_for_tag(session: Session, tag_id: int) -> int | None:
    """How many places a tag's values are shown to; None means as stored.

    Only a calculated measurement sets it: a hand-entered value shows as it
    was typed.
    """
    template = calculated_template_for_tag(session, tag_id)
    return template.decimal_places if template is not None else None


def property_decimal_places(
    session: Session, event_frame_template_id: int
) -> dict[str, int]:
    """``{name: places}`` for a batch type's properties that set them."""
    return dict(
        session.execute(
            select(
                EventFrameAttributeTemplate.name,
                EventFrameAttributeTemplate.decimal_places,
            ).where(
                EventFrameAttributeTemplate.event_frame_template_id
                == event_frame_template_id,
                EventFrameAttributeTemplate.is_property.is_(True),
                EventFrameAttributeTemplate.decimal_places.is_not(None),
            )
        ).all()
    )


def check_tag_not_calculated(session: Session, tag_id: int) -> None:
    """Refuse writing a reading by hand on a calculated measurement's tag."""
    template = calculated_template_for_tag(session, tag_id)
    if template is not None:
        raise ValidationError(_hands_off(session, template))


def check_property_not_calculated(
    session: Session, template: EventFrameAttributeTemplate
) -> None:
    """Refuse setting a calculated property by hand."""
    if template.is_calculated:
        raise ValidationError(_hands_off(session, template))


def calculated_measurements(
    session: Session, event_frame_template_id: int
) -> list[str]:
    """The names of a batch type's calculated measurements: the readings a
    batch of it takes with it when deleted."""
    return list(
        session.scalars(
            select(EventFrameAttributeTemplate.name)
            .where(
                EventFrameAttributeTemplate.event_frame_template_id
                == event_frame_template_id,
                EventFrameAttributeTemplate.is_calculated.is_(True),
                EventFrameAttributeTemplate.is_property.is_(False),
            )
            .order_by(EventFrameAttributeTemplate.name)
        ).all()
    )


def calculated_from(
    session: Session, template: EventFrameAttributeTemplate
) -> str | None:
    """How a page says where a calculated value comes from, such as
    "Calculated from Gravity and OE"; None for one entered by hand."""
    if not template.is_calculated:
        return None
    names = [t.name for _, t in calculation_inputs(session, template)]
    return f"Calculated from {_and(names)}"


# -- internals ---------------------------------------------------------------


def _hands_off(
    session: Session, template: EventFrameAttributeTemplate
) -> str:
    names = [t.name for _, t in calculation_inputs(session, template)]
    return (
        f"{template.name} is calculated from {_and(names)} and can't be "
        f"entered or changed by hand; correct {_and(names, 'or')} instead"
    )


def _and(names: list[str], word: str = "and") -> str:
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} {word} {names[-1]}"


def _resolve(
    name: str,
    siblings: dict[str, EventFrameAttributeTemplate],
    variable: str,
    named: str | None,
) -> EventFrameAttributeTemplate:
    """The attribute a formula name stands for.

    ``name`` is the calculated attribute's own name: on create it isn't
    among ``siblings`` yet, so naming itself is caught by name.
    """
    if named is not None:
        target = named.strip()
        found = siblings.get(target)
        itself = target == name
    else:
        target = variable
        found = siblings.get(variable) or next(
            (
                t
                for other, t in siblings.items()
                if other.replace(" ", "_") == variable
            ),
            None,
        )
        itself = name in (variable, variable.replace("_", " "))
    if itself:
        raise ValidationError(f"{name} can't be calculated from itself")
    wanted = repr(target)
    if found is None:
        others = sorted(n for n in siblings if n != name)
        raise ValidationError(
            f"{variable} in the formula names no attribute of this batch "
            f"type (looked for {wanted}); its attributes: "
            f"{', '.join(others) if others else 'none'}"
        )
    if found.lookup_id is not None:
        raise ValidationError(
            f"{found.name} is chosen from a list, so it can't be used in "
            "a formula; a formula needs numbers"
        )
    if found.is_calculated:
        raise ValidationError(
            f"{found.name} is itself calculated; a formula can't use "
            "another calculated value yet"
        )
    return found


def _check_kind(
    name: str,
    is_property: bool,
    bound: dict[str, EventFrameAttributeTemplate],
) -> None:
    """The inputs fit the result: a property from properties, a
    measurement from one measurement (and any properties)."""
    measurements = sorted(t.name for t in bound.values() if not t.is_property)
    if is_property:
        if measurements:
            kind = (
                "is a measurement"
                if len(measurements) == 1
                else "are measurements"
            )
            raise ValidationError(
                f"{name} is a property, one value for the whole "
                f"batch, so it can only use properties; "
                f"{_and(measurements)} {kind}. Make it a calculated "
                "measurement instead"
            )
        return
    if not measurements:
        raise ValidationError(
            f"{name} is a measurement, so it needs a measurement "
            "to follow; with properties only, make it a calculated "
            "property instead"
        )
    if len(measurements) > 1:
        raise ValidationError(
            f"{name} uses {_and(measurements)}; a calculated "
            "measurement can follow one measurement for now"
        )
