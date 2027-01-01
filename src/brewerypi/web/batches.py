"""Viewing batches: what is running, and what has run.

Changing them lives in ``batch_actions``. Entering several measurements
at once is here, because a refused save brings back these same pages (see
``entry``).

Every page checks the row its address names with ``access.check``, and every
list keeps only what the signed-in user may read, so another company's ids
look exactly like ids that don't exist.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from brewerypi import access, services
from brewerypi.identity import CurrentUser
from brewerypi.models import (
    Area,
    Element,
    ElementTemplate,
    Enterprise,
    EventFrame,
    EventFrameTemplate,
    Site,
    Tag,
)
from brewerypi.serializers import event_frame_dict
from brewerypi.services import (
    NotFoundError,
    PermissionDeniedError,
    ServiceError,
    ValidationError,
)
from brewerypi.timezones import (
    resolve_timezone,
    zone_for_element,
    zone_for_frame,
)
from brewerypi.web.auth import signed_in_user
from brewerypi.web.batch_actions import linkable_ends
from brewerypi.web.entry import (
    entry_form,
    form_fields,
    form_time,
    record_entries,
    typed_values,
)
from brewerypi.web.forms import (
    OUT_OF_DATE,
    future_warning,
    mint_token,
    operable,
    readable,
    spend_token,
    time_typed,
    unaccepted,
)
from brewerypi.web.measurement_views import (
    batch_url,
    may_configure,
    narrowed,
    view_choice,
)
from brewerypi.web.measurements import (
    areas_with_measurements,
    element_measurements,
    property_text,
)
from brewerypi.web.navigation import (
    HOME,
    batch_label,
    batch_trail,
    here,
    trail,
)
from brewerypi.web.properties import (
    changed_properties,
    property_rows,
    save_properties,
)
from brewerypi.web.rendering import elapsed, page
from brewerypi.web.steps import (
    action_label,
    attach_groups,
    entry_tags,
    measurement_groups,
    run_action,
    step_rows,
)

#: How many finished batches a page lists before offering older ones.
PAGE_SIZE = 25


def _batch(session: Session, frame: EventFrame) -> dict:
    """A batch as the pages show it: the serialized row plus its context."""
    batch_type = session.get(EventFrameTemplate, frame.event_frame_template_id)
    until = frame.ended_at or datetime.now(timezone.utc).replace(tzinfo=None)
    row = event_frame_dict(session, frame)
    places = services.property_decimal_places(
        session, frame.event_frame_template_id
    )
    return {
        **row,
        "type_name": batch_type.name if batch_type is not None else "Batch",
        "elapsed": elapsed(frame.started_at, until),
        "labels": [
            property_text(value, places.get(name))
            for name, value in row["properties"].items()
        ],
    }


def _nested(batches: list[dict]) -> list[dict]:
    """Put each batch under its parent, oldest step first.

    A batch whose parent isn't in the list stays at the top: the parent is
    out of the user's sight, or this list simply doesn't include it.
    """
    by_id = {b["id"]: {**b, "steps": []} for b in batches}
    roots = []
    for batch in by_id.values():
        parent = by_id.get(batch["parent_id"])
        if parent is not None:
            parent["steps"].append(batch)
        else:
            roots.append(batch)
    for batch in by_id.values():
        batch["steps"].sort(key=lambda b: b["started_at"])
    return sorted(roots, key=lambda b: b["element_name"] or "")


def _finished(
    session: Session, user: CurrentUser, page_number: int, **filters
) -> tuple[list[dict], bool]:
    """One page of finished batches, newest first, and whether more remain."""
    frames = services.list_event_frames(
        session,
        closed_only=True,
        limit=PAGE_SIZE + 1,
        offset=(page_number - 1) * PAGE_SIZE,
        **filters,
    )
    has_older = len(frames) > PAGE_SIZE
    shown = access.visible(session, user, frames[:PAGE_SIZE])
    return [_batch(session, f) for f in shown], has_older


def _top_level_types(session: Session, site_id: int) -> dict[int, str]:
    """The site's top-level batch types, by template id, with their names.

    Steps are left out: a step is shown inside its batch, so filtering on
    it would hide the batch it belongs to.
    """
    rows = session.execute(
        select(EventFrameTemplate.id, EventFrameTemplate.name)
        .join(ElementTemplate)
        .where(
            ElementTemplate.site_id == site_id,
            EventFrameTemplate.parent_id.is_(None),
        )
    )
    return {template_id: name for template_id, name in rows}


def _type_filter(
    path: str,
    key: str,
    names: set[str],
    counts: dict[str, int],
    selected: str | None,
) -> list[dict]:
    """The buttons that filter a list by batch type.

    ``key`` is the list's address parameter. Every type in ``names`` gets a
    button, at 0 when the list holds none of it, so the choice doesn't
    depend on what happens to be running. Choosing a type starts paging
    over. Empty when the site has only one type to choose.
    """
    if len(names) < 2 and selected is None:
        return []

    def href(value: str | None) -> str:
        query = urlencode({key: value}) if value is not None else ""
        return path + (f"?{query}" if query else "")

    buttons = [
        {
            "name": "All",
            "count": sum(counts.values()),
            "href": href(None),
            "on": selected is None,
        }
    ]
    for name in sorted(names):
        buttons.append(
            {
                "name": name,
                "count": counts.get(name, 0),
                "href": href(name),
                "on": name == selected,
            }
        )
    return buttons


def _count_by_name(counts: dict[int, int], names: dict[int, str]):
    """Fold per-template counts into per-name ones."""
    by_name: dict[str, int] = {}
    for template_id, count in counts.items():
        name = names[template_id]
        by_name[name] = by_name.get(name, 0) + count
    return by_name


def _busy(elements: list[Element], running_ids: set[int]) -> set[int]:
    """Equipment that is running a batch, or holds equipment that is."""
    parent_of = {e.id: e.parent_id for e in elements}
    busy: set[int] = set()
    for element_id in running_ids:
        while element_id is not None and element_id not in busy:
            busy.add(element_id)
            element_id = parent_of.get(element_id)
    return busy


def _site_busy(session: Session, site_id: int) -> set[int]:
    """Every busy element at a site, by the rule in :func:`_busy`.

    Uses every element and open batch at the site, seen or not: whether a
    vessel is free doesn't depend on who is looking.
    """
    running_ids = {
        f.element_id
        for f in services.list_event_frames(
            session, site_id=site_id, open_only=True
        )
    }
    return _busy(services.list_elements(session, site_id=site_id), running_ids)


def _chips(elements: list[Element], busy: set[int]) -> list[dict]:
    return [
        {"id": e.id, "name": e.name, "busy": e.id in busy} for e in elements
    ]


def _areas_of(session: Session, site_id: int) -> dict[int, str | None]:
    """The name of the area each element at a site sits in, by element id.

    An element's own area is where its readings are stored, which may not
    be set. Then it is its parent's; then, for equipment such as a
    brewhouse that only holds other equipment, the one everything inside
    it shares. Nothing to go on, or a disagreement, is None.
    """
    elements = services.list_elements(session, site_id=site_id)
    by_id = {e.id: e for e in elements}
    names = {
        area.id: area.name
        for area in session.scalars(
            select(Area).where(Area.site_id == site_id)
        )
    }
    inside: dict[int, set[int]] = {}
    for element in elements:
        if element.tag_area_id is None:
            continue
        parent = by_id.get(element.parent_id)
        while parent is not None:
            inside.setdefault(parent.id, set()).add(element.tag_area_id)
            parent = by_id.get(parent.parent_id)

    def area_id(element: Element) -> int | None:
        above: Element | None = element
        while above is not None:
            if above.tag_area_id is not None:
                return above.tag_area_id
            above = by_id.get(above.parent_id)
        held = inside.get(element.id, set())
        return next(iter(held)) if len(held) == 1 else None

    return {e.id: names.get(area_id(e)) for e in elements}


def _by_area(
    items: list[dict], key: str, area_of: dict[int, str | None]
) -> list[dict]:
    """Group rows by the area of the element ``key`` names, in name order.

    Rows keep their order; those with no area come last.
    """
    groups: dict[str | None, list[dict]] = {}
    for item in items:
        groups.setdefault(area_of.get(item[key]), []).append(item)
    return [
        {"name": name or "No area set", "items": groups[name]}
        for name in sorted(groups, key=lambda n: (n is None, n or ""))
    ]


def _top_level_equipment(
    session: Session, user: CurrentUser, site: Site
) -> list[dict]:
    """The site's top-level equipment, saying what is busy.

    Equipment inside other equipment is reached from its parent's page.
    Ordered by kind, then name, so an area's fermenters stay together.
    """
    elements = [
        e
        for e in access.visible(
            session, user, services.list_elements(session, site_id=site.id)
        )
        if e.parent_id is None
    ]
    elements.sort(key=lambda e: (e.element_template.name, e.name))
    return _chips(elements, _site_busy(session, site.id))


def create_router(session_factory: Callable[[], Session]) -> APIRouter:
    """Build the batch pages over the given database."""
    router = APIRouter()

    @router.get("/")
    def home(
        request: Request, user: CurrentUser = Depends(signed_in_user)
    ):
        with session_factory() as session:
            enterprises = access.visible(
                session,
                user,
                session.scalars(select(Enterprise).order_by(Enterprise.name)),
            )
            sites = access.visible(
                session,
                user,
                session.scalars(select(Site).order_by(Site.name)),
            )
            companies = [
                {
                    "name": enterprise.name,
                    "sites": [
                        {
                            "id": site.id,
                            "name": site.name,
                            "running": len(
                                services.list_event_frames(
                                    session,
                                    site_id=site.id,
                                    open_only=True,
                                    top_level_only=True,
                                )
                            ),
                        }
                        for site in sites
                        if site.enterprise_id == enterprise.id
                    ],
                }
                for enterprise in enterprises
            ]
            return page(request, "home.html", companies=companies)

    def _finished_counts(
        session: Session, site_id: int
    ) -> tuple[dict[int, str], dict[str, int]]:
        """The site's batch type names by id, and finished counts by name.

        Counted without access.visible: reading a site means reading every
        batch at it, because access is decided per site.
        """
        per_template = services.count_finished_top_level_by_template(
            session, site_id
        )
        names = _top_level_types(session, site_id)
        for template_id in per_template:
            if template_id not in names:
                names[template_id] = session.get(
                    EventFrameTemplate, template_id
                ).name
        return names, _count_by_name(per_template, names)

    @router.get("/sites/{site_id}")
    def site_page(
        request: Request,
        site_id: int,
        running_type: str | None = Query(None, alias="running"),
        user: CurrentUser = Depends(signed_in_user),
    ):
        running_type = running_type or None
        with session_factory() as session:
            site = readable(session, user, Site, site_id)
            running = [
                _batch(session, f)
                for f in access.visible(
                    session,
                    user,
                    services.list_event_frames(
                        session, site_id=site.id, open_only=True
                    ),
                )
            ]
            # Only top-level batches are counted and filtered: a step is
            # shown inside its batch, so filtering on it would hide the
            # batch it belongs to.
            nested = _nested(running)
            running_counts: dict[str, int] = {}
            for batch in nested:
                name = batch["type_name"]
                running_counts[name] = running_counts.get(name, 0) + 1
            names, finished_counts = _finished_counts(session, site.id)
            area_of = _areas_of(session, site.id)
            return page(
                request,
                "site.html",
                crumbs=[HOME, {"name": site.name}],
                site=site,
                timezone=resolve_timezone(session, site),
                running=_by_area(
                    [
                        b
                        for b in nested
                        if running_type is None
                        or b["type_name"] == running_type
                    ],
                    "element_id",
                    area_of,
                ),
                running_type=running_type,
                running_filter=_type_filter(
                    f"/sites/{site.id}",
                    "running",
                    set(names.values()) | set(running_counts),
                    running_counts,
                    running_type,
                ),
                equipment=_by_area(
                    _top_level_equipment(session, user, site), "id", area_of
                ),
                areas=areas_with_measurements(session, user, site),
                may_configure=may_configure(session, user, site),
                finished_count=sum(finished_counts.values()),
            )

    @router.get("/sites/{site_id}/finished")
    def finished_page(
        request: Request,
        site_id: int,
        page_number: int = Query(1, alias="page", ge=1),
        finished_type: str | None = Query(None, alias="type"),
        user: CurrentUser = Depends(signed_in_user),
    ):
        finished_type = finished_type or None
        with session_factory() as session:
            site = readable(session, user, Site, site_id)
            names, finished_counts = _finished_counts(session, site.id)
            finished, has_older = _finished(
                session,
                user,
                page_number,
                site_id=site.id,
                top_level_only=True,
                event_frame_template_ids=(
                    None
                    if finished_type is None
                    else [i for i, n in names.items() if n == finished_type]
                ),
            )
            return page(
                request,
                "finished.html",
                crumbs=[
                    HOME,
                    {"href": f"/sites/{site.id}", "name": site.name},
                    {"name": "Finished batches"},
                ],
                site=site,
                timezone=resolve_timezone(session, site),
                finished=finished,
                finished_type=finished_type,
                finished_filter=_type_filter(
                    f"/sites/{site.id}/finished",
                    "type",
                    set(names.values()),
                    finished_counts,
                    finished_type,
                ),
                page_number=page_number,
                has_older=has_older,
                # Paging keeps the filter, so Older doesn't lose your place.
                paging_query=(
                    {"type": finished_type} if finished_type else {}
                ),
            )

    @router.get("/equipment/{element_id}")
    def equipment_page(
        request: Request,
        element_id: int,
        page_number: int = Query(1, alias="page", ge=1),
        user: CurrentUser = Depends(signed_in_user),
    ):
        with session_factory() as session:
            element = readable(session, user, Element, element_id)
            return _equipment_view(
                request, session, user, element, page_number
            )

    @router.post("/equipment/{element_id}/readings")
    def record_equipment_readings(
        request: Request,
        element_id: int,
        fields: dict = Depends(form_fields),
        user: CurrentUser = Depends(signed_in_user),
    ):
        with session_factory() as session:
            element = operable(session, user, Element, element_id)
            tags = [
                session.get(Tag, m["id"])
                for m in element_measurements(session, element)
            ]

            def again(status_code: int = 200, **notice):
                entry = _typed_entry(request, session, element, tags, fields)
                return _equipment_view(
                    request,
                    session,
                    user,
                    element,
                    entry=entry(**notice),
                    status_code=status_code,
                )

            return _record(
                request,
                session,
                tags,
                fields,
                zone_for_element(session, element),
                None,
                None,
                again,
                lambda done, section: (
                    f"/equipment/{element_id}?done={done}#{section}"
                ),
            )

    @router.get("/batches/{batch_id}")
    def batch_page(
        request: Request,
        batch_id: int,
        view: str = Query(""),
        user: CurrentUser = Depends(signed_in_user),
    ):
        with session_factory() as session:
            frame = readable(session, user, EventFrame, batch_id)
            return _batch_view(request, session, user, frame, view=view)

    @router.post("/batches/{batch_id}/view")
    def switch_view(
        request: Request,
        batch_id: int,
        fields: dict = Depends(form_fields),
        user: CurrentUser = Depends(signed_in_user),
    ):
        """Change a running batch's view without losing what was typed.

        Saves nothing, so it takes no pass. With nothing typed, it is the
        page's own address, which reloads and goes Back like any other.
        """
        with session_factory() as session:
            frame = operable(session, user, EventFrame, batch_id)
            view = fields.get("show", "")
            plain = RedirectResponse(
                batch_url(batch_id, view, section="measurements"),
                status_code=303,
            )
            if frame.ended_at is not None:
                return plain
            tags, _ = entry_tags(
                session, measurement_groups(session, user, frame)
            )
            changed = changed_properties(session, frame, fields)
            if not (
                changed
                or any(v.strip() for v in typed_values(fields, tags).values())
                or time_typed(
                    fields.get("observed_at", ""),
                    fields.get("observed_at_exact", ""),
                    zone_for_frame(session, frame),
                )
            ):
                return plain
            element = session.get(Element, frame.element_id)
            entry = _typed_entry(
                request, session, element, tags, fields, changed
            )
            return _batch_view(
                request, session, user, frame, entry=entry(), view=view
            )

    @router.post("/batches/{batch_id}/readings")
    def record_batch_readings(
        request: Request,
        batch_id: int,
        fields: dict = Depends(form_fields),
        user: CurrentUser = Depends(signed_in_user),
    ):
        with session_factory() as session:
            frame = operable(session, user, EventFrame, batch_id)
            if frame.ended_at is not None:
                # Its form is gone: most likely closed in another tab.
                return RedirectResponse(
                    f"/batches/{batch_id}", status_code=303
                )
            tags, frames = entry_tags(
                session, measurement_groups(session, user, frame)
            )
            element = session.get(Element, frame.element_id)
            changed = changed_properties(session, frame, fields)
            view = fields.get("view", "")

            def again(status_code: int = 200, **notice):
                entry = _typed_entry(
                    request, session, element, tags, fields, changed
                )
                return _batch_view(
                    request,
                    session,
                    user,
                    frame,
                    entry=entry(**notice),
                    status_code=status_code,
                    view=view,
                )

            return _record(
                request,
                session,
                tags,
                fields,
                zone_for_frame(session, frame),
                frames,
                frame,
                again,
                lambda done, section: batch_url(batch_id, view, done, section),
                changed,
            )

    @router.post("/batches/{batch_id}/properties")
    def save_batch_properties(
        request: Request,
        batch_id: int,
        fields: dict = Depends(form_fields),
        user: CurrentUser = Depends(signed_in_user),
    ):
        """A finished batch's properties: all its page still takes."""
        with session_factory() as session:
            frame = operable(session, user, EventFrame, batch_id)
            element = session.get(Element, frame.element_id)
            changed = changed_properties(session, frame, fields)
            view = fields.get("view", "")

            def again(status_code: int = 200, **notice):
                entry = _typed_entry(
                    request, session, element, [], fields, changed
                )
                return _batch_view(
                    request,
                    session,
                    user,
                    frame,
                    entry=entry(**notice),
                    status_code=status_code,
                    view=view,
                )

            if not spend_token(request, fields.get("token", "")):
                return again(409, error=OUT_OF_DATE)
            if not changed:
                return again(400, error="Nothing has changed.")
            errors = save_properties(session, frame, changed)
            if errors:
                session.rollback()
                return again(400, property_errors=errors)
            session.commit()
            return RedirectResponse(
                batch_url(batch_id, view, "properties_saved", "properties"),
                status_code=303,
            )

    @router.post("/batches/{batch_id}/steps")
    def run_batch_step(
        request: Request,
        batch_id: int,
        fields: dict = Depends(form_fields),
        user: CurrentUser = Depends(signed_in_user),
    ):
        with session_factory() as session:
            frame = operable(session, user, EventFrame, batch_id)
            if frame.ended_at is not None:
                # Its steps' buttons are gone: closed in another tab.
                return RedirectResponse(
                    f"/batches/{batch_id}", status_code=303
                )
            action = fields.get("action", "")
            label = action_label(session, frame, action)
            zone = zone_for_frame(session, frame)
            tags, frames = entry_tags(
                session, measurement_groups(session, user, frame)
            )
            element = session.get(Element, frame.element_id)
            changed = changed_properties(session, frame, fields)
            view = fields.get("view", "")

            def again(status_code: int = 200, **notice):
                entry = _typed_entry(
                    request, session, element, tags, fields, changed
                )
                return _batch_view(
                    request,
                    session,
                    user,
                    frame,
                    entry=entry(action=action, label=label, **notice),
                    status_code=status_code,
                    view=view,
                )

            if not spend_token(request, fields.get("token", "")):
                return again(409, error=OUT_OF_DATE)
            try:
                when = form_time(fields, zone, "")
            except ValidationError as exc:
                return again(400, error=str(exc))
            # Whatever was typed saves with the press, all or nothing, at
            # the step's own instant.
            errors, error, warnings = record_entries(
                session, tags, fields, zone, frames, frame, required=False,
                when=when,
            )
            # Before the step, which may take its brand from this batch.
            property_errors = save_properties(session, frame, changed)
            if errors or error or property_errors:
                session.rollback()
                return again(
                    400,
                    errors=errors,
                    error=error,
                    property_errors=property_errors,
                )
            recorded = bool(
                [v for v in typed_values(fields, tags).values() if v.strip()]
            )
            try:
                done, more = run_action(session, user, frame, action, when)
            except (NotFoundError, PermissionDeniedError):
                raise
            except ServiceError as exc:
                session.rollback()
                return again(400, error=str(exc))
            for warning in [*future_warning(when, "That time"), *more]:
                if warning not in warnings:
                    warnings.append(warning)
            # The key names the press as well, so accepting a warning for
            # one button doesn't accept it for another.
            if warnings and unaccepted(
                [action, *warnings], fields.get("accepted", "")
            ):
                session.rollback()
                return again(warnings=warnings)
            session.commit()
            notice = f"step_{done}"
            if changed:
                notice += "_saved"
            elif recorded:
                notice += "_recorded"
            return RedirectResponse(
                batch_url(batch_id, view, notice, "steps"),
                status_code=303,
            )

    return router


def _record(
    request,
    session,
    tags,
    fields,
    zone,
    frames,
    own,
    again,
    done_url,
    changed=None,
):
    """Save a page's several-measurements form, or bring the page back.

    ``frames`` names the batch each tag's reading is for, ``own`` the
    page's batch (see ``entry.record_entries``). ``changed`` is the
    properties of ``own`` the form changed: they save with the readings,
    all or nothing, and need no reading or time beside them. ``done_url``
    gives the page to go to from what was done and the section to show.
    """
    if not spend_token(request, fields.get("token", "")):
        return again(409, error=OUT_OF_DATE)
    recorded = any(v.strip() for v in typed_values(fields, tags).values())
    errors, error, warnings = {}, None, []
    if recorded or not changed:
        errors, error, warnings = record_entries(
            session, tags, fields, zone, frames, own
        )
    property_errors = save_properties(session, own, changed) if changed else {}
    if errors or error or property_errors:
        session.rollback()
        notice = {"property_errors": property_errors} if changed else {}
        return again(400, errors=errors, error=error, **notice)
    if unaccepted(warnings, fields.get("accepted", "")):
        session.rollback()
        return again(warnings=warnings)
    session.commit()
    if not changed:
        done = ("readings_recorded", "measurements")
    elif recorded:
        done = ("properties_recorded", "properties")
    else:
        done = ("properties_saved", "properties")
    return RedirectResponse(done_url(*done), status_code=303)


def _typed_entry(request, session, element, tags, fields, changed=None):
    """The form as it was sent, ready to be shown again with a notice."""
    zone = zone_for_element(session, element)

    def entry(**notice) -> dict:
        return entry_form(
            request,
            zone,
            values=typed_values(fields, tags),
            observed_at=fields.get("observed_at", ""),
            observed_at_exact=fields.get("observed_at_exact", ""),
            properties=changed,
            **notice,
        )

    return entry


def _equipment_view(
    request: Request,
    session: Session,
    user: CurrentUser,
    element: Element,
    page_number: int = 1,
    entry: dict | None = None,
    status_code: int = 200,
):
    """A piece of equipment's page, with its measurement form as given."""
    template = session.get(ElementTemplate, element.element_template_id)
    site = session.get(Site, template.site_id)
    zone = resolve_timezone(session, site)
    running = [
        _batch(session, f)
        for f in services.list_event_frames(
            session, element_id=element.id, open_only=True
        )
    ]
    finished, has_older = _finished(
        session, user, page_number, element_id=element.id
    )
    children = access.visible(
        session,
        user,
        services.list_elements(session, parent_id=element.id),
    )
    measurements = element_measurements(session, element)
    if entry is None and measurements:
        entry = entry_form(request, zone)
    return page(
        request,
        "equipment.html",
        status_code=status_code,
        element=element,
        kind=template.name,
        site=site,
        crumbs=here(trail(session, element)),
        inside=_chips(children, _site_busy(session, site.id)),
        measurements=measurements,
        entry=entry,
        timezone=zone,
        running=running,
        finished=finished,
        page_number=page_number,
        has_older=has_older,
        # Only offer what the overlap rule would let through; the
        # service still decides. A brewhouse runs several at once.
        start_types=(
            services.list_event_frame_templates(session, template.id)
            if template.exclusive is False or not running
            else []
        ),
    )


def _has_boxes(groups: list[dict]) -> bool:
    """Whether any of these measurements is entered by hand."""
    return any(
        m["tag_id"] is not None and not m["calculated"]
        for g in groups
        for m in g["measurements"]
    )


def _batch_view(
    request: Request,
    session: Session,
    user: CurrentUser,
    frame: EventFrame,
    entry: dict | None = None,
    status_code: int = 200,
    view: str = "",
):
    """A batch's page, with its one form as given.

    While the batch runs, the form holds its properties' boxes, its
    measurements' boxes, its steps' Start and Finish buttons, and the boxes
    of each running step under it, with one time for all the readings. A
    finished batch's form holds only its properties.

    ``view`` is the measurement view asked for (see ``view_choice``). It
    narrows the batch's own measurements; its steps have their own views,
    on their own pages, and show everything here.
    """
    element = session.get(Element, frame.element_id)
    template = session.get(ElementTemplate, element.element_template_id)
    site = session.get(Site, template.site_id)
    zone = resolve_timezone(session, site)

    def related(frames: list[EventFrame]) -> list[dict]:
        return [
            _batch(session, f) for f in access.visible(session, user, frames)
        ]

    def one(frame_id: int | None) -> dict | None:
        found = related(
            [session.get(EventFrame, frame_id)] if frame_id else []
        )
        return found[0] if found else None

    groups = measurement_groups(session, user, frame)
    steps = step_rows(session, user, frame)
    attach_groups(session, steps, groups)
    own = [g for g in groups if g["step_id"] is None]
    under_steps = [g for g in groups if g["step_id"] is not None]
    chosen, view_buttons = view_choice(session, frame, view)
    properties = property_rows(
        session, frame, entry["properties"] if entry else None
    )
    has_property_boxes = any(p["box"] is not None for p in properties)
    # Readings are entered while the batch runs; a finished one's are
    # corrected one at a time, from See all.
    timed = frame.ended_at is None and bool(
        steps or _has_boxes(own + under_steps)
    )
    if entry is None and (timed or has_property_boxes):
        entry = entry_form(request, zone)
    own = narrowed(own, chosen, entry)
    return page(
        request,
        "batch.html",
        status_code=status_code,
        crumbs=here(batch_trail(session, frame)),
        label=batch_label(session, frame),
        batch=_batch(session, frame),
        properties=properties,
        has_property_boxes=has_property_boxes,
        # Reopening is one press, so a finished batch's page carries the
        # pass for it.
        token=mint_token(request) if frame.ended_at is not None else "",
        own=own,
        view=view,
        view_buttons=view_buttons if own else [],
        manage_views=(
            f"/sites/{site.id}/views#type-{frame.event_frame_template_id}"
            if own and may_configure(session, user, site)
            else None
        ),
        # ``form`` is the page's form; ``entry`` the same one while the
        # batch takes readings, so nothing else shows boxes or buttons.
        form=entry,
        entry=entry if timed else None,
        has_boxes=_has_boxes(own + under_steps),
        steps=steps,
        site=site,
        timezone=zone,
        linkable=linkable_ends(session, frame.event_frame_template, frame),
        parent=one(frame.parent_id),
        source=one(frame.source_event_frame_id),
        destination=one(frame.destination_event_frame_id),
        moved_in=related(
            services.list_event_frames(
                session, destination_event_frame_id=frame.id
            )
        ),
        moved_out=related(
            services.list_event_frames(
                session, source_event_frame_id=frame.id
            )
        ),
    )
