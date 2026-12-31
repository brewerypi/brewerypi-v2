"""Service-layer lifecycle for event frames (batch windows).

A frame is a half-open interval ``[started_at, ended_at)`` on one element; a
NULL ``ended_at`` means it is still running. Times are naive UTC; the tool
boundary converts.

Structural rules:

* The frame's element must instance the event frame template's element
  template.
* Nesting mirrors the templates (rule "A1"): a child template's frame needs a
  parent frame instancing the template's parent template, and that parent
  frame's element must be the child element's parent element.
* A child frame's window must sit within its parent's window.
* Overlap: if the element's template is ``exclusive`` (single-occupancy), no
  two frames on that element may overlap in time, across any template, and
  they may not touch either: a vessel empties before it fills again, so one
  batch ending at the very moment the next starts is an entry mistake. A
  non-exclusive element (an umbrella like a brewhouse) allows unlimited
  concurrency.

Flow rules (a frame with a source and/or destination is a *transfer*: beer
moving out of one batch and into another):

* Both endpoints are optional -- a packaging run has a source and no
  destination, and a destination is often set only once the receiving batch
  exists (``link_transfer``).
* A newly chosen endpoint must be of a batch type the frame's template
  allows at that end; an end with no types listed can't be linked. Only a
  link being made is checked: one recorded before the lists changed stays,
  and can always be cleared.
* An end the template requires is checked when it has to be known: the source
  when a batch starts, the destination when it finishes. From then on it can
  be changed but not cleared. Batches that finished without one are left
  alone.
* An endpoint must be a different frame, in the same site, and source and
  destination must differ from each other.
* Containment, both ends: the transfer's window must sit *within* each
  endpoint's window (an open endpoint extends to +infinity). Beer cannot leave
  a batch that had not started or had already finished. This makes frame
  boundaries a configuration convention -- a brew must stay open until its
  knockout finishes, and the receiving fermentation must already be open.
* Containment is re-checked whenever an endpoint's window moves or closes, so
  the database never holds a link the create path would have rejected. An open
  transfer runs to +infinity, so closing a batch it still flows through is
  refused until the transfer itself is closed.
* Flow is NOT containment: ``parent_id`` nests (a Mashing inside a Brew) under
  the A1 mirror rule, while flow runs between siblings and may legitimately
  cycle -- a brite tank can send beer back to the fermentation it came from,
  which is the same batch and therefore the same frame. Lineage walks
  (``services.lineage``) must carry a visited set.
* A transfer that is a *step inside* the batch it draws from (or delivers
  into) has that end implied by its nesting. The template says which
  (``parent_flow``), and the parent is filled in as that end on every frame --
  a Wort cooling's source is its Brew, a Yeast pitch's destination is its Wort
  cooling. The implied end cannot be changed or cleared, and closing the
  parent closes such a step with it rather than being blocked by it.

Opening a frame writes each attribute's default *start* value as a reading on
the wired tag at ``started_at``; closing writes the default *end* value at
``ended_at`` (and closes any still-open descendants at the same instant,
matching upstream BreweryPi). Moving a boundary later leaves already-written
readings where they are -- they are independent facts, and the frame is only a
window over them.

Attribution: the writes take the acting user's id (None when nobody is signed
in). Readings a frame writes at its boundaries belong to whoever opened or
closed it, and closing a frame closes its open descendants in that person's
name. A change after the fact keeps the original author and records
``updated_by_id``, so nobody is shown as the author of what someone else
changed.

Each function takes an open Session and raises the service exceptions on rule
violations. Callers own the transaction; these functions ``flush`` but never
commit.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import datetime, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from brewerypi.models import (
    Element,
    ElementTemplate,
    EventFrame,
    EventFrameAttribute,
    EventFrameAttributeTemplate,
    EventFrameProperty,
    EventFrameTemplate,
    LookupValue,
    TagValue,
)
from brewerypi.services._validation import clean_str
from brewerypi.services.event_frame_properties import apply_start_properties
from brewerypi.services.event_frame_templates import (
    allowed_flow_templates,
    required_flow_ends,
)
from brewerypi.services.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from brewerypi.services.recalculation import (
    clear_batch,
    recalculate_batch,
)

# Sentinel: distinguishes "leave unchanged" from "set to None" on update.
_UNSET = object()

_ENDS = frozenset(("source", "destination"))


def list_event_frames(
    session: Session,
    element_id: int | None = None,
    event_frame_template_id: int | None = None,
    parent_id: int | None = None,
    open_only: bool = False,
    element_template_id: int | None = None,
    source_event_frame_id: int | None = None,
    destination_event_frame_id: int | None = None,
    site_id: int | None = None,
    closed_only: bool = False,
    top_level_only: bool = False,
    limit: int | None = None,
    offset: int = 0,
    event_frame_template_ids: Collection[int] | None = None,
    property_value: str | None = None,
) -> list[EventFrame]:
    """Return event frames, newest first, optionally filtered.

    ``element_template_id`` narrows to frames on elements instancing that
    template ("every fermentation-vessel batch"), which is how a caller
    populates a source/destination picker. The two flow filters answer the
    other half: what moved out of, or into, a given batch. ``limit`` and
    ``offset`` page through a long history, which is why the order breaks
    ties on id: a page must not repeat or skip a batch.
    ``event_frame_template_ids`` keeps frames of any of those templates --
    several kinds of equipment can each have a "Cleaning" -- and an empty
    collection keeps none. ``property_value`` keeps batches holding that
    list option as a property, on any list: "every Lager batch", brews,
    fermentations and canning runs alike.
    """
    stmt = select(EventFrame).order_by(
        EventFrame.started_at.desc(), EventFrame.id.desc()
    )
    if element_id is not None:
        stmt = stmt.where(EventFrame.element_id == element_id)
    if event_frame_template_id is not None:
        stmt = stmt.where(
            EventFrame.event_frame_template_id == event_frame_template_id
        )
    if event_frame_template_ids is not None:
        stmt = stmt.where(
            EventFrame.event_frame_template_id.in_(
                list(event_frame_template_ids)
            )
        )
    if parent_id is not None:
        stmt = stmt.where(EventFrame.parent_id == parent_id)
    if open_only:
        stmt = stmt.where(EventFrame.ended_at.is_(None))
    if element_template_id is not None:
        stmt = stmt.where(
            EventFrame.element_id.in_(
                select(Element.id).where(
                    Element.element_template_id == element_template_id
                )
            )
        )
    if source_event_frame_id is not None:
        stmt = stmt.where(
            EventFrame.source_event_frame_id == source_event_frame_id
        )
    if destination_event_frame_id is not None:
        stmt = stmt.where(
            EventFrame.destination_event_frame_id
            == destination_event_frame_id
        )
    if site_id is not None:
        stmt = stmt.where(EventFrame.element_id.in_(_site_elements(site_id)))
    if closed_only:
        stmt = stmt.where(EventFrame.ended_at.is_not(None))
    if top_level_only:
        stmt = stmt.where(EventFrame.parent_id.is_(None))
    if property_value is not None:
        stmt = stmt.where(
            EventFrame.id.in_(
                select(EventFrameProperty.event_frame_id)
                .join(
                    LookupValue,
                    EventFrameProperty.lookup_value_id == LookupValue.id,
                )
                .where(LookupValue.name == property_value)
            )
        )
    if offset:
        stmt = stmt.offset(offset)
    if limit is not None:
        stmt = stmt.limit(limit)
    return list(session.scalars(stmt).all())


def _site_elements(site_id: int):
    """The ids of every element at a site, as a subquery."""
    return (
        select(Element.id)
        .join(
            ElementTemplate,
            Element.element_template_id == ElementTemplate.id,
        )
        .where(ElementTemplate.site_id == site_id)
    )


def count_finished_top_level_by_template(
    session: Session, site_id: int
) -> dict[int, int]:
    """How many closed top-level frames a site has, per template.

    Counts in the database rather than loading the history: a site's
    finished batches only ever grow.
    """
    stmt = (
        select(EventFrame.event_frame_template_id, func.count())
        .where(
            EventFrame.element_id.in_(_site_elements(site_id)),
            EventFrame.ended_at.is_not(None),
            EventFrame.parent_id.is_(None),
        )
        .group_by(EventFrame.event_frame_template_id)
    )
    return {template_id: count for template_id, count in session.execute(stmt)}


def get_event_frame(session: Session, event_frame_id: int) -> EventFrame:
    """Return one event frame, or raise NotFoundError."""
    frame = session.get(EventFrame, event_frame_id)
    if frame is None:
        raise NotFoundError(f"no event frame with id {event_frame_id}")
    return frame


def create_event_frame(
    session: Session,
    element_id: int,
    event_frame_template_id: int,
    name: str,
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
    parent_id: int | None = None,
    source_event_frame_id: int | None = None,
    destination_event_frame_id: int | None = None,
    started_by_id: int | None = None,
    properties: Mapping[str, object] | None = None,
) -> EventFrame:
    """Start an event frame on an element.

    ``started_at`` defaults to now (UTC). Leave ``ended_at`` unset for a
    running frame. Writes each attribute's default start value at
    ``started_at``.

    Passing a source and/or destination makes this frame a transfer: beer
    moving out of one batch and into another. Either may be filled in later
    with ``link_transfer``, unless the template requires a source, or the
    batch is entered already finished and it requires a destination. When
    the template carries a ``parent_flow``, the
    parent frame is filled in as that end and only the other is chosen.

    ``properties`` maps the batch type's property names (its brand) to
    values; ``event_frame_properties.apply_start_properties`` says what a
    blank one takes, and why a missing required one refuses the start.
    """
    name = clean_str(name, "name", 45)
    if started_at is None:
        started_at = datetime.now(timezone.utc).replace(tzinfo=None)
    _check_window(started_at, ended_at)
    element = session.get(Element, element_id)
    if element is None:
        raise NotFoundError(f"no element with id {element_id}")
    template = session.get(EventFrameTemplate, event_frame_template_id)
    if template is None:
        raise NotFoundError(
            f"no event frame template with id {event_frame_template_id}"
        )
    if element.element_template_id != template.element_template_id:
        raise ValidationError(
            f"element {element_id} does not instance the event frame "
            f"template's element template ({template.element_template_id})"
        )
    _check_parent(session, element, template, parent_id, started_at, ended_at)
    _check_overlap(session, element, started_at, ended_at)
    source_event_frame_id, destination_event_frame_id = _apply_parent_flow(
        session,
        template,
        parent_id,
        source_event_frame_id,
        destination_event_frame_id,
    )
    _check_transfer_links(
        session,
        None,
        element,
        source_event_frame_id,
        destination_event_frame_id,
        started_at,
        ended_at,
        template=template,
        chosen=_ENDS - {_implied_end(template, parent_id)},
    )
    if source_event_frame_id is None:
        _refuse_missing_end(template, "source", f"{template.name} batches")
    if ended_at is not None and destination_event_frame_id is None:
        _refuse_missing_end(
            template, "destination", f"{template.name} batches"
        )
    frame = EventFrame(
        element_id=element_id,
        event_frame_template_id=event_frame_template_id,
        parent_id=parent_id,
        name=name,
        started_at=started_at,
        ended_at=ended_at,
        source_event_frame_id=source_event_frame_id,
        destination_event_frame_id=destination_event_frame_id,
        started_by_id=started_by_id,
        ended_by_id=started_by_id if ended_at is not None else None,
    )
    session.add(frame)
    session.flush()
    apply_start_properties(session, frame, properties, started_by_id)
    _write_boundary_values(session, frame, "start", started_at, started_by_id)
    if ended_at is not None:
        _write_boundary_values(session, frame, "end", ended_at, started_by_id)
    recalculate_batch(session, frame)
    return frame


def close_event_frame(
    session: Session,
    event_frame_id: int,
    ended_at: datetime | None = None,
    ended_by_id: int | None = None,
    destination_event_frame_id: int | None = None,
) -> EventFrame:
    """Close a running frame, writing its default end values.

    ``ended_at`` defaults to now (UTC). Any still-open descendant frames are
    closed at the same instant (matching upstream), each writing its own end
    values, which also keeps every child within its parent's window.

    Refused while beer is still moving: a batch cannot close while a transfer
    out of (or into) it is still running, and a transfer cannot close after
    the batch it flows through has ended. A transfer that is itself one of the
    descendants being closed here does not block: it ends at this same
    instant, so it still fits.

    Refused too while the batch, or a step closing with it, lacks a
    destination its type requires. ``destination_event_frame_id`` sets this
    batch's own in the same call, which also works when that batch has
    itself closed since: a running batch couldn't be linked to it.
    """
    frame = get_event_frame(session, event_frame_id)
    if frame.ended_at is not None:
        raise ValidationError(
            f"{_batch_label(session, frame)} is already closed."
        )
    if ended_at is None:
        ended_at = datetime.now(timezone.utc).replace(tzinfo=None)
    closing = _open_self_and_descendants(session, frame)
    closing_ids = {open_frame.id for open_frame in closing}
    if (
        destination_event_frame_id is not None
        and destination_event_frame_id != frame.destination_event_frame_id
    ):
        _set_closing_destination(
            session, frame, destination_event_frame_id, ended_at
        )
    for open_frame in closing:
        _check_can_finish(session, open_frame)
    for open_frame in closing:
        _check_window(open_frame.started_at, ended_at)
        _check_overlap(
            session,
            session.get(Element, open_frame.element_id),
            open_frame.started_at,
            ended_at,
            exclude_id=open_frame.id,
        )
        _check_transfer_links(
            session,
            open_frame.id,
            session.get(Element, open_frame.element_id),
            open_frame.source_event_frame_id,
            open_frame.destination_event_frame_id,
            open_frame.started_at,
            ended_at,
        )
        _check_linked_transfers_fit(
            session,
            open_frame,
            open_frame.started_at,
            ended_at,
            closing_ids=closing_ids,
        )
        open_frame.ended_at = ended_at
        open_frame.ended_by_id = ended_by_id
        session.flush()
        _write_boundary_values(
            session, open_frame, "end", ended_at, ended_by_id
        )
        recalculate_batch(
            session, open_frame, (open_frame.started_at, None)
        )
    return frame


def reopen_event_frame(
    session: Session, event_frame_id: int, updated_by_id: int | None = None
) -> EventFrame:
    """Reopen a closed frame (clear ``ended_at``), leaving readings alone
    (its calculated values are worked out again for the wider window).

    Re-runs the overlap and containment guards: reopening extends the window
    to +infinity, which can now collide with a frame started afterwards, push
    a child past a closed parent's end, or -- for a transfer -- run past the
    end of a batch it flows through. Reopening only ever widens a window, so
    transfers pointing *at* this frame always still fit. Values written at the
    old end stay put -- correcting them is the operator's call. Often the
    better fix is ``update_event_frame`` with a corrected ``ended_at``.
    """
    frame = get_event_frame(session, event_frame_id)
    if frame.ended_at is None:
        raise ValidationError(
            f"{_batch_label(session, frame)} is already running."
        )
    _check_overlap(
        session,
        session.get(Element, frame.element_id),
        frame.started_at,
        None,
        exclude_id=frame.id,
    )
    _check_within_parent(session, frame, frame.started_at, None)
    _check_transfer_links(
        session,
        frame.id,
        session.get(Element, frame.element_id),
        frame.source_event_frame_id,
        frame.destination_event_frame_id,
        frame.started_at,
        None,
    )
    frame.ended_at = None
    frame.ended_by_id = None
    frame.updated_by_id = updated_by_id
    session.flush()
    recalculate_batch(session, frame)
    return frame


def update_event_frame(
    session: Session,
    event_frame_id: int,
    name: str | None = None,
    started_at: datetime | None = None,
    ended_at: datetime | None = _UNSET,  # type: ignore[assignment]
    updated_by_id: int | None = None,
) -> EventFrame:
    """Update a frame's name and/or window.

    Moving a boundary re-runs the overlap and containment guards (including
    that children still fit, that this frame still sits inside any batch it
    transfers between, and that every transfer linked to this frame still sits
    inside the new window). Readings already written at the old boundaries
    stay where they are; calculated values are worked out again for the new
    window. Setting an end on a running frame closes it, so that person
    also becomes who ended it.
    """
    frame = get_event_frame(session, event_frame_id)
    before = (frame.name, frame.started_at, frame.ended_at)
    if name is not None:
        frame.name = clean_str(name, "name", 45)
    new_start = frame.started_at if started_at is None else started_at
    new_end = frame.ended_at if ended_at is _UNSET else ended_at
    if started_at is not None or ended_at is not _UNSET:
        _check_window(new_start, new_end)
        _check_overlap(
            session,
            session.get(Element, frame.element_id),
            new_start,
            new_end,
            exclude_id=frame.id,
        )
        _check_within_parent(session, frame, new_start, new_end)
        _check_children_fit(session, frame, new_start, new_end)
        _check_transfer_links(
            session,
            frame.id,
            session.get(Element, frame.element_id),
            frame.source_event_frame_id,
            frame.destination_event_frame_id,
            new_start,
            new_end,
        )
        _check_linked_transfers_fit(session, frame, new_start, new_end)
        if frame.ended_at is None and new_end is not None:
            _check_can_finish(session, frame)
        frame.started_at = new_start
        frame.ended_at = new_end
    if (frame.name, frame.started_at, frame.ended_at) != before:
        frame.updated_by_id = updated_by_id
        if frame.ended_at is None:
            frame.ended_by_id = None
        elif before[2] is None:
            frame.ended_by_id = updated_by_id
    session.flush()
    if (frame.started_at, frame.ended_at) != before[1:]:
        recalculate_batch(session, frame, before[1:])
    return frame


def link_transfer(
    session: Session,
    event_frame_id: int,
    source_event_frame_id: int | None = _UNSET,  # type: ignore[assignment]
    destination_event_frame_id: (
        int | None
    ) = _UNSET,  # type: ignore[assignment]
    updated_by_id: int | None = None,
) -> EventFrame:
    """Set or clear this frame's transfer source and/or destination.

    The destination is routinely set here rather than at creation: a transfer
    often starts before anyone has opened the receiving batch. Pass ``None``
    for either endpoint to clear it; omit it to leave it alone. The full set
    of flow rules is re-checked against whatever the frame ends up with.
    An end the batch must have by now (``required_links``) can be changed
    but not cleared.

    An end implied by the frame's nesting (its template's ``parent_flow``)
    is not a choice: asking to clear it or point it elsewhere is refused, and
    a frame that predates the setting has it filled in here.
    """
    frame = get_event_frame(session, event_frame_id)
    template = session.get(EventFrameTemplate, frame.event_frame_template_id)
    implied = _implied_end(template, frame.parent_id)
    if (implied == "source" and source_event_frame_id is None) or (
        implied == "destination" and destination_event_frame_id is None
    ):
        parent = session.get(EventFrame, frame.parent_id)
        raise ValidationError(
            f"A {template.name}'s {implied} is always the batch it runs "
            f"inside, {_batch_label(session, parent)}. It can't be cleared."
        )
    source = (
        frame.source_event_frame_id
        if source_event_frame_id is _UNSET
        else source_event_frame_id
    )
    destination = (
        frame.destination_event_frame_id
        if destination_event_frame_id is _UNSET
        else destination_event_frame_id
    )
    source, destination = _apply_parent_flow(
        session,
        template, frame.parent_id, source, destination
    )
    _check_transfer_links(
        session,
        frame.id,
        session.get(Element, frame.element_id),
        source,
        destination,
        frame.started_at,
        frame.ended_at,
        template=template,
        chosen={
            role
            for role, new, held in (
                ("source", source, frame.source_event_frame_id),
                ("destination", destination, frame.destination_event_frame_id),
            )
            if new != held and role != implied
        },
    )
    must_have = required_links(session, frame)
    for role, new, held in (
        ("source", source, frame.source_event_frame_id),
        ("destination", destination, frame.destination_event_frame_id),
    ):
        if new is None and held is not None and role in must_have:
            raise ValidationError(
                f"{_batch_label(session, frame)} must keep a {role}. "
                "Choose another one instead of clearing it."
            )
    if (source, destination) != (
        frame.source_event_frame_id,
        frame.destination_event_frame_id,
    ):
        frame.updated_by_id = updated_by_id
    frame.source_event_frame_id = source
    frame.destination_event_frame_id = destination
    session.flush()
    return frame


def required_links(session: Session, frame: EventFrame) -> set[str]:
    """The ends this batch must have by now, as its type stands today.

    A source from the start, a destination once finished. A batch from
    before the rule may still lack one.
    """
    template = session.get(EventFrameTemplate, frame.event_frame_template_id)
    return {
        role
        for role in required_flow_ends(template)
        if role == "source" or frame.ended_at is not None
    }


def needs_destination(session: Session, frame: EventFrame) -> bool:
    """Whether a batch still lacks the destination it needs to finish."""
    template = session.get(EventFrameTemplate, frame.event_frame_template_id)
    return (
        frame.destination_event_frame_id is None
        and "destination" in required_flow_ends(template)
    )


def delete_event_frame(session: Session, event_frame_id: int) -> None:
    """Delete a frame and its child frames.

    Refused while a transfer outside the deleted subtree still points at any
    frame inside it: lineage is the one thing a delete must not quietly
    destroy. Unlink the transfer (or delete it) first. A transfer that lives
    inside the subtree goes with it.

    Tags, their readings (including boundary values written by this frame),
    and the element's attribute wiring are all left untouched -- a frame is a
    window over data it does not own. The one exception is what the
    calculation engine worked out for the frame and its steps: a calculated
    value means nothing without its batch, so it goes.
    """
    frame = get_event_frame(session, event_frame_id)
    blockers = transfers_blocking_delete(session, event_frame_id)
    if blockers:
        first = blockers[0]
        role, linked_frame = blocking_link(session, frame, first)
        linked = (
            "it"
            if linked_frame.id == frame.id
            else _batch_label(session, linked_frame) + ", a step inside it,"
        )
        transfer = _batch_label(session, first)
        message = (
            f"Can't delete {_batch_label(session, frame)}: {transfer} on "
            f"{_element_name(session, first)} has {linked} as its {role}."
        )
        others = len(blockers) - 1
        if others:
            message += (
                f" {others} other batch"
                f"{' is' if others == 1 else 'es are'} linked to it too. "
                "Unlink or delete those batches first."
            )
        else:
            message += f" Unlink or delete {transfer} first."
        raise ConflictError(message)
    for frame_id in _subtree_ids(session, frame.id):
        clear_batch(session, session.get(EventFrame, frame_id))
    session.delete(frame)
    session.flush()


def transfers_blocking_delete(
    session: Session, event_frame_id: int
) -> list[EventFrame]:
    """Transfers that would be orphaned by deleting this frame's subtree.

    Callers preview with this before asking for confirmation, so the refusal
    is visible before the operator commits to the delete rather than after.
    """
    doomed = _subtree_ids(session, event_frame_id)
    return transfers_referencing(session, doomed, exclude_ids=doomed)


def blocking_link(
    session: Session, frame: EventFrame, transfer: EventFrame
) -> tuple[str, EventFrame]:
    """Which end of a delete-blocking transfer is tied to ``frame``.

    Returns the end (``"source"`` or ``"destination"``) and the batch at
    that end: ``frame`` itself, or a step inside it. ``transfer`` must be
    one of ``transfers_blocking_delete(frame.id)``.
    """
    doomed = _subtree_ids(session, frame.id)
    if transfer.source_event_frame_id in doomed:
        role, linked_id = "source", transfer.source_event_frame_id
    else:
        role, linked_id = "destination", transfer.destination_event_frame_id
    return role, session.get(EventFrame, linked_id)


def transfers_referencing(
    session: Session,
    frame_ids: Collection[int],
    exclude_ids: Collection[int] = (),
) -> list[EventFrame]:
    """Return transfer frames pointing at any of ``frame_ids``.

    ``exclude_ids`` drops transfers that are themselves being deleted. Public
    because the same question guards deleting an element (which cascades its
    frames).
    """
    ids = list(frame_ids)
    if not ids:
        return []
    stmt = select(EventFrame).where(
        or_(
            EventFrame.source_event_frame_id.in_(ids),
            EventFrame.destination_event_frame_id.in_(ids),
        )
    )
    excluded = list(exclude_ids)
    if excluded:
        stmt = stmt.where(EventFrame.id.not_in(excluded))
    return list(session.scalars(stmt).all())


def _check_window(
    started_at: datetime, ended_at: datetime | None
) -> None:
    if ended_at is not None and ended_at <= started_at:
        raise ValidationError(
            "The end time must be after the start time."
        )


def _check_parent(
    session: Session,
    element: Element,
    template: EventFrameTemplate,
    parent_id: int | None,
    started_at: datetime,
    ended_at: datetime | None,
) -> None:
    """Enforce the A1 instance mirror and containment for a new frame."""
    if template.parent_id is None:
        if parent_id is not None:
            raise ValidationError(
                "this frame's template is top-level, so the frame must be "
                "top-level (no parent)"
            )
        return
    if parent_id is None:
        raise ValidationError(
            "this frame's template has a parent template, so the frame "
            f"needs a parent frame instancing template {template.parent_id}"
        )
    parent = session.get(EventFrame, parent_id)
    if parent is None:
        raise NotFoundError(f"no event frame with id {parent_id}")
    if parent.event_frame_template_id != template.parent_id:
        raise ValidationError(
            f"parent frame {parent_id} must instance event frame template "
            f"{template.parent_id} (this template's parent template)"
        )
    if element.parent_id != parent.element_id:
        raise ValidationError(
            f"element {element.id} must be a child of the parent frame's "
            f"element ({parent.element_id})"
        )
    _check_contains(session, parent, started_at, ended_at)


def _check_within_parent(
    session: Session,
    frame: EventFrame,
    started_at: datetime,
    ended_at: datetime | None,
) -> None:
    if frame.parent_id is None:
        return
    parent = session.get(EventFrame, frame.parent_id)
    if parent is not None:
        _check_contains(session, parent, started_at, ended_at)


def _check_contains(
    session: Session,
    parent: EventFrame,
    started_at: datetime,
    ended_at: datetime | None,
) -> None:
    """A child's window must sit within its parent's."""
    batch = _batch_label(session, parent)
    if started_at < parent.started_at:
        raise ValidationError(
            f"Can't start before {batch} started: a step runs inside its "
            "batch."
        )
    if parent.ended_at is not None:
        if ended_at is None:
            raise ValidationError(
                f"{batch} is already closed, so a step inside it can't be "
                "left running. Give it an end time."
            )
        if ended_at > parent.ended_at:
            raise ValidationError(
                f"Can't end after {batch} closed: a step runs inside its "
                "batch."
            )


def _check_children_fit(
    session: Session,
    frame: EventFrame,
    started_at: datetime,
    ended_at: datetime | None,
) -> None:
    """Moving a parent's window must not orphan its children."""
    children = session.scalars(
        select(EventFrame).where(EventFrame.parent_id == frame.id)
    ).all()
    for child in children:
        if child.started_at < started_at:
            step = _batch_label(session, child)
            raise ValidationError(
                f"Can't move the start of {_batch_label(session, frame)}: "
                f"{step} on {_element_name(session, child)} starts "
                f"earlier. Move {step} first."
            )
        if ended_at is not None and (
            child.ended_at is None or child.ended_at > ended_at
        ):
            step = _batch_label(session, child)
            raise ValidationError(
                f"Can't move the end of {_batch_label(session, frame)}: "
                f"{step} on {_element_name(session, child)} ends later. "
                f"Move {step} first."
            )


def _check_overlap(
    session: Session,
    element: Element | None,
    started_at: datetime,
    ended_at: datetime | None,
    exclude_id: int | None = None,
) -> None:
    """Single-occupancy elements refuse overlapping frames (any template).

    Touching counts as overlapping: a vessel empties before it fills again,
    so a batch can't end at the very moment the next one starts. Allowing it
    would also put both batches' boundary values (say "Empty" and "Ready to
    fill") on one tag at one instant, inside both windows.
    """
    if element is None:
        return
    element_template = session.get(
        ElementTemplate, element.element_template_id
    )
    if element_template is None or not element_template.exclusive:
        return
    stmt = select(EventFrame).where(
        EventFrame.element_id == element.id,
        # existing ends at or after we start (NULL end = still running)
        or_(
            EventFrame.ended_at.is_(None),
            EventFrame.ended_at >= started_at,
        ),
    )
    if ended_at is not None:
        # ...and existing starts at or before we end
        stmt = stmt.where(EventFrame.started_at <= ended_at)
    if exclude_id is not None:
        stmt = stmt.where(EventFrame.id != exclude_id)
    clash = session.scalars(stmt).first()
    if clash is None:
        return
    batch = _batch_label(session, clash)
    if clash.ended_at is not None and clash.ended_at == started_at:
        raise ConflictError(
            f"{element.name} runs one batch at a time, and {batch} ends "
            "the same second this one would start. Start it later."
        )
    if ended_at is not None and clash.started_at == ended_at:
        raise ConflictError(
            f"{element.name} runs one batch at a time, and {batch} "
            "starts the same second this one would end. End it earlier."
        )
    raise ConflictError(
        f"{element.name} runs one batch at a time, and "
        f"{batch} is on it then."
    )


def _site_id_for_element(
    session: Session, element: Element | None
) -> int | None:
    if element is None:
        return None
    template = session.get(ElementTemplate, element.element_template_id)
    return template.site_id if template is not None else None


def _implied_end(
    template: EventFrameTemplate | None, parent_id: int | None
) -> str | None:
    """Which end of a frame's transfer its nesting implies, if either."""
    if template is None or parent_id is None:
        return None
    return template.parent_flow


def _apply_parent_flow(
    session: Session,
    template: EventFrameTemplate | None,
    parent_id: int | None,
    source_id: int | None,
    destination_id: int | None,
) -> tuple[int | None, int | None]:
    """Fill in the transfer end that the frame's nesting already implies.

    A step that moves beer out of (or into) the batch it sits inside has
    exactly one possible partner at that end, so it is recorded for the
    caller rather than asked for -- and naming any other frame is an error,
    not an override.
    """
    implied = _implied_end(template, parent_id)
    if implied is None:
        return source_id, destination_id
    given = source_id if implied == "source" else destination_id
    if given is not None and given != parent_id:
        parent = session.get(EventFrame, parent_id)
        raise ValidationError(
            f"A {template.name}'s {implied} is always the batch it runs "
            f"inside, {_batch_label(session, parent)}. It can't be changed."
        )
    if implied == "source":
        return parent_id, destination_id
    return source_id, parent_id


def _check_allowed_end(
    session: Session,
    template: EventFrameTemplate,
    role: str,
    endpoint: EventFrame,
) -> None:
    """Refuse linking to a type of batch this template doesn't allow there."""
    allowed = allowed_flow_templates(template, role)
    if not allowed:
        raise ValidationError(
            f"{template.name} batches can't have a {role}. An administrator "
            "can allow one on the batch type."
        )
    if endpoint.event_frame_template_id not in {t.id for t in allowed}:
        names = ", ".join(dict.fromkeys(t.name for t in allowed))
        raise ValidationError(
            f"{_batch_label(session, endpoint)} can't be the {role} of a "
            f"{template.name} batch. Allowed: {names}."
        )


def _refuse_missing_end(
    template: EventFrameTemplate, role: str, who: str
) -> None:
    """Refuse going on without an end, if the template requires it."""
    if role not in required_flow_ends(template):
        return
    names = ", ".join(
        dict.fromkeys(t.name for t in allowed_flow_templates(template, role))
    )
    moment = "start" if role == "source" else "finish"
    raise ValidationError(
        f"{who} can't {moment} without a {role}. Allowed: {names}."
    )


def _check_can_finish(session: Session, frame: EventFrame) -> None:
    """A batch whose type requires a destination needs one to finish."""
    if needs_destination(session, frame):
        _refuse_missing_end(
            session.get(EventFrameTemplate, frame.event_frame_template_id),
            "destination",
            _batch_label(session, frame),
        )


def _set_closing_destination(
    session: Session,
    frame: EventFrame,
    destination_id: int,
    ended_at: datetime,
) -> None:
    """Link the batch a closing one went to, judged as already closed."""
    template = session.get(EventFrameTemplate, frame.event_frame_template_id)
    # Refuses a destination the nesting fixes to another batch.
    source_id, destination_id = _apply_parent_flow(
        session,
        template,
        frame.parent_id,
        frame.source_event_frame_id,
        destination_id,
    )
    _check_window(frame.started_at, ended_at)
    _check_transfer_links(
        session,
        frame.id,
        session.get(Element, frame.element_id),
        source_id,
        destination_id,
        frame.started_at,
        ended_at,
        template=template,
        chosen={"destination"} - {_implied_end(template, frame.parent_id)},
    )
    frame.source_event_frame_id = source_id
    frame.destination_event_frame_id = destination_id


def _check_transfer_links(
    session: Session,
    frame_id: int | None,
    element: Element | None,
    source_id: int | None,
    destination_id: int | None,
    started_at: datetime,
    ended_at: datetime | None,
    template: EventFrameTemplate | None = None,
    chosen: Collection[str] = (),
) -> None:
    """Enforce the flow rules for a frame's source/destination links.

    ``chosen`` names the ends being linked now, which must be of a batch
    type ``template`` allows. The rest are already recorded, or implied by
    the nesting, and aren't held to that.
    """
    if source_id is not None and source_id == destination_id:
        raise ValidationError(
            "The source and destination must be different batches."
        )
    site_id = _site_id_for_element(session, element)
    for role, endpoint_id in (
        ("source", source_id),
        ("destination", destination_id),
    ):
        if endpoint_id is None:
            continue
        if frame_id is not None and endpoint_id == frame_id:
            raise ValidationError(
                f"A batch can't be its own {role}."
            )
        endpoint = session.get(EventFrame, endpoint_id)
        if endpoint is None:
            raise NotFoundError(f"no event frame with id {endpoint_id}")
        endpoint_site = _site_id_for_element(
            session, session.get(Element, endpoint.element_id)
        )
        if site_id is not None and endpoint_site != site_id:
            raise ValidationError(
                f"{_batch_label(session, endpoint)} is at another site. "
                "Beer can't move between sites."
            )
        # Before the times: moving a batch's times wouldn't help.
        if role in chosen:
            _check_allowed_end(session, template, role, endpoint)
        _check_transfer_fits(session, endpoint, role, started_at, ended_at)


def _check_transfer_fits(
    session: Session,
    endpoint: EventFrame,
    role: str,
    started_at: datetime,
    ended_at: datetime | None,
) -> None:
    """A transfer's window must sit inside the batch it flows through.

    An open endpoint runs to +infinity, so it constrains only the start; an
    open transfer runs to +infinity too, so it needs an open endpoint.
    """
    batch = _batch_label(session, endpoint)
    if started_at < endpoint.started_at:
        raise ValidationError(
            f"Can't start before {batch} started: a {role} must already "
            "be running when beer moves."
        )
    if endpoint.ended_at is None:
        return
    if ended_at is None:
        raise ValidationError(
            f"{batch} is already closed, so a batch with it as its "
            f"{role} can't be left running. Give it an end time."
        )
    if ended_at > endpoint.ended_at:
        raise ValidationError(
            f"Can't end after {batch} closed: a {role} must stay open "
            "until beer stops moving."
        )


def _check_linked_transfers_fit(
    session: Session,
    frame: EventFrame,
    started_at: datetime,
    ended_at: datetime | None,
    closing_ids: Collection[int] = (),
) -> None:
    """Moving or closing a batch must not strand a transfer through it.

    ``closing_ids`` names frames being closed in the same call (a batch and
    its open steps). A transfer among them will end at ``ended_at`` too, so
    it is judged as already closed there rather than as still running.
    """
    for transfer in transfers_referencing(session, [frame.id], [frame.id]):
        transfer_ended_at = transfer.ended_at
        if transfer_ended_at is None and transfer.id in closing_ids:
            transfer_ended_at = ended_at
        if ended_at is not None and transfer_ended_at is None:
            batch = _batch_label(session, frame)
            running = _batch_label(session, transfer)
            raise ConflictError(
                f"Can't close {batch} yet: {running} on "
                f"{_element_name(session, transfer)} is still running. "
                f"Close {running} first, then close {batch}."
            )
        if transfer.started_at < started_at:
            moving = _batch_label(session, transfer)
            raise ValidationError(
                f"Can't move the start of {_batch_label(session, frame)}: "
                f"{moving} on {_element_name(session, transfer)} starts "
                f"earlier. Move {moving} first."
            )
        if (
            ended_at is not None
            and transfer_ended_at is not None
            and transfer_ended_at > ended_at
        ):
            moving = _batch_label(session, transfer)
            raise ValidationError(
                f"Can't move the end of {_batch_label(session, frame)}: "
                f"{moving} on {_element_name(session, transfer)} ends "
                f"later. Move {moving} first."
            )


def _batch_label(session: Session, frame: EventFrame) -> str:
    """A batch as staff know it: its type and name, as configured."""
    template = session.get(EventFrameTemplate, frame.event_frame_template_id)
    return f'{template.name} "{frame.name}"'


def _element_name(session: Session, frame: EventFrame) -> str:
    """The equipment a batch runs on, as configured."""
    return session.get(Element, frame.element_id).name


def _subtree_ids(session: Session, frame_id: int) -> set[int]:
    """The frame's id plus every descendant's (containment, not flow)."""
    ids = {frame_id}
    frontier = [frame_id]
    while frontier:
        children = [
            child_id
            for child_id in session.scalars(
                select(EventFrame.id).where(
                    EventFrame.parent_id.in_(frontier)
                )
            ).all()
            if child_id not in ids
        ]
        if not children:
            break
        ids.update(children)
        frontier = children
    return ids


def _open_self_and_descendants(
    session: Session, frame: EventFrame
) -> list[EventFrame]:
    """The frame plus every still-open descendant, parents first."""
    found = [frame]
    frontier = [frame.id]
    while frontier:
        children = session.scalars(
            select(EventFrame).where(
                EventFrame.parent_id.in_(frontier),
                EventFrame.ended_at.is_(None),
            )
        ).all()
        if not children:
            break
        found.extend(children)
        frontier = [child.id for child in children]
    return found


def _write_boundary_values(
    session: Session,
    frame: EventFrame,
    which: str,
    at: datetime,
    recorded_by_id: int | None,
) -> list[TagValue]:
    """Write the template's default start/end values as readings.

    Resolves frame -> element -> wiring -> tag. Attributes with no default
    configured, or with no wiring on the element (no tag area), are skipped.
    """
    templates = session.scalars(
        select(EventFrameAttributeTemplate).where(
            EventFrameAttributeTemplate.event_frame_template_id
            == frame.event_frame_template_id,
            EventFrameAttributeTemplate.is_property.is_(False),
        )
    ).all()
    written: list[TagValue] = []
    for template in templates:
        if which == "start":
            value = template.default_start_value
            lookup_value_id = template.default_start_lookup_value_id
        else:
            value = template.default_end_value
            lookup_value_id = template.default_end_lookup_value_id
        if value is None and lookup_value_id is None:
            continue
        wiring = session.scalars(
            select(EventFrameAttribute).where(
                EventFrameAttribute.element_id == frame.element_id,
                EventFrameAttribute.event_frame_attribute_template_id
                == template.id,
            )
        ).first()
        if wiring is None:
            continue
        reading = TagValue(
            tag_id=wiring.tag_id,
            observed_at=at,
            value=value,
            lookup_value_id=lookup_value_id,
            recorded_by_id=recorded_by_id,
        )
        session.add(reading)
        written.append(reading)
    if written:
        session.flush()
    return written


def event_frame_reading_count(
    session: Session, event_frame_id: int, tag_id: int
) -> int:
    """Count readings on a tag inside a frame's window (a frame IS a lens)."""
    frame = get_event_frame(session, event_frame_id)
    stmt = (
        select(func.count())
        .select_from(TagValue)
        .where(
            TagValue.tag_id == tag_id,
            TagValue.observed_at >= frame.started_at,
        )
    )
    if frame.ended_at is not None:
        stmt = stmt.where(TagValue.observed_at <= frame.ended_at)
    return session.scalar(stmt) or 0
