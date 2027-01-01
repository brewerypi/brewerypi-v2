"""Measurement views: narrowing a batch's list, and setting views up.

A view is a batch type's named choice of its own measurements, such as
"Daily checks" (see ``services.measurement_views``). Everyone who can read
a batch can switch its page between "All" and its type's views; only an
administrator of the site makes them, on the pages here. These are the web
app's only configuration pages.
"""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from brewerypi import access, services
from brewerypi.access import CONFIGURE
from brewerypi.identity import CurrentUser
from brewerypi.models import (
    ElementTemplate,
    EventFrame,
    EventFrameAttributeTemplate,
    EventFrameTemplate,
    MeasurementView,
    Site,
)
from brewerypi.services import (
    NotFoundError,
    PermissionDeniedError,
    ServiceError,
)
from brewerypi.services.measurement_views import ALL_MEASUREMENTS
from brewerypi.timezones import resolve_timezone
from brewerypi.web.auth import signed_in_user
from brewerypi.web.entry import form_fields
from brewerypi.web.forms import (
    OUT_OF_DATE,
    configurable,
    mint_token,
    spend_token,
    stale_page,
)
from brewerypi.web.navigation import HOME, ending_with
from brewerypi.web.rendering import page

#: What a page's address says to show every measurement.
ALL = "all"

#: A measurement's checkbox is this followed by its template's id.
FIELD_PREFIX = "measurement_"


def may_configure(session: Session, user: CurrentUser, row: object) -> bool:
    """Whether to offer someone the pages that set views up."""
    place = access.locate(session, row)
    return place is not None and access.allowed(user, place, CONFIGURE)


def batch_url(
    batch_id: int, view: str = "", done: str = "", section: str = ""
) -> str:
    """A batch's page, keeping the view chosen on it."""
    query = {}
    if view == ALL or view.isdecimal():
        query["view"] = view
    if done:
        query["done"] = done
    return (
        f"/batches/{batch_id}"
        + (f"?{urlencode(query)}" if query else "")
        + (f"#{section}" if section else "")
    )


def view_choice(
    session: Session, frame: EventFrame, asked: str
) -> tuple[MeasurementView | None, list[dict]]:
    """The view a batch's page shows, and the buttons to change it.

    ``asked`` is the page's ``view``. Blank means the default, and so does
    a view that has been deleted since, which a page left open can name.
    No view means every measurement. A batch type without views has no
    buttons.
    """
    views = services.list_measurement_views(
        session, frame.event_frame_template_id
    )
    if not views:
        return None, []
    chosen = next((v for v in views if v.is_default), None)
    if asked == ALL:
        chosen = None
    else:
        chosen = next((v for v in views if str(v.id) == asked), chosen)
    buttons = [
        {
            "name": name,
            "value": value,
            "href": batch_url(frame.id, value, section="measurements"),
            "on": on,
        }
        for name, value, on in [
            (ALL_MEASUREMENTS, ALL, chosen is None),
            *((v.name, str(v.id), v is chosen) for v in views),
        ]
    ]
    return chosen, buttons


def narrowed(
    groups: list[dict], view: MeasurementView | None, entry: dict | None
) -> list[dict]:
    """A batch's own measurements, cut down to a view.

    A box something was typed into stays whatever the view, so nothing can
    be saved, or refused, out of sight.
    """
    if view is None:
        return groups
    shown = {i.event_frame_attribute_template_id for i in view.items}

    def keep(m: dict) -> bool:
        if m["id"] in shown:
            return True
        return bool(
            entry and entry["typed"].get(m["tag_id"], "").strip()
        )

    return [
        {**g, "measurements": [m for m in g["measurements"] if keep(m)]}
        for g in groups
    ]


def _measurements(
    session: Session, event_frame_template_id: int
) -> list[EventFrameAttributeTemplate]:
    return [
        t
        for t in services.list_event_frame_attribute_templates(
            session, event_frame_template_id
        )
        if not t.is_property
    ]


def _site_of(session: Session, batch_type: EventFrameTemplate) -> Site:
    kind = session.get(ElementTemplate, batch_type.element_template_id)
    return session.get(Site, kind.site_id)


def _views_url(site: Site, batch_type: EventFrameTemplate, done: str = ""):
    query = f"?done={done}" if done else ""
    return f"/sites/{site.id}/views{query}#type-{batch_type.id}"


def _trail(site: Site) -> list[dict]:
    return [
        HOME,
        {"href": f"/sites/{site.id}", "name": site.name},
        {"href": f"/sites/{site.id}/views", "name": "Measurement views"},
    ]


def create_router(session_factory: Callable[[], Session]) -> APIRouter:
    """Build the pages that set views up over the given database."""
    router = APIRouter()

    @router.get("/sites/{site_id}/views")
    def views_page(
        request: Request,
        site_id: int,
        user: CurrentUser = Depends(signed_in_user),
    ):
        with session_factory() as session:
            site = configurable(session, user, Site, site_id)
            rows = session.execute(
                select(EventFrameTemplate, ElementTemplate.name)
                .join(ElementTemplate)
                .where(ElementTemplate.site_id == site.id)
                .order_by(EventFrameTemplate.name, ElementTemplate.name)
            ).all()
            types = []
            for batch_type, kind in rows:
                if not _measurements(session, batch_type.id):
                    continue  # nothing to choose from
                views = services.list_measurement_views(
                    session, batch_type.id
                )
                types.append(
                    {
                        "id": batch_type.id,
                        "name": batch_type.name,
                        "kind": kind,
                        "all_is_default": not any(
                            v.is_default for v in views
                        ),
                        "views": [
                            {
                                "id": v.id,
                                "name": v.name,
                                "is_default": v.is_default,
                                "measurements": [
                                    t.name
                                    for t in services.view_measurements(v)
                                ],
                            }
                            for v in views
                        ],
                    }
                )
            return page(
                request,
                "views.html",
                crumbs=ending_with(_trail(site)[:-1], "Measurement views"),
                site=site,
                types=types,
            )

    def view_form(
        request: Request,
        session: Session,
        batch_type: EventFrameTemplate,
        view: MeasurementView | None,
        fields: dict | None = None,
        error: str | None = None,
        status_code: int = 200,
    ):
        """The one form for a new view and an existing one.

        ``fields`` is what was typed, when a refusal brings it back.
        """
        site = _site_of(session, batch_type)
        if fields is not None:
            name = fields.get("name", "")
            chosen = set(_chosen(fields))
            is_default = "is_default" in fields
        elif view is not None:
            name = view.name
            chosen = {
                i.event_frame_attribute_template_id for i in view.items
            }
            is_default = view.is_default
        else:
            name, chosen, is_default = "", set(), False
        replaces = next(
            (
                v.name
                for v in services.list_measurement_views(
                    session, batch_type.id
                )
                if v.is_default and v is not view
            ),
            None,
        )
        heading = (
            f"Edit {view.name}"
            if view is not None
            else f"New view for {batch_type.name}"
        )
        return page(
            request,
            "view_form.html",
            status_code=status_code,
            crumbs=ending_with(_trail(site), heading),
            heading=heading,
            batch_type=batch_type,
            action_url=(
                f"/views/{view.id}/edit"
                if view is not None
                else f"/batch-types/{batch_type.id}/views/new"
            ),
            cancel_url=_views_url(site, batch_type),
            name=name,
            measurements=[
                {
                    "field": f"{FIELD_PREFIX}{t.id}",
                    "name": t.name,
                    "on": t.id in chosen,
                }
                for t in _measurements(session, batch_type.id)
            ],
            is_default=is_default,
            replaces=replaces,
            error=error,
            token=mint_token(request),
        )

    def save_view(
        request: Request,
        session: Session,
        batch_type: EventFrameTemplate,
        view: MeasurementView | None,
        fields: dict,
    ):
        def again(error: str, status_code: int):
            return view_form(
                request,
                session,
                batch_type,
                view,
                fields,
                error,
                status_code,
            )

        if not spend_token(request, fields.get("token", "")):
            return again(OUT_OF_DATE, 409)
        name = fields.get("name", "")
        chosen = _chosen(fields)
        is_default = "is_default" in fields
        try:
            if view is None:
                services.create_measurement_view(
                    session, batch_type.id, name, chosen, is_default
                )
            else:
                services.update_measurement_view(
                    session, view.id, name, chosen, is_default
                )
            session.commit()
        except (NotFoundError, PermissionDeniedError):
            raise
        except ServiceError as exc:
            session.rollback()
            return again(str(exc), 400)
        site = _site_of(session, batch_type)
        return RedirectResponse(
            _views_url(site, batch_type, "view_saved"), status_code=303
        )

    @router.get("/batch-types/{type_id}/views/new")
    def new_page(
        request: Request,
        type_id: int,
        user: CurrentUser = Depends(signed_in_user),
    ):
        with session_factory() as session:
            batch_type = configurable(
                session, user, EventFrameTemplate, type_id
            )
            return view_form(request, session, batch_type, None)

    @router.post("/batch-types/{type_id}/views/new")
    def create_view(
        request: Request,
        type_id: int,
        fields: dict = Depends(form_fields),
        user: CurrentUser = Depends(signed_in_user),
    ):
        with session_factory() as session:
            batch_type = configurable(
                session, user, EventFrameTemplate, type_id
            )
            return save_view(request, session, batch_type, None, fields)

    @router.get("/views/{view_id}/edit")
    def edit_page(
        request: Request,
        view_id: int,
        user: CurrentUser = Depends(signed_in_user),
    ):
        with session_factory() as session:
            view = configurable(session, user, MeasurementView, view_id)
            return view_form(
                request, session, view.event_frame_template, view
            )

    @router.post("/views/{view_id}/edit")
    def edit_view(
        request: Request,
        view_id: int,
        fields: dict = Depends(form_fields),
        user: CurrentUser = Depends(signed_in_user),
    ):
        with session_factory() as session:
            view = configurable(session, user, MeasurementView, view_id)
            return save_view(
                request, session, view.event_frame_template, view, fields
            )

    @router.get("/views/{view_id}/delete")
    def delete_page(
        request: Request,
        view_id: int,
        user: CurrentUser = Depends(signed_in_user),
    ):
        with session_factory() as session:
            view = configurable(session, user, MeasurementView, view_id)
            batch_type = view.event_frame_template
            site = _site_of(session, batch_type)
            notes = ["Measurements and readings are kept."]
            if view.is_default:
                notes.append(
                    f"It's the default, so {batch_type.name} batches will "
                    f"open on {ALL_MEASUREMENTS} instead."
                )
            return page(
                request,
                "batch_confirm.html",
                crumbs=ending_with(_trail(site), f"Delete {view.name}"),
                heading=f"Delete the {batch_type.name} view “{view.name}”?",
                changes=[],
                warnings=["This can't be undone."],
                notes=notes,
                action_url=f"/views/{view_id}/delete",
                hidden={},
                token=mint_token(request),
                confirm_label="Delete view",
                danger=True,
                cancel_url=_views_url(site, batch_type),
                timezone=resolve_timezone(session, site),
            )

    @router.post("/views/{view_id}/delete")
    def delete_view(
        request: Request,
        view_id: int,
        fields: dict = Depends(form_fields),
        user: CurrentUser = Depends(signed_in_user),
    ):
        with session_factory() as session:
            view = configurable(session, user, MeasurementView, view_id)
            batch_type = view.event_frame_template
            site = _site_of(session, batch_type)
            if not spend_token(request, fields.get("token", "")):
                return stale_page(
                    request, _views_url(site, batch_type), "view"
                )
            services.delete_measurement_view(session, view.id)
            session.commit()
            return RedirectResponse(
                _views_url(site, batch_type, "view_deleted"), status_code=303
            )

    return router


def _chosen(fields: dict[str, str]) -> list[int]:
    """The measurements ticked on the form, by id."""
    ids = [
        k.removeprefix(FIELD_PREFIX)
        for k in fields
        if k.startswith(FIELD_PREFIX)
    ]
    return [int(i) for i in ids if i.isdecimal()]
