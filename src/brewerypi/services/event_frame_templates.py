"""Service-layer CRUD for event frame templates.

An event frame template is a type of batch window (e.g. "Brew", "Fermentation")
defined for an element template. Templates nest, and the nesting mirrors the
element template tree (rule "A1"): a child event frame template's element
template must be a *direct child* of the parent's element template -- so a
"Brew" on a Brewhouse can parent a "Mashing" on the Brewhouse's Mash Mixer
child, and nothing else. A top-level event frame template (no parent) may sit
on any element template. ``element_template_id`` is fixed at creation.

Templates also carry a ``step_order``: the position of this step within its
parent process, unique among siblings. A top-level template is the process
rather than a step inside one, so its order is always 1 and callers need not
pass it; nesting under a parent makes the order a real choice, so it is
required there.

A nested template may also carry a ``parent_flow``, for a step that moves
beer: ``"source"`` when the step draws from the batch it sits inside (a Wort
cooling inside a Brew), ``"destination"`` when it delivers into it (a Yeast
pitch inside a Wort cooling). ``services.event_frames`` fills that end in on
every frame of the template, so the nesting is recorded once here rather than
re-entered on every batch. A top-level template has no parent to imply, so it
never carries one.

Every other end is a choice, limited to the batch types listed for it
(``allowed_source_template_ids`` / ``allowed_destination_template_ids``): a
Wort cooling may go to a Fermentation. An end with none listed can't be
linked at all, which is the default, so a Brew offers neither. Changing a
list never touches batches already linked.

An end with a list can also be required (``is_source_required`` /
``is_destination_required``). ``services.event_frames`` then won't start a
batch without its source, or finish one without its destination, which is
often not known until then.

Each function takes an open Session and raises the service exceptions on rule
violations. Callers own the transaction; these functions ``flush`` but never
commit.
"""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from brewerypi.models import (
    ElementTemplate,
    EventFrame,
    EventFrameAttributeTemplate,
    EventFrameTemplate,
    EventFrameTemplateFlow,
)
from brewerypi.services._validation import clean_str, optional_str
from brewerypi.services.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)

_UNSET = object()

PARENT_FLOWS = ("source", "destination")


def list_event_frame_templates(
    session: Session,
    element_template_id: int | None = None,
    parent_id: int | None = None,
) -> list[EventFrameTemplate]:
    """Return event frame templates in step order, optionally filtered."""
    stmt = select(EventFrameTemplate).order_by(
        EventFrameTemplate.step_order, EventFrameTemplate.name
    )
    if element_template_id is not None:
        stmt = stmt.where(
            EventFrameTemplate.element_template_id == element_template_id
        )
    if parent_id is not None:
        stmt = stmt.where(EventFrameTemplate.parent_id == parent_id)
    return list(session.scalars(stmt).all())


def get_event_frame_template(
    session: Session, template_id: int
) -> EventFrameTemplate:
    """Return one event frame template, or raise NotFoundError."""
    template = session.get(EventFrameTemplate, template_id)
    if template is None:
        raise NotFoundError(
            f"no event frame template with id {template_id}"
        )
    return template


def create_event_frame_template(
    session: Session,
    element_template_id: int,
    name: str,
    step_order: int | None = None,
    description: str | None = None,
    parent_id: int | None = None,
    parent_flow: str | None = None,
    allowed_source_template_ids: Collection[int] = (),
    allowed_destination_template_ids: Collection[int] = (),
    is_source_required: bool = False,
    is_destination_required: bool = False,
) -> EventFrameTemplate:
    """Create an event frame template on an element template.

    With ``parent_id``, the A1 mirror applies: this template's element
    template must be a direct child of the parent template's element template,
    and ``step_order`` is required -- it positions this step among its
    siblings. Without a parent the template is the process rather than a step
    inside one, so its order is always 1.

    ``parent_flow`` (nested templates only) marks a step that moves beer and
    names the end its parent batch is: ``"source"`` or ``"destination"``.

    The two ``allowed_`` lists name the batch types each end may be; an end
    left empty can't be linked. A template that may link to its own type is
    added with an update, once it has an id. The two ``_required`` flags each
    need that end to allow something.
    """
    name = clean_str(name, "name", 45)
    element_template = session.get(ElementTemplate, element_template_id)
    if element_template is None:
        raise NotFoundError(
            f"no element template with id {element_template_id}"
        )
    _check_parent(session, element_template, parent_id)
    step_order = _resolve_step_order(step_order, parent_id)
    parent_flow = _resolve_parent_flow(parent_flow, parent_id)
    _check_unique(session, element_template_id, name)
    _check_step_order(session, parent_id, step_order)
    template = EventFrameTemplate(
        element_template_id=element_template_id,
        name=name,
        step_order=step_order,
        parent_flow=parent_flow,
        description=optional_str(description),
        parent_id=parent_id,
        is_source_required=is_source_required,
        is_destination_required=is_destination_required,
    )
    # The lists are checked before the template is added, so a refusal
    # leaves nothing pending in the caller's session.
    allowed = {
        "source": _resolve_allowed(
            session, template, element_template,
            "source", allowed_source_template_ids,
        ),
        "destination": _resolve_allowed(
            session, template, element_template,
            "destination", allowed_destination_template_ids,
        ),
    }
    for role, others in allowed.items():
        _check_required(template, role, others)
    session.add(template)
    for role, others in allowed.items():
        _set_allowed(template, role, others)
    session.flush()
    return template


def update_event_frame_template(
    session: Session,
    template_id: int,
    name: str | None = None,
    description: str | None = None,
    parent_id: int | None = _UNSET,  # type: ignore[assignment]
    step_order: int | None = None,
    parent_flow: str | None = _UNSET,  # type: ignore[assignment]
    allowed_source_template_ids: Collection[int] | None = None,
    allowed_destination_template_ids: Collection[int] | None = None,
    is_source_required: bool | None = None,
    is_destination_required: bool | None = None,
) -> EventFrameTemplate:
    """Update an event frame template; only provided fields change.

    ``element_template_id`` is immutable. ``parent_id`` re-parents (A1 still
    applies): an int nests it, ``None`` makes it top-level, omit to leave it.
    Promoting a template to top-level resets ``step_order`` to 1, since that
    is the only order a process-level template can hold. Re-parenting keeps
    the current order unless ``step_order`` says otherwise, so a template
    moved into a parent whose slot is taken is refused -- pass the order it
    should occupy under its new parent.

    ``parent_flow`` sets which end of a transfer the parent batch is, ``None``
    clears it, omit to leave it. Promoting to top-level clears it too, since
    there is no longer a parent to imply. Changing it never rewrites frames
    that already exist: they keep the links they were given, and pick up the
    new rule the next time they are linked.

    The two ``allowed_`` lists each replace what that end allows: an empty
    one allows nothing, ``None`` leaves it. Links already recorded stay, even
    ones no longer allowed. An end that ``parent_flow`` takes over loses its
    list, since it is no longer a choice, and stops being required.

    ``is_source_required`` / ``is_destination_required`` change only when
    given. A required end can't have its list emptied unless the same call
    makes it optional.
    """
    template = get_event_frame_template(session, template_id)
    new_parent_id = template.parent_id if parent_id is _UNSET else parent_id
    if parent_flow is _UNSET:
        new_parent_flow = (
            None if new_parent_id is None else template.parent_flow
        )
    else:
        new_parent_flow = _resolve_parent_flow(parent_flow, new_parent_id)
    if step_order is None:
        new_step_order = 1 if new_parent_id is None else template.step_order
    else:
        new_step_order = _resolve_step_order(step_order, new_parent_id)
    _check_step_order(
        session, new_parent_id, new_step_order, exclude_id=template_id
    )
    if name is not None:
        new_name = clean_str(name, "name", 45)
        _check_unique(
            session,
            template.element_template_id,
            new_name,
            exclude_id=template_id,
        )
        template.name = new_name
    if description is not None:
        template.description = optional_str(description)
    if parent_id is not _UNSET:
        if parent_id == template_id:
            raise ValidationError(
                "an event frame template can't be its own parent"
            )
        _check_parent(session, template.element_template, parent_id)
        template.parent_id = parent_id
    template.step_order = new_step_order
    template.parent_flow = new_parent_flow
    for role, ids, required in (
        ("source", allowed_source_template_ids, is_source_required),
        (
            "destination",
            allowed_destination_template_ids,
            is_destination_required,
        ),
    ):
        if required is not None:
            setattr(template, f"is_{role}_required", required)
        elif role == new_parent_flow:
            setattr(template, f"is_{role}_required", False)
        if ids is not None:
            _set_allowed(
                template,
                role,
                _resolve_allowed(
                    session, template, template.element_template, role, ids
                ),
            )
        elif role == new_parent_flow:
            _set_allowed(template, role, [])
        # Only when this call touches it, so deleting the last type an end
        # allowed doesn't get in the way of renaming this one.
        if ids is not None or required:
            _check_required(
                template, role, allowed_flow_templates(template, role)
            )
    session.flush()
    return template


def allowed_flow_templates(
    template: EventFrameTemplate, role: str
) -> list[EventFrameTemplate]:
    """The batch types ``role`` ("source" or "destination") may be, by name.

    Empty means that end can't be linked. That includes an end the parent
    batch fills in, which is recorded without being a choice.
    """
    return sorted(
        (f.allowed_template for f in template.flows if f.role == role),
        key=lambda t: (t.name, t.id),
    )


def required_flow_ends(template: EventFrameTemplate) -> list[str]:
    """The ends a batch of this type must have, of "source", "destination".

    An end nothing is allowed at is never required, whatever the flag says:
    deleting the last batch type it allowed would otherwise stop every batch
    of this one from starting or finishing.
    """
    return [
        role
        for role in PARENT_FLOWS
        if getattr(template, f"is_{role}_required")
        and allowed_flow_templates(template, role)
    ]


def delete_event_frame_template(
    session: Session, template_id: int
) -> None:
    """Delete an event frame template.

    Refuses if it has child templates or any event frame instances (the
    latter previously surfaced as a raw foreign-key error). Its attribute
    templates are unwired from every element first, so an owned tag is
    cleaned up rather than orphaned. Other templates that allowed this one
    as a source or destination stop doing so.
    """
    template = get_event_frame_template(session, template_id)
    children = session.scalar(
        select(func.count())
        .select_from(EventFrameTemplate)
        .where(EventFrameTemplate.parent_id == template_id)
    )
    if children:
        raise ValidationError(
            f"cannot delete event frame template {template_id}: it has "
            f"{children} child template(s); delete them first"
        )
    instances = session.scalar(
        select(func.count())
        .select_from(EventFrame)
        .where(EventFrame.event_frame_template_id == template_id)
    )
    if instances:
        raise ValidationError(
            f"cannot delete event frame template {template_id}: it has "
            f"{instances} event frame(s); delete them first"
        )
    from brewerypi.services.event_frame_attributes import (
        list_event_frame_attributes,
        unwire_event_frame_attribute,
    )

    attribute_templates = session.scalars(
        select(EventFrameAttributeTemplate).where(
            EventFrameAttributeTemplate.event_frame_template_id
            == template_id
        )
    ).all()
    for attribute_template in attribute_templates:
        for wiring in list_event_frame_attributes(
            session,
            event_frame_attribute_template_id=attribute_template.id,
        ):
            unwire_event_frame_attribute(session, wiring.id)
    session.delete(template)
    session.flush()


def _check_parent(
    session: Session,
    element_template: ElementTemplate,
    parent_id: int | None,
) -> None:
    """Enforce the A1 mirror rule for a proposed parent template."""
    if parent_id is None:
        return
    parent = session.get(EventFrameTemplate, parent_id)
    if parent is None:
        raise NotFoundError(
            f"no event frame template with id {parent_id}"
        )
    if element_template.parent_id != parent.element_template_id:
        raise ValidationError(
            "A1 mirror: this template's element template "
            f"({element_template.id}) must be a direct child of the parent "
            f"template's element template ({parent.element_template_id})"
        )


def _resolve_step_order(
    step_order: int | None, parent_id: int | None
) -> int:
    """Validate a step order against the parent it will sit under."""
    if parent_id is None:
        if step_order is not None and step_order != 1:
            raise ValidationError(
                "a top-level event frame template is the process, not a step "
                f"inside one, so its step_order is always 1 (got {step_order})"
            )
        return 1
    if step_order is None:
        raise ValidationError(
            "step_order is required when nesting an event frame template: "
            "it positions this step among its siblings (Mashing 1, "
            "Lautering 2, Boil 3)"
        )
    if step_order < 1:
        raise ValidationError(
            f"step_order must be 1 or greater (got {step_order})"
        )
    return step_order


def _resolve_parent_flow(
    parent_flow: str | None, parent_id: int | None
) -> str | None:
    """Validate a parent flow against the parent it would imply."""
    if parent_flow is None:
        return None
    if parent_flow not in PARENT_FLOWS:
        raise ValidationError(
            f"parent_flow must be one of {', '.join(PARENT_FLOWS)} "
            f"(got {parent_flow!r})"
        )
    if parent_id is None:
        raise ValidationError(
            "parent_flow says which end of a transfer the parent batch is, "
            "so a top-level event frame template cannot have one"
        )
    return parent_flow


def _resolve_allowed(
    session: Session,
    template: EventFrameTemplate,
    element_template: ElementTemplate,
    role: str,
    template_ids: Collection[int],
) -> list[EventFrameTemplate]:
    """Look up the batch types one end may be, refusing what can't work."""
    wanted = list(dict.fromkeys(template_ids))
    if wanted and template.parent_flow == role:
        raise ValidationError(
            f"{template.name}'s {role} is always the batch it runs inside "
            f"(parent_flow), so it can't have a list of allowed {role}s"
        )
    allowed = []
    for template_id in wanted:
        other = get_event_frame_template(session, template_id)
        if other.element_template.site_id != element_template.site_id:
            raise ValidationError(
                f"{other.name} is a batch type at another site. Beer can't "
                "move between sites."
            )
        allowed.append(other)
    return allowed


def _check_required(
    template: EventFrameTemplate,
    role: str,
    allowed: Collection[EventFrameTemplate],
) -> None:
    """Refuse requiring an end that is filled in, or can't be linked."""
    if not getattr(template, f"is_{role}_required"):
        return
    if template.parent_flow == role:
        raise ValidationError(
            f"{template.name}'s {role} is always the batch it runs inside "
            "(parent_flow), so it doesn't need to be required"
        )
    if not allowed:
        raise ValidationError(
            f"{template.name}'s {role} can't be required while no batch "
            f"type is allowed there (allowed_{role}_template_ids)"
        )


def _set_allowed(
    template: EventFrameTemplate,
    role: str,
    allowed: list[EventFrameTemplate],
) -> None:
    """Make ``allowed`` one end's list, keeping the rows already right."""
    wanted = {other.id for other in allowed}
    held = {
        f.allowed_template_id: f for f in template.flows if f.role == role
    }
    for allowed_id, flow in held.items():
        if allowed_id not in wanted:
            flow.allowed_template.allowed_by.remove(flow)
            template.flows.remove(flow)
    for other in allowed:
        if other.id not in held:
            template.flows.append(
                EventFrameTemplateFlow(role=role, allowed_template=other)
            )


def _check_step_order(
    session: Session,
    parent_id: int | None,
    step_order: int,
    exclude_id: int | None = None,
) -> None:
    """Step orders are unique among siblings.

    Top-level templates are exempt: they all hold 1 by definition, so there
    is nothing to collide.
    """
    if parent_id is None:
        return
    stmt = select(EventFrameTemplate).where(
        EventFrameTemplate.parent_id == parent_id,
        EventFrameTemplate.step_order == step_order,
    )
    if exclude_id is not None:
        stmt = stmt.where(EventFrameTemplate.id != exclude_id)
    existing = session.scalars(stmt).first()
    if existing is not None:
        raise ConflictError(
            f"step {step_order} under event frame template {parent_id} is "
            f"already held by {existing.name!r}"
        )


def _check_unique(
    session: Session,
    element_template_id: int,
    name: str,
    exclude_id: int | None = None,
) -> None:
    """Names are unique within an element template."""
    stmt = select(EventFrameTemplate).where(
        EventFrameTemplate.element_template_id == element_template_id,
        EventFrameTemplate.name == name,
    )
    if exclude_id is not None:
        stmt = stmt.where(EventFrameTemplate.id != exclude_id)
    if session.scalars(stmt).first() is not None:
        raise ConflictError(
            f"an event frame template named {name!r} already exists on "
            f"element template {element_template_id}"
        )
