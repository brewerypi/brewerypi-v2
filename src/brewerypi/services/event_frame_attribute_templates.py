"""Service-layer CRUD for event frame attribute templates.

Same type pattern as an element attribute template -- lookup-typed
(``lookup_id``), numeric (``measurement_unit_id``), or neither, mutually
exclusive, any lookup/unit belonging to the template's enterprise. In
addition, an event frame attribute template carries default start and end
values (written as readings at the frame's boundaries). Those defaults mirror
TagValue's storage: a numeric attribute uses the float defaults, a lookup-typed
attribute uses the lookup-value defaults (which must belong to ``lookup_id``
and be selectable).

Each function takes an open Session and raises the service exceptions on rule
violations. Callers own the transaction; these functions ``flush`` but never
commit.
"""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session

from brewerypi.models import (
    CalculationInput,
    ElementTemplate,
    EventFrameAttributeTemplate,
    EventFrameTemplate,
    Lookup,
    LookupValue,
    MeasurementUnit,
    Site,
)
from brewerypi.services._validation import clean_name_segment, optional_str
from brewerypi.services.calculations import (
    bind_calculation,
    calculations_using,
    check_calculation,
)
from brewerypi.services.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from brewerypi.services.recalculation import recalculate_batch_type

# Sentinel: distinguishes "leave unchanged" from "set to None" on update.
_UNSET = object()


def list_event_frame_attribute_templates(
    session: Session, event_frame_template_id: int | None = None
) -> list[EventFrameAttributeTemplate]:
    """Return attribute templates, optionally filtered by event frame tmpl."""
    stmt = select(EventFrameAttributeTemplate).order_by(
        EventFrameAttributeTemplate.name
    )
    if event_frame_template_id is not None:
        stmt = stmt.where(
            EventFrameAttributeTemplate.event_frame_template_id
            == event_frame_template_id
        )
    return list(session.scalars(stmt).all())


def get_event_frame_attribute_template(
    session: Session, attribute_template_id: int
) -> EventFrameAttributeTemplate:
    """Return one attribute template, or raise NotFoundError."""
    template = session.get(
        EventFrameAttributeTemplate, attribute_template_id
    )
    if template is None:
        raise NotFoundError(
            "no event frame attribute template with id "
            f"{attribute_template_id}"
        )
    return template


def create_event_frame_attribute_template(
    session: Session,
    event_frame_template_id: int,
    name: str,
    description: str | None = None,
    lookup_id: int | None = None,
    measurement_unit_id: int | None = None,
    default_start_value: float | None = None,
    default_end_value: float | None = None,
    default_start_lookup_value_id: int | None = None,
    default_end_lookup_value_id: int | None = None,
    is_property: bool = False,
    is_required: bool = False,
    calculation: str | None = None,
    inputs: Mapping[str, str] | None = None,
    decimal_places: int | None = None,
) -> EventFrameAttributeTemplate:
    """Create an attribute template on an event frame template.

    ``is_property`` makes it a property -- what the batch is, such as its
    brand -- stored once per batch instead of on a tag, and is fixed from
    here on. Only a property can be ``is_required``, and a property takes a
    start default at most.

    ``calculation`` makes it calculated, also fixed from here on: a formula
    over other attributes of the batch type, such as ``(OE - Gravity) / OE
    * 100``, whose names ``inputs`` binds (see
    ``services.calculations.check_calculation``). A calculated attribute is
    numeric, never required, takes no defaults, and is never entered by
    hand. ``decimal_places`` (0-6, calculated only) is how many places its
    values are shown to; None shows them as stored.
    """
    name = clean_name_segment(name, "name", 45)
    event_frame_template = session.get(
        EventFrameTemplate, event_frame_template_id
    )
    if event_frame_template is None:
        raise NotFoundError(
            f"no event frame template with id {event_frame_template_id}"
        )
    if lookup_id is not None and measurement_unit_id is not None:
        raise ValidationError(
            "an attribute template is either lookup-typed or numeric; "
            "provide lookup_id or measurement_unit_id, not both"
        )
    enterprise_id = _template_enterprise_id(session, event_frame_template)
    _check_lookup(session, lookup_id, enterprise_id)
    _check_measurement_unit(session, measurement_unit_id, enterprise_id)
    _check_unique(session, event_frame_template_id, name)
    _check_defaults(
        session,
        lookup_id,
        default_start_value,
        default_end_value,
        default_start_lookup_value_id,
        default_end_lookup_value_id,
    )
    _check_property_rules(
        is_property,
        is_required,
        default_end_value,
        default_end_lookup_value_id,
    )
    if not is_property:
        _check_exclusive_equipment(session, event_frame_template)
    if calculation is not None:
        _check_calculated_rules(
            name,
            lookup_id,
            is_required,
            (
                default_start_value,
                default_end_value,
                default_start_lookup_value_id,
                default_end_lookup_value_id,
            ),
        )
        calculation, bound = check_calculation(
            session,
            event_frame_template_id,
            name,
            bool(is_property),
            calculation,
            inputs,
        )
    elif inputs:
        raise ValidationError(
            "inputs belong to a calculation; give the formula too"
        )
    _check_decimal_places(name, calculation is not None, decimal_places)
    template = EventFrameAttributeTemplate(
        event_frame_template_id=event_frame_template_id,
        name=name,
        description=optional_str(description),
        lookup_id=lookup_id,
        measurement_unit_id=measurement_unit_id,
        default_start_value=default_start_value,
        default_end_value=default_end_value,
        default_start_lookup_value_id=default_start_lookup_value_id,
        default_end_lookup_value_id=default_end_lookup_value_id,
        is_property=bool(is_property),
        is_required=bool(is_required),
        is_calculated=calculation is not None,
        calculation=calculation,
        decimal_places=decimal_places,
    )
    session.add(template)
    session.flush()
    if calculation is not None:
        template.calculation_inputs.extend(
            CalculationInput(variable=v, input_template_id=t.id)
            for v, t in bound.items()
        )
        session.flush()
    if template.is_property:
        if template.is_calculated:
            # fill in the batches already run
            recalculate_batch_type(
                session, template.event_frame_template_id
            )
        return template  # a property has no tag to wire
    # Retroactively wire onto every element instancing the event frame
    # template's element template (elements without a tag area are skipped).
    # Wiring a calculated measurement fills in that element's batches.
    from brewerypi.services.event_frame_attributes import (
        wire_event_frame_attribute_template,
    )

    wire_event_frame_attribute_template(session, template)
    return template


def update_event_frame_attribute_template(
    session: Session,
    attribute_template_id: int,
    name: str | None = None,
    description: str | None = None,
    default_start_value: float | None = _UNSET,  # type: ignore[assignment]
    default_end_value: float | None = _UNSET,  # type: ignore[assignment]
    default_start_lookup_value_id: int
    | None = _UNSET,  # type: ignore[assignment]
    default_end_lookup_value_id: int
    | None = _UNSET,  # type: ignore[assignment]
    is_required: bool | None = None,
    calculation: str | None = None,
    inputs: Mapping[str, str] | None = None,
    decimal_places: int | None = _UNSET,  # type: ignore[assignment]
) -> EventFrameAttributeTemplate:
    """Update name/description, the default values, and/or is_required.

    Changing the type (lookup vs numeric), whether it is a property, or
    whether it is calculated, is not supported here. Making a property
    required applies to batches started from then on. Each default
    accepts a value (set), ``None`` (clear), or is omitted (unchanged); any
    default change re-validates the whole default set against the type.

    A calculated template's ``calculation`` and ``inputs`` can be changed
    together: giving either re-checks and re-binds the formula (``inputs``
    alone re-binds the current formula). Renaming an input never needs
    this; the binding follows it. Its ``decimal_places`` is set, cleared
    (``None``) or left (omitted); it only changes how values are shown.
    """
    template = get_event_frame_attribute_template(
        session, attribute_template_id
    )
    if (calculation is not None or inputs) and not template.is_calculated:
        raise ValidationError(
            f"{template.name} is not calculated, so it has no formula; "
            "whether an attribute is calculated is fixed when it is created"
        )
    if template.is_calculated and (
        is_required
        or any(
            v is not _UNSET and v is not None
            for v in (
                default_start_value,
                default_end_value,
                default_start_lookup_value_id,
                default_end_lookup_value_id,
            )
        )
    ):
        _check_calculated_rules(
            template.name,
            None,
            bool(is_required),
            (
                default_start_value,
                default_end_value,
                default_start_lookup_value_id,
                default_end_lookup_value_id,
            ),
        )
    if name is not None:
        new_name = clean_name_segment(name, "name", 45)
        _check_unique(
            session,
            template.event_frame_template_id,
            new_name,
            exclude_id=attribute_template_id,
        )
        template.name = new_name
    if description is not None:
        template.description = optional_str(description)
    changed = (
        default_start_value,
        default_end_value,
        default_start_lookup_value_id,
        default_end_lookup_value_id,
    )
    if any(v is not _UNSET for v in changed):
        dsv = _pick(default_start_value, template.default_start_value)
        dev = _pick(default_end_value, template.default_end_value)
        dslv = _pick(
            default_start_lookup_value_id,
            template.default_start_lookup_value_id,
        )
        delv = _pick(
            default_end_lookup_value_id,
            template.default_end_lookup_value_id,
        )
        _check_defaults(session, template.lookup_id, dsv, dev, dslv, delv)
        _check_property_rules(
            template.is_property, template.is_required, dev, delv
        )
        template.default_start_value = dsv
        template.default_end_value = dev
        template.default_start_lookup_value_id = dslv
        template.default_end_lookup_value_id = delv
    if decimal_places is not _UNSET:
        _check_decimal_places(
            template.name, template.is_calculated, decimal_places
        )
        template.decimal_places = decimal_places
    if is_required is not None:
        _check_property_rules(
            template.is_property,
            is_required,
            template.default_end_value,
            template.default_end_lookup_value_id,
        )
        template.is_required = bool(is_required)
    if calculation is not None or inputs:
        bind_calculation(
            session,
            template,
            calculation if calculation is not None else template.calculation,
            inputs,
        )
        # one formula for all of history
        recalculate_batch_type(session, template.event_frame_template_id)
    session.flush()
    return template


def delete_event_frame_attribute_template(
    session: Session, attribute_template_id: int
) -> None:
    """Delete an attribute template.

    A property's values go with it (callers preview how many batches hold
    one with ``property_count``); a measurement's wiring is unwired, which
    leaves tags with readings standing. Refused while a calculation uses it
    (delete or change that formula first); a calculated template takes its
    formula's bindings with it.
    """
    template = get_event_frame_attribute_template(
        session, attribute_template_id
    )
    users = calculations_using(session, attribute_template_id)
    if users:
        raise ValidationError(
            f"{template.name} can't be deleted while "
            f"{', '.join(t.name for t in users)} "
            f"{'is' if len(users) == 1 else 'are'} calculated from it; "
            "delete or change that formula first"
        )
    from brewerypi.services.event_frame_attributes import (
        list_event_frame_attributes,
        unwire_event_frame_attribute,
    )

    for attribute in list_event_frame_attributes(
        session, event_frame_attribute_template_id=attribute_template_id
    ):
        unwire_event_frame_attribute(session, attribute.id)
    session.delete(template)
    session.flush()


def _check_property_rules(
    is_property: bool,
    is_required: bool,
    default_end_value: float | None,
    default_end_lookup_value_id: int | None,
) -> None:
    if is_required and not is_property:
        raise ValidationError(
            "only a property can be required; a measurement is recorded "
            "when it is taken"
        )
    if is_property and (
        default_end_value is not None
        or default_end_lookup_value_id is not None
    ):
        raise ValidationError(
            "a property has one value for the whole batch, so it takes a "
            "start default at most, not an end default"
        )


def _check_calculated_rules(
    name: str,
    lookup_id: int | None,
    is_required: bool,
    defaults: tuple,
) -> None:
    """A calculated attribute is numeric and never entered by hand."""
    if lookup_id is not None:
        raise ValidationError(
            f"{name} can't be both calculated and chosen from a list; a "
            "formula gives a number"
        )
    if is_required:
        raise ValidationError(
            f"{name} is calculated, so it can't be required: nobody enters "
            "it, and a batch can't wait for it to start"
        )
    if any(v is not None and v is not _UNSET for v in defaults):
        raise ValidationError(
            f"{name} is calculated, so it takes no start or end default: "
            "its values come only from its formula"
        )


#: The most decimal places a calculated value can be shown to.
MAX_DECIMAL_PLACES = 6


def _check_decimal_places(
    name: str, is_calculated: bool, decimal_places: int | None
) -> None:
    """Decimal places are a whole number from 0, on calculated ones only.

    A hand-entered value already shows as precisely as it was typed.
    """
    if decimal_places is None:
        return
    if not is_calculated:
        raise ValidationError(
            f"{name} isn't calculated, so it shows as entered; only a "
            "calculated value takes decimal places"
        )
    if (
        isinstance(decimal_places, bool)
        or not isinstance(decimal_places, int)
        or not 0 <= decimal_places <= MAX_DECIMAL_PLACES
    ):
        raise ValidationError(
            "decimal places must be a whole number from 0 to "
            f"{MAX_DECIMAL_PLACES}"
        )


def _check_exclusive_equipment(
    session: Session, event_frame_template: EventFrameTemplate
) -> None:
    """Refuse a measurement on a batch type whose equipment may overlap.

    A batch's readings are its by time alone, so two overlapping batches on
    non-exclusive equipment would share every reading of the measurement.
    See *Batches running side by side* in ``docs/design-decisions.md``.
    """
    element_template = session.get(
        ElementTemplate, event_frame_template.element_template_id
    )
    if element_template.exclusive:
        return
    raise ValidationError(
        f"{element_template.name!r} is not exclusive, so batches of "
        f"{event_frame_template.name!r} may overlap there and would share "
        "this measurement's readings. Record it on a step that runs on "
        "exclusive equipment, or make it a property (is_property) if it "
        "is one value for the whole batch"
    )


def _pick(provided, existing):
    return existing if provided is _UNSET else provided


def _template_enterprise_id(
    session: Session, event_frame_template: EventFrameTemplate
) -> int:
    element_template = session.get(
        ElementTemplate, event_frame_template.element_template_id
    )
    site = session.get(Site, element_template.site_id)
    return site.enterprise_id


def _check_lookup(
    session: Session, lookup_id: int | None, enterprise_id: int
) -> None:
    if lookup_id is None:
        return
    lookup = session.get(Lookup, lookup_id)
    if lookup is None:
        raise NotFoundError(f"no lookup with id {lookup_id}")
    if lookup.enterprise_id != enterprise_id:
        raise ValidationError(
            f"lookup {lookup_id} belongs to a different enterprise"
        )


def _check_measurement_unit(
    session: Session, unit_id: int | None, enterprise_id: int
) -> None:
    if unit_id is None:
        return
    unit = session.get(MeasurementUnit, unit_id)
    if unit is None:
        raise NotFoundError(f"no measurement unit with id {unit_id}")
    if unit.enterprise_id != enterprise_id:
        raise ValidationError(
            f"measurement unit {unit_id} belongs to a different enterprise"
        )


def _check_defaults(
    session: Session,
    lookup_id: int | None,
    default_start_value: float | None,
    default_end_value: float | None,
    default_start_lookup_value_id: int | None,
    default_end_lookup_value_id: int | None,
) -> None:
    """Defaults must match the attribute's type (lookup vs numeric)."""
    if lookup_id is not None:
        if default_start_value is not None or default_end_value is not None:
            raise ValidationError(
                "a lookup-typed attribute's defaults must be lookup values, "
                "not numbers"
            )
        _check_default_lookup_value(
            session, default_start_lookup_value_id, lookup_id, "start"
        )
        _check_default_lookup_value(
            session, default_end_lookup_value_id, lookup_id, "end"
        )
    else:
        if (
            default_start_lookup_value_id is not None
            or default_end_lookup_value_id is not None
        ):
            raise ValidationError(
                "a numeric attribute's defaults must be numbers, not lookup "
                "values"
            )


def _check_default_lookup_value(
    session: Session,
    lookup_value_id: int | None,
    lookup_id: int,
    which: str,
) -> None:
    if lookup_value_id is None:
        return
    value = session.get(LookupValue, lookup_value_id)
    if value is None:
        raise NotFoundError(f"no lookup value with id {lookup_value_id}")
    if value.lookup_id != lookup_id:
        raise ValidationError(
            f"default {which} value {lookup_value_id} does not belong to "
            f"lookup {lookup_id}"
        )
    if not value.is_selectable:
        raise ValidationError(
            f"default {which} value {lookup_value_id} is not selectable"
        )


def _check_unique(
    session: Session,
    event_frame_template_id: int,
    name: str,
    exclude_id: int | None = None,
) -> None:
    stmt = select(EventFrameAttributeTemplate).where(
        EventFrameAttributeTemplate.event_frame_template_id
        == event_frame_template_id,
        EventFrameAttributeTemplate.name == name,
    )
    if exclude_id is not None:
        stmt = stmt.where(EventFrameAttributeTemplate.id != exclude_id)
    if session.scalars(stmt).first() is not None:
        raise ConflictError(
            f"an attribute template named {name!r} already exists on "
            f"event frame template {event_frame_template_id}"
        )
