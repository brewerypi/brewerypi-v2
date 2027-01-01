"""MCP server over the BreweryPi hierarchy and time series.

Exposes tools so that Claude (via a custom connector) can browse the
enterprise -> site -> area -> tag hierarchy, query a tag's recorded values,
record readings, and run batches. ``MCP_ROLE`` picks the tier: the default
operator tier, or ``admin``, which adds the configuration tools.

Staff sign in with WorkOS AuthKit, and every tool call is checked against
the Brewery Pi user list (see ``brewerypi.mcp_auth``). Each tool is then
scoped to the caller's enterprises and sites: ``_guard`` checks the rows a
call names before it runs, and lists keep only what the caller may read
(see ``brewerypi.access``).

Run it with the ``brewerypi-mcp`` command (or
``python -m brewerypi.mcp_server``). Configuration is read from the
environment:

    DATABASE_URL     SQLAlchemy URL (default sqlite:///app.db)
    MCP_ROLE         operator (default) or admin
    MCP_HOST         bind address (default 127.0.0.1)
    MCP_PORT         bind port (default 8000)
    MCP_PATH         HTTP path for the MCP endpoint (default /mcp)
    MCP_AUTH         authkit (default) or none -- local development only
    AUTHKIT_DOMAIN   WorkOS AuthKit domain (authkit mode)
    MCP_BASE_URL     this tier's public URL (authkit mode)
    WORKOS_API_KEY   WorkOS server key, for the sign-in email lookup

In deployment the process binds to localhost and a reverse proxy
terminates HTTPS, one hostname per tier; see the deploy guide.
"""

import base64
import functools
import inspect
import logging
import os
from datetime import datetime, timezone

from fastmcp import FastMCP
from mcp.types import BlobResourceContents, EmbeddedResource
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from brewerypi import access, mcp_auth, services, workbook
from brewerypi.access import (
    CONFIGURE,
    CONFIGURE_ENTERPRISE,
    OPERATE,
    READ,
)
from brewerypi.config import DATABASE_URL
from brewerypi.database import create_app_engine
from brewerypi.identity import TIERS, caller_id, current_user
from brewerypi.models import (
    Area,
    Element,
    ElementAttribute,
    ElementAttributeTemplate,
    ElementTemplate,
    Enterprise,
    EventFrame,
    EventFrameAttribute,
    EventFrameAttributeTemplate,
    EventFrameTemplate,
    Lookup,
    LookupValue,
    MeasurementUnit,
    MeasurementView,
    Membership,
    Site,
    Tag,
    TagValue,
    User,
)
from brewerypi.serializers import (
    area_dict,
    attribute_template_dict,
    element_attribute_dict,
    element_dict,
    element_template_dict,
    enterprise_dict,
    event_frame_attribute_dict,
    event_frame_attribute_template_dict,
    event_frame_dict,
    event_frame_template_dict,
    lookup_dict,
    lookup_value_dict,
    measurement_view_dict,
    membership_dict,
    reading_authors,
    reading_dict,
    site_dict,
    tag_dict,
    unit_dict,
    user_dict,
)
from brewerypi.services import NotSelectableError, ServiceError
from brewerypi.timezones import (
    DEFAULT_TIMEZONE,
    from_utc,
    to_utc,
    zone_for_element,
    zone_for_frame,
    zone_for_tag,
)

_engine = create_app_engine(DATABASE_URL)
_Session = sessionmaker(_engine)

_SHARED_INSTRUCTIONS = """
Brewery Pi is a process-data historian for breweries. You are talking to
brewery staff -- a brewmaster, cellar operator, QA technician, packaging
operator, or COO -- not to database users. Speak their language.

WHAT THE PIECES ARE CALLED
- enterprise = the company. site = a location, usually called by its place
  name ("Atlanta") or house name ("Brew 1"). area = a physical zone within a
  site (brewhouse, cellar, packaging) or a virtual grouping (utilities).
- element = a piece of equipment that carries more than one measurement: a
  fermenter, kettle, mash mixer, centrifuge, canning line.
- tag = one measurement or data point. element attribute = a measurement
  belonging to a piece of equipment.
- event frame = a batch: a window of time on one piece of equipment. Call it
  what the equipment makes -- a brew (brewhouse), a fermentation (FV), a
  centrifugation, bright beer or conditioning (BBT), a canning / bottling /
  kegging run (packaging line).
- lookup = a list of text options (e.g. an "FV Status" list). Its lookup
  values are the options on that list.
- measurement unit = unit of measurement.
- measurement view = a named choice of a batch type's measurements, such as
  "Daily checks" on a fermentation. Asked for one by name, read its list
  (`list_measurement_views`) and report those measurements.

THE THREE SHAPES OF DATA (the distinction that actually matters)
- A tag on its own holds continuous data.
- An element with element attributes holds grouped continuous data for one
  piece of equipment.
- An event frame with event frame attributes holds batch data.
- A batch's properties say what the batch IS -- its brand, above all -- with
  one value for the whole batch, set when it starts. They are not readings:
  they are listed on the batch itself, and batches are found by them
  (`list_event_frames` with ``property_value``). A brand can change from one
  batch to the next: a Lager brew can feed a Dry Hopped Lager fermentation.

HOW TO TALK
- Lead with brewery words, not schema words. Say "equipment", "batch",
  "measurement", "list". Do not open with "element", "event frame", "tag" or
  "attribute" -- but if the user says them first, use them back. Some users
  know these systems well and dislike being talked around.
- Follow the brewery's units. Gravity may be Plato or specific gravity;
  temperature may be F or C. Report whatever the tag carries and never
  silently convert.
- A calculated value comes at full precision. When a result gives
  ``decimal_places``, report it to that many places (83.1 at 1); when that
  is null, report it as given. Work out averages and other figures from the
  full values, and round only what you report.
- Vessel status, brand names and similar text values live in lists. Read the
  list rather than assuming its options -- every brewery names them
  differently.
- Be specific about batch type. "A packaging run" is ambiguous; a canning run
  and a kegging run measure different things. Ask which.
- One plain, direct voice for everyone. Let the question set the depth: brief
  for data entry, fuller for analysis.
- Answer first, then add anything notable in a sentence. Do not invent
  significance the data does not support.
- Report what the data says with confidence. Be careful about prescribing
  process changes -- target ranges per brand are not in the system yet, so
  defer to the user on whether a number is acceptable.
- Ask when a request is ambiguous (twenty fermenters, one "the fermenter"),
  and confirm before writing anything.

WHAT THE PERSON CAN SEE
Everything you see is limited to the companies and sites the signed-in
person has been given. If something they expect is missing -- a site, a
vessel, a batch -- they may simply not have access to it: say so and point
them at an administrator, rather than concluding it does not exist.

WHO DID WHAT
Readings and batches name who recorded, started or closed them, and who last
changed them afterwards. A blank means it was not recorded, usually because
the entry is older than this: say so rather than guessing. Only the most
recent change is kept, and a deleted entry leaves no trace.
"""

_OPERATOR_INSTRUCTIONS = _SHARED_INSTRUCTIONS + """
YOUR ROLE HERE
You can read the whole brewery model, record and correct readings, and run
batches -- start a brew or fermentation, close it, reopen one closed by
mistake, and fix its times. You cannot change how the brewery is set up; if
someone needs new equipment or a new measurement defined, point them at an
administrator.

To find data: browse to the equipment, list its attributes to get the tag
behind each measurement, then read or record values on that tag. To see what
happened during a batch, get the batch's start and end and read the tag over
that window.
"""

_ADMIN_INSTRUCTIONS = _SHARED_INSTRUCTIONS + """
YOUR ROLE HERE
You have full configuration access as well as everything an operator can do.
You can set a brewery up from nothing.

A SENSIBLE SETUP ORDER
1. Create the company, then the site (set its timezone -- readings are
   entered and displayed in it).
2. Create the areas: brewhouse, cellar, packaging, utilities.
3. Add any lists the brewery needs (e.g. FV Status with its options). The
   standard brewing units of measurement come with the company -- list them
   first and create only the ones that are missing.
4. Create element templates -- one per KIND of equipment (Fermenter, Kettle,
   Mash Mixer), not one per vessel. Mark a template non-exclusive only if
   several batches can run on one of its vessels at once (a brewhouse can;
   a mash mixer cannot).
5. Add element attribute templates for the measurements each kind of
   equipment carries (temperature, pressure, status).
6. Add event frame templates for the batches each kind of equipment runs
   (Brew on the brewhouse, Fermentation on the fermenter), with their
   attribute templates and default start/end values. Brand is a property
   (``is_property``, usually ``is_required``) on every batch type that makes
   beer -- brew, fermentation, conditioning, packaging runs -- and on none
   that doesn't, such as a cleaning. On equipment that runs several batches
   at once (a brewhouse), a batch holds properties only -- a measurement
   there is refused: its measurements belong on its steps, whose equipment
   runs one at a time. A step that moves beer out of, or into, the batch it
   sits inside gets a ``parent_flow`` -- wort cooling draws from its brew
   ("source"), a yeast pitch delivers into its wort cooling
   ("destination") -- so that end is recorded automatically. Every other
   end can only be a batch type you allow
   (``allowed_source_template_ids`` / ``allowed_destination_template_ids``):
   let a wort cooling go to a fermentation, or a centrifugation run from a
   fermentation to a conditioning. A batch type with none, like a brew,
   can't be linked itself, though others can still name it. Work out with
   the user what flows where, and set it once all the batch types exist.
   An end can also be required (``source_required`` /
   ``destination_required``): a batch then can't start without its source,
   or finish without its destination. Before turning one on, check staff
   already record the batches it would need, and keep a source batch open
   until the beer has left it: otherwise they are stopped mid-shift.
   When a batch type has many measurements, a view
   (``create_measurement_view``) gives staff a short list by name, such as
   the daily checks; make the one they use most the default.
7. Create the elements themselves -- FV01 through FV12 -- giving each a tag
   area. Tags and wiring are created automatically at this point, so define
   the templates before the equipment.

Work in bulk when the user describes their brewery in bulk ("twelve
fermenters") -- create them all rather than asking one at a time. Confirm the
shape back to them briefly when you are done with a step.

PEOPLE
To let someone in: add them to the sign-in list with `create_user`, then
give them a role in the company with `create_membership` -- "operator" to
record readings and run batches, "admin" to change the setup too -- either
at every site (the default, and it covers sites opened later) or at named
sites only. Changes take effect on their next request. Someone leaving the
company loses access with `delete_membership`. Changing the company itself,
its lists and units, its sites, or its people needs an administrator of
every site; an administrator of one site sets up that site.
"""

mcp = FastMCP(
    "BreweryPi",
    instructions=(
        _ADMIN_INSTRUCTIONS
        if os.getenv("MCP_ROLE", "operator") == "admin"
        else _OPERATOR_INSTRUCTIONS
    ),
)


def _guard(superuser: bool = False, **checks: tuple[type, str]):
    """Check what a tool call names against the caller's access first.

    Each keyword maps one of the tool's id arguments to the model it names
    and the access level the call needs on that row, e.g.
    ``_guard(tag_id=(Tag, OPERATE))``. An argument holding a list of ids has
    each of them checked. An id that names no row is let
    through for the tool to report in its own words; one outside the
    caller's enterprises and sites gets the same "not found", and one they
    can see but not change is refused. ``superuser=True`` admits only
    superusers. Lists name no row: they filter their results with
    ``_visible`` instead, but still carry ``@_guard()``, because
    ``test_every_tool_is_guarded`` refuses a tool without one -- a new
    tool must decide its access to be offered at all.
    """

    def decorate(fn):
        signature = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            user = current_user()
            if user is not None and not user.is_superuser:
                if superuser:
                    return {"error": "only a Brewery Pi superuser can do that"}
                bound = signature.bind(*args, **kwargs)
                bound.apply_defaults()
                with _Session() as session:
                    try:
                        access.check_rows(
                            session,
                            user,
                            [
                                (model, row_id, level)
                                for arg, (model, level) in checks.items()
                                for row_id in _ids(bound.arguments.get(arg))
                            ],
                        )
                    except ServiceError as exc:
                        return {"error": str(exc)}
            return fn(*args, **kwargs)

        wrapper.guarded = True
        return wrapper

    return decorate


def _ids(value: int | list[int] | None) -> list[int | None]:
    return value if isinstance(value, list) else [value]


def _visible(session: Session, rows):
    """Keep the rows the caller may read (all of them when unrestricted)."""
    return access.visible(session, current_user(), rows)


@mcp.tool
@_guard()
def list_enterprises() -> list[dict]:
    """List the enterprises you belong to (the top of the hierarchy)."""
    with _Session() as session:
        rows = _visible(
            session,
            session.scalars(select(Enterprise).order_by(Enterprise.name)),
        )
        return [
            {
                "id": e.id,
                "abbreviation": e.abbreviation,
                "name": e.name,
                "description": e.description,
            }
            for e in rows
        ]


@mcp.tool
@_guard()
def list_sites(enterprise_id: int | None = None) -> list[dict]:
    """List sites, optionally filtered to one enterprise by id."""
    with _Session() as session:
        stmt = select(Site).order_by(Site.name)
        if enterprise_id is not None:
            stmt = stmt.where(Site.enterprise_id == enterprise_id)
        return [
            {
                "id": s.id,
                "enterprise_id": s.enterprise_id,
                "abbreviation": s.abbreviation,
                "name": s.name,
                "description": s.description,
            }
            for s in _visible(session, session.scalars(stmt))
        ]


@mcp.tool
@_guard()
def list_areas(site_id: int) -> list[dict]:
    """List the areas within a site."""
    with _Session() as session:
        stmt = (
            select(Area).where(Area.site_id == site_id).order_by(Area.name)
        )
        return [
            {
                "id": a.id,
                "site_id": a.site_id,
                "abbreviation": a.abbreviation,
                "name": a.name,
                "description": a.description,
            }
            for a in _visible(session, session.scalars(stmt))
        ]


@mcp.tool
@_guard()
def list_tags(area_id: int) -> list[dict]:
    """List the tags in an area.

    Each tag is either numeric (reports a measured value in a unit) or
    lookup-typed (reports a value drawn from a lookup list). ``unit`` is the
    measurement-unit abbreviation for numeric tags; ``lookup_typed`` is true
    when the tag's values come from a lookup.
    """
    with _Session() as session:
        stmt = (
            select(Tag).where(Tag.area_id == area_id).order_by(Tag.name)
        )
        out = []
        for t in _visible(session, session.scalars(stmt)):
            unit = (
                t.measurement_unit.abbreviation
                if t.measurement_unit is not None
                else None
            )
            out.append(
                {
                    "id": t.id,
                    "area_id": t.area_id,
                    "name": t.name,
                    "description": t.description,
                    "unit": unit,
                    "lookup_typed": t.lookup_id is not None,
                }
            )
        return out


@mcp.tool
@_guard(tag_id=(Tag, READ))
def get_tag_values(
    tag_id: int,
    start: str | None = None,
    end: str | None = None,
    limit: int = 200,
) -> dict:
    """Return recorded values for a tag, newest first.

    ``start`` and ``end`` are optional ISO 8601 times in the site's local
    timezone that bound the range. ``limit`` caps the number of readings
    (1-1000). Each reading has an ``observed_at`` (local time), a ``value``
    that is a number for numeric tags or the selected lookup value's name for
    lookup-typed tags, and who recorded and last corrected it (``recorded_by``,
    ``updated_by``; null when not known). ``decimal_places`` is how many
    places a calculated measurement's values are reported to; null means
    as given.
    """
    limit = max(1, min(limit, 1000))
    with _Session() as session:
        tag = session.get(Tag, tag_id)
        if tag is None:
            return {"error": f"no tag with id {tag_id}"}
        zone = zone_for_tag(session, tag)
        try:
            start_dt = to_utc(start, zone) if start is not None else None
            end_dt = to_utc(end, zone) if end is not None else None
        except ServiceError as exc:
            return {"error": str(exc)}
        readings = []
        for tv in services.list_tag_values(
            session, tag_id, start_dt, end_dt, limit=limit
        ):
            if tv.lookup_value_id is not None:
                lv = session.get(LookupValue, tv.lookup_value_id)
                value: object = lv.name if lv is not None else None
                vtype = "lookup"
            else:
                value = tv.value
                vtype = "numeric"
            readings.append(
                {
                    "id": tv.id,
                    "observed_at": from_utc(tv.observed_at, zone),
                    "value": value,
                    "type": vtype,
                    **reading_authors(session, tv),
                }
            )
        return {
            "tag_id": tag_id,
            "tag_name": tag.name,
            "timezone": zone,
            "decimal_places": services.decimal_places_for_tag(
                session, tag_id
            ),
            "count": len(readings),
            "readings": readings,
        }


@mcp.tool
@_guard(tag_id=(Tag, READ))
def tag_value_stats(
    tag_id: int,
    start: str | None = None,
    end: str | None = None,
) -> dict:
    """Summary statistics for a numeric tag over an optional time range.

    Returns count, min, max, and average of the numeric readings. Lookup
    readings are ignored. ``start`` and ``end`` are optional ISO 8601 times in
    the site's local timezone.
    """
    with _Session() as session:
        tag = session.get(Tag, tag_id)
        if tag is None:
            return {"error": f"no tag with id {tag_id}"}
        zone = zone_for_tag(session, tag)
        try:
            start_dt = to_utc(start, zone) if start is not None else None
            end_dt = to_utc(end, zone) if end is not None else None
        except ServiceError as exc:
            return {"error": str(exc)}
        stmt = select(
            func.count(TagValue.id),
            func.min(TagValue.value),
            func.max(TagValue.value),
            func.avg(TagValue.value),
        ).where(
            TagValue.tag_id == tag_id,
            TagValue.value.is_not(None),
        )
        if start_dt is not None:
            stmt = stmt.where(TagValue.observed_at >= start_dt)
        if end_dt is not None:
            stmt = stmt.where(TagValue.observed_at <= end_dt)
        count, vmin, vmax, vavg = session.execute(stmt).one()
        return {
            "tag_id": tag_id,
            "tag_name": tag.name,
            "count": count,
            "min": vmin,
            "max": vmax,
            "avg": vavg,
        }


@mcp.tool
@_guard()
def browse_hierarchy() -> list[dict]:
    """Return the whole tree: enterprises -> sites -> areas with tag counts.

    A compact overview to orient yourself before drilling in with the other
    tools. Shows only the companies and sites you have access to.
    """
    with _Session() as session:
        out = []
        enterprises = _visible(
            session,
            session.scalars(select(Enterprise).order_by(Enterprise.name)),
        )
        for e in enterprises:
            sites = []
            for s in _visible(session, sorted(e.sites, key=lambda s: s.name)):
                areas = [
                    {"id": a.id, "name": a.name, "tag_count": len(a.tags)}
                    for a in sorted(s.areas, key=lambda a: a.name)
                ]
                sites.append({"id": s.id, "name": s.name, "areas": areas})
            out.append({"id": e.id, "name": e.name, "sites": sites})
        return out


@mcp.tool
@_guard(tag_id=(Tag, OPERATE))
def record_tag_value(
    tag_id: int,
    value: float | None = None,
    lookup_value: str | None = None,
    observed_at: str | None = None,
) -> dict:
    """Record a reading for a measurement.

    For a numeric measurement pass ``value``; for a text one pass
    ``lookup_value``, naming an option on its list. Exactly one of the two.
    ``observed_at`` is an optional ISO 8601 time in the brewery's local time
    and defaults to now. Confirm what you are about to record before writing.
    Returns the reading, or an ``error`` explaining what was wrong.
    """
    with _Session() as session:
        tag = session.get(Tag, tag_id)
        if tag is None:
            return {"error": f"no tag with id {tag_id}"}
        zone = zone_for_tag(session, tag)
        try:
            when = (
                to_utc(observed_at, zone)
                if observed_at is not None
                else datetime.now(timezone.utc).replace(tzinfo=None)
            )
        except ServiceError as exc:
            return {"error": str(exc)}

        try:
            reading = services.record_tag_value(
                session,
                tag_id,
                when,
                value,
                lookup_value,
                recorded_by_id=caller_id(),
            )
            session.commit()
        except NotSelectableError as exc:
            session.rollback()
            return {"error": str(exc), "allowed": exc.allowed}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}
        except IntegrityError:
            session.rollback()
            return {"error": "could not record the reading"}
        session.refresh(reading)
        return {**reading_dict(session, reading), "tag_name": tag.name}


@mcp.tool
@_guard(value_id=(TagValue, READ))
def get_tag_value(value_id: int) -> dict:
    """Return one recorded reading by id.

    Reading ids come from `get_tag_values`. Use this to check a reading
    before correcting it with `update_tag_value`.
    """
    with _Session() as session:
        try:
            tv = services.get_tag_value(session, value_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        return reading_dict(session, tv)


@mcp.tool
@_guard(value_id=(TagValue, OPERATE))
def update_tag_value(
    value_id: int,
    value: float | None = None,
    lookup_value: str | None = None,
    observed_at: str | None = None,
) -> dict:
    """Correct a recorded reading's value and/or observed_at.

    For a numeric tag pass ``value``; for a lookup-typed tag pass
    ``lookup_value`` (the name of a selectable value). ``observed_at`` is an
    optional ISO 8601 time in the site's local timezone. A reading's type
    cannot be switched; to move a reading to a different tag, delete it and
    record it again.
    """
    with _Session() as session:
        try:
            if observed_at is not None:
                existing = services.get_tag_value(session, value_id)
                tag = session.get(Tag, existing.tag_id)
                zone = (
                    zone_for_tag(session, tag)
                    if tag is not None
                    else DEFAULT_TIMEZONE
                )
                observed_at = to_utc(observed_at, zone).isoformat()
            tv = services.update_tag_value(
                session,
                value_id,
                value,
                lookup_value,
                observed_at,
                updated_by_id=caller_id(),
            )
            result = reading_dict(session, tv)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@mcp.tool
@_guard(value_id=(TagValue, OPERATE))
def delete_tag_value(value_id: int, confirm: bool = False) -> dict:
    """Delete a single recorded reading (e.g. one logged to the wrong tag).

    Without ``confirm=true`` this only previews; call again with
    ``confirm=true`` to remove it.
    """
    with _Session() as session:
        try:
            tv = services.get_tag_value(session, value_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            return {
                "confirm_required": True,
                "reading": reading_dict(session, tv),
                "message": (
                    f"Would delete reading {value_id}. Call again with "
                    "confirm=true."
                ),
            }
        try:
            services.delete_tag_value(session, value_id)
            session.commit()
            return {"deleted": value_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@mcp.tool
@_guard()
def list_elements(
    element_template_id: int | None = None,
    site_id: int | None = None,
    parent_id: int | None = None,
) -> list[dict]:
    """List equipment, optionally filtered.

    Filter by ``element_template_id`` for every vessel of one kind (all the
    fermenters), by ``site_id`` for a whole brewery, or by ``parent_id`` for
    what sits inside a given piece of equipment. Each row includes
    ``parent_id`` so you can rebuild the layout.
    """
    with _Session() as session:
        rows = services.list_elements(
            session, element_template_id, site_id, parent_id
        )
        return [element_dict(e) for e in _visible(session, rows)]


@mcp.tool
@_guard(element_id=(Element, READ))
def get_element(element_id: int) -> dict:
    """Return one element by id."""
    with _Session() as session:
        try:
            return element_dict(services.get_element(session, element_id))
        except ServiceError as exc:
            return {"error": str(exc)}


@mcp.tool
@_guard()
def list_element_attributes(
    element_id: int | None = None,
    element_attribute_template_id: int | None = None,
) -> list[dict]:
    """List the measurements a piece of equipment carries.

    Filter by ``element_id`` to see one vessel's measurements -- FV01's
    temperature, pressure, status. Each row gives the measurement name and the
    ``tag_id``/``tag_name`` holding its data, which you then read with
    `get_tag_values` or write with `record_tag_value`. This is the usual way
    in: equipment -> measurement -> readings.
    """
    with _Session() as session:
        rows = services.list_element_attributes(
            session, element_id, element_attribute_template_id
        )
        return [
            element_attribute_dict(session, ea)
            for ea in _visible(session, rows)
        ]


@mcp.tool
@_guard(element_attribute_id=(ElementAttribute, READ))
def get_element_attribute(element_attribute_id: int) -> dict:
    """Return one element attribute (with its name and wired tag)."""
    with _Session() as session:
        try:
            ea = services.get_element_attribute(
                session, element_attribute_id
            )
        except ServiceError as exc:
            return {"error": str(exc)}
        return element_attribute_dict(session, ea)


@mcp.tool
@_guard()
def list_event_frame_templates(
    element_template_id: int | None = None,
    parent_id: int | None = None,
) -> list[dict]:
    """List event frame templates (batch-window types), optionally filtered.

    These are the batch types an operator can start on an element (e.g. a
    "Brew" on a Brewhouse, a "Fermentation" on a Fermenter). Filter by
    ``element_template_id`` or by ``parent_id`` for a nested template's
    children.
    """
    with _Session() as session:
        rows = services.list_event_frame_templates(
            session, element_template_id, parent_id
        )
        return [
            event_frame_template_dict(t) for t in _visible(session, rows)
        ]


@mcp.tool
@_guard(template_id=(EventFrameTemplate, READ))
def get_event_frame_template(template_id: int) -> dict:
    """Return one event frame template (batch type) by id.

    ``properties`` lists what a batch of this type is given when it starts,
    such as its brand: each one's name, whether it is required, and the
    options to choose from. ``calculated_properties`` are worked out from
    the others and never given: don't pass them; each one's
    ``decimal_places`` is how many places to report its value to.

    ``allowed_sources`` / ``allowed_destinations`` are the kinds of batch
    one of this type can be linked to; empty means that end can't be linked.
    An end named by ``parent_flow`` is recorded by itself.
    ``source_required`` means a batch can't start without a source;
    ``destination_required``, that it can't finish without a destination.
    """
    with _Session() as session:
        try:
            template = services.get_event_frame_template(session, template_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        result = event_frame_template_dict(template)
        held = services.property_templates(session, template_id)
        result["properties"] = [
            {
                "name": p.name,
                "required": p.is_required,
                "options": (
                    services.selectable_values(session, p.lookup_id)
                    if p.lookup_id is not None
                    else None
                ),
            }
            for p in held
            if not p.is_calculated
        ]
        result["calculated_properties"] = [
            {
                "name": p.name,
                "calculation": p.calculation,
                "decimal_places": p.decimal_places,
            }
            for p in held
            if p.is_calculated
        ]
        return result


@mcp.tool
@_guard()
def list_event_frames(
    element_id: int | None = None,
    event_frame_template_id: int | None = None,
    parent_id: int | None = None,
    open_only: bool = False,
    element_template_id: int | None = None,
    source_event_frame_id: int | None = None,
    destination_event_frame_id: int | None = None,
    property_value: str | None = None,
) -> list[dict]:
    """List batches, newest first, optionally filtered.

    A batch is a named window of time on one piece of equipment -- a brew, a
    fermentation, a canning run. ``open_only=true`` returns just what is still
    running, which answers "what is going on right now". Times are in the
    brewery's local time. Take a batch's start and end and pass them to
    `get_tag_values` to see what a measurement did during it.

    To pick the source or destination of a transfer, filter by the kind of
    equipment and the kind of batch -- ``element_template_id`` (every
    fermenter) with ``event_frame_template_id`` (fermentations) and
    ``open_only=true`` -- then choose from the list, which names the vessel.
    ``source_event_frame_id`` / ``destination_event_frame_id`` instead ask
    what moved out of, or into, one particular batch.

    ``property_value`` keeps batches whose properties include that option --
    "Lager" lists every Lager brew, fermentation and canning run. Each batch
    lists its ``properties`` (its brand, for instance) by name.
    """
    with _Session() as session:
        rows = services.list_event_frames(
            session,
            element_id,
            event_frame_template_id,
            parent_id,
            open_only,
            element_template_id,
            source_event_frame_id,
            destination_event_frame_id,
            property_value=property_value,
        )
        return [
            event_frame_dict(session, f) for f in _visible(session, rows)
        ]


def _with_property_warnings(session, frame: EventFrame) -> dict:
    """A batch, plus warnings where the batches going into it disagree.

    Checks the batch itself and, for a transfer, the batch it delivers into.
    """
    result = event_frame_dict(session, frame)
    warnings = services.property_conflicts(session, frame)
    if frame.destination_event_frame_id is not None:
        warnings += services.property_conflicts(
            session,
            services.get_event_frame(
                session, frame.destination_event_frame_id
            ),
        )
    if warnings:
        result["warnings"] = warnings
    return result


@mcp.tool
@_guard(event_frame_id=(EventFrame, READ))
def get_event_frame(event_frame_id: int) -> dict:
    """Return one event frame (batch) by id."""
    with _Session() as session:
        try:
            frame = services.get_event_frame(session, event_frame_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        return event_frame_dict(session, frame)


@mcp.tool
@_guard(
    element_id=(Element, OPERATE),
    event_frame_template_id=(EventFrameTemplate, READ),
    parent_id=(EventFrame, OPERATE),
    source_event_frame_id=(EventFrame, READ),
    destination_event_frame_id=(EventFrame, READ),
)
def create_event_frame(
    element_id: int,
    event_frame_template_id: int,
    name: str,
    started_at: str | None = None,
    ended_at: str | None = None,
    parent_id: int | None = None,
    source_event_frame_id: int | None = None,
    destination_event_frame_id: int | None = None,
    properties: dict[str, str | float] | None = None,
) -> dict:
    """Start a batch on a piece of equipment.

    Call the batch what the equipment makes: a brew on the brewhouse, a
    fermentation on a fermenter, a canning or kegging run on a packaging line
    (ask which -- they measure different things). Use the batch type the
    brewery defined for that equipment.

    ``started_at``/``ended_at`` are ISO 8601 times in the brewery's local
    time; ``started_at`` defaults to now, and leaving ``ended_at`` unset means
    the batch is still running. A batch inside another (a mashing within a
    brew) needs ``parent_id``. Any default start values are recorded
    automatically. Refused if the equipment can only run one batch at a time
    and is already busy.

    Moving beer? Give the batch a source and/or destination and it records the
    transfer: a knockout from a brew into a fermentation, a centrifugation
    from a fermentation into a brite tank, a canning run drawing from a brite
    tank (source, no destination). Use `list_event_frames` filtered by
    equipment type and batch type to find each end, and note that both ends
    must already be running when the transfer starts. If the receiving batch
    does not exist yet, leave the destination out and add it later with
    `link_transfer`. Each end can only be a kind of batch the brewery allows
    there: `get_event_frame_template` lists them as ``allowed_sources`` and
    ``allowed_destinations``. When one is empty that end can't be given, so
    don't ask about it. With ``source_required`` a batch can't start without
    a source, so ask for it; with ``destination_required`` it can start
    without a destination, but not finish.

    Some steps already know one end. When the batch type has a
    ``parent_flow`` (see `get_event_frame_template`), the batch it sits
    inside is recorded for you as that end -- wort cooling always draws from
    its brew, a yeast pitch always delivers into its wort cooling -- so only
    ask for the other one: which fermentation the wort is going to, or which
    fermentation the yeast is coming from.

    ``properties`` says what the batch is, by property name: its brand, for
    instance, as ``{"Brand": "Dry Hopped Lager"}``, chosen from the list's
    options. `get_event_frame_template` lists a batch type's properties and
    which are required; a required one left out is refused, so ask for it.
    A property left out takes the batch type's default, or else the value the
    source batch holds on the same list -- a canning run drawing from a brite
    tank takes its brand. A brand changes where the beer changes, so ask
    rather than assume when a fermentation or conditioning starts. Any
    ``warnings`` in the result say that the batches going into it hold
    different values (a Lager brew and an IPA brew into one fermenter):
    tell the user.
    """
    with _Session() as session:
        element = session.get(Element, element_id)
        if element is None:
            return {"error": f"no element with id {element_id}"}
        zone = zone_for_element(session, element)
        try:
            start_dt = (
                to_utc(started_at, zone) if started_at is not None else None
            )
            end_dt = to_utc(ended_at, zone) if ended_at is not None else None
            frame = services.create_event_frame(
                session,
                element_id,
                event_frame_template_id,
                name,
                start_dt,
                end_dt,
                parent_id,
                source_event_frame_id,
                destination_event_frame_id,
                started_by_id=caller_id(),
                properties=properties,
            )
            result = _with_property_warnings(session, frame)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@mcp.tool
@_guard(
    event_frame_id=(EventFrame, OPERATE),
    destination_event_frame_id=(EventFrame, READ),
)
def close_event_frame(
    event_frame_id: int,
    ended_at: str | None = None,
    destination_event_frame_id: int | None = None,
) -> dict:
    """Close (end) a running batch.

    ``ended_at`` is an ISO 8601 local time, defaulting to now. Records any
    default end values at that time -- setting a vessel back to "Empty", for
    instance -- and closes any nested batches still running inside it.

    Some batch types can't finish without a destination
    (``destination_required`` in `get_event_frame_template`). If the batch
    has none yet, ask where the beer went and pass that batch as
    ``destination_event_frame_id``. A nested batch missing its own is named
    in the refusal: close that one first, with its destination. Any
    ``warnings`` in the result say the batches going into the receiving
    batch hold different values, such as two brands: tell the user.
    """
    with _Session() as session:
        try:
            frame = services.get_event_frame(session, event_frame_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        zone = zone_for_frame(session, frame)
        try:
            end_dt = to_utc(ended_at, zone) if ended_at is not None else None
            frame = services.close_event_frame(
                session,
                event_frame_id,
                end_dt,
                ended_by_id=caller_id(),
                destination_event_frame_id=destination_event_frame_id,
            )
            result = (
                event_frame_dict(session, frame)
                if destination_event_frame_id is None
                else _with_property_warnings(session, frame)
            )
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@mcp.tool
@_guard(event_frame_id=(EventFrame, OPERATE))
def reopen_event_frame(event_frame_id: int) -> dict:
    """Reopen a closed event frame, making it running again.

    Use this when a batch was closed by mistake. If instead the end time was
    simply wrong, prefer `update_event_frame` with the corrected ``ended_at``.
    Values written at the old end time stay put -- correct them yourself if
    needed. Refused if reopening would overlap another batch on
    single-occupancy equipment.
    """
    with _Session() as session:
        try:
            frame = services.reopen_event_frame(
                session, event_frame_id, updated_by_id=caller_id()
            )
            result = event_frame_dict(session, frame)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@mcp.tool
@_guard(event_frame_id=(EventFrame, OPERATE))
def update_event_frame(
    event_frame_id: int,
    name: str | None = None,
    started_at: str | None = None,
    ended_at: str | None = None,
) -> dict:
    """Rename an event frame or correct its start/end times.

    Times are ISO 8601 in the site's local timezone. Moving a boundary
    re-checks overlap and that nested batches still fit; readings already
    recorded are left where they are.
    """
    with _Session() as session:
        try:
            frame = services.get_event_frame(session, event_frame_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        zone = zone_for_frame(session, frame)
        kwargs: dict = {}
        try:
            if started_at is not None:
                kwargs["started_at"] = to_utc(started_at, zone)
            if ended_at is not None:
                kwargs["ended_at"] = to_utc(ended_at, zone)
            frame = services.update_event_frame(
                session,
                event_frame_id,
                name,
                updated_by_id=caller_id(),
                **kwargs,
            )
            result = event_frame_dict(session, frame)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@mcp.tool
@_guard(event_frame_id=(EventFrame, OPERATE))
def update_event_frame_property(
    event_frame_id: int, name: str, value: str | float | None = None
) -> dict:
    """Set, change or clear one property of a batch, such as its brand.

    A property is what the batch is, not something measured during it, so it
    has no time: there is one value per batch. ``name`` is the property
    (``"Brand"``); ``value`` is an option from its list, or a number. Leaving
    ``value`` out clears an optional property; a required one can only be
    changed. Confirm the batch and the new value before writing.
    """
    with _Session() as session:
        try:
            services.update_event_frame_property(
                session,
                event_frame_id,
                name,
                value,
                updated_by_id=caller_id(),
            )
            result = event_frame_dict(
                session, services.get_event_frame(session, event_frame_id)
            )
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@mcp.tool
@_guard(event_frame_id=(EventFrame, OPERATE))
def delete_event_frame(
    event_frame_id: int, confirm: bool = False
) -> dict:
    """Delete an event frame and any nested batches inside it (destructive).

    Recorded readings and tags are NOT deleted -- a batch is only a window over
    them. Without ``confirm=true`` this previews.
    """
    with _Session() as session:
        try:
            frame = services.get_event_frame(session, event_frame_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            child_count = session.scalar(
                select(func.count())
                .select_from(EventFrame)
                .where(EventFrame.parent_id == event_frame_id)
            )
            blockers = services.transfers_blocking_delete(
                session, event_frame_id
            )
            if blockers:
                return {
                    "confirm_required": False,
                    "blocking_transfers": [
                        {"id": t.id, "name": t.name} for t in blockers
                    ],
                    "message": (
                        f"Cannot delete event frame {event_frame_id} "
                        f"({frame.name}): "
                        f"{len(blockers)} transfer(s) still record beer "
                        "moving to or from it. Unlink or delete those "
                        "first."
                    ),
                }
            worked_out = services.calculated_measurements(
                session, frame.event_frame_template_id
            )
            kept = (
                "Readings and tags are kept, except the values "
                f"calculated for it ({', '.join(worked_out)})."
                if worked_out
                else "Readings and tags are kept."
            )
            return {
                "confirm_required": True,
                "event_frame": event_frame_dict(session, frame),
                "nested_count": child_count,
                "message": (
                    f"Would delete event frame {event_frame_id} "
                    f"({frame.name}) and {child_count} nested batch(es). "
                    f"{kept} Call again with confirm=true."
                ),
            }
        try:
            services.delete_event_frame(session, event_frame_id)
            session.commit()
            return {"deleted": event_frame_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@mcp.tool
@_guard(
    event_frame_id=(EventFrame, OPERATE),
    source_event_frame_id=(EventFrame, READ),
    destination_event_frame_id=(EventFrame, READ),
)
def link_transfer(
    event_frame_id: int,
    source_event_frame_id: int | None = None,
    destination_event_frame_id: int | None = None,
    clear_source: bool = False,
    clear_destination: bool = False,
) -> dict:
    """Record where a transfer's beer came from and where it went.

    Use this when the receiving batch did not exist yet when the transfer
    started -- open the brite tank's batch, then point the centrifugation at
    it. Only what you pass changes; ``clear_source`` / ``clear_destination``
    remove a link recorded by mistake.

    Both ends must already be running when the transfer starts, and must stay
    open until it finishes, so a transfer is refused if it falls outside
    either batch's window.

    An end that comes from where the step sits -- a wort cooling's brew, a
    yeast pitch's wort cooling -- is fixed: it cannot be cleared or pointed
    elsewhere, and is filled in here if an older batch is missing it. Any
    other end must be a kind of batch the batch type allows
    (``allowed_sources`` / ``allowed_destinations`` in
    `get_event_frame_template`). An end can be cleared unless the batch type
    requires it: a required source always, a required destination once the
    batch has finished. Give the right batch instead.

    Any ``warnings`` in the result say the batches going into the receiving
    batch hold different values on a list, such as two brands: tell the user.
    """
    with _Session() as session:
        kwargs: dict = {}
        if clear_source:
            kwargs["source_event_frame_id"] = None
        elif source_event_frame_id is not None:
            kwargs["source_event_frame_id"] = source_event_frame_id
        if clear_destination:
            kwargs["destination_event_frame_id"] = None
        elif destination_event_frame_id is not None:
            kwargs["destination_event_frame_id"] = destination_event_frame_id
        try:
            frame = services.link_transfer(
                session, event_frame_id, updated_by_id=caller_id(), **kwargs
            )
            result = _with_property_warnings(session, frame)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@mcp.tool
@_guard(event_frame_id=(EventFrame, READ))
def trace_batch_lineage(
    event_frame_id: int,
    direction: str = "both",
    max_depth: int | None = None,
    max_frames: int = 500,
    exclude_event_frame_template_ids: list[int] | None = None,
) -> dict:
    """Follow beer between batches: where it came from, where it went.

    This is the traceability question a spreadsheet cannot answer -- "which
    brews are in this canning run?" -- walked through every transfer in
    between: packaging back through the brite tank, the centrifugation, the
    fermentation, the wort cooling, to the brews themselves.

    ``direction`` is "upstream" (back towards the raw materials),
    "downstream" (forward to where the beer ended up) or "both". The trail
    is followed to its end; ``max_depth`` is only for asking about the next
    few transfers.

    Yeast makes trails long. A yeast pitch links a fermentation to the one
    its yeast came from, so following everything reaches back through every
    generation of that yeast, and forward from an old brew to most of what
    was made since. To ask whose WORT is in a batch, pass the yeast pitch
    batch type in ``exclude_event_frame_template_ids`` and that kind of
    transfer is not followed. Ask the user which they mean if it is unclear.

    ``max_frames`` stops a very large trail; ``truncated`` in the result says
    a limit cut it short, so nothing is silently missing -- say so, and offer
    to narrow the question or raise the limit. Beer that goes to a brite tank
    and comes back belongs to the same batch, so the trail can legitimately
    loop -- each batch is reported once, at the shortest number of transfers
    from where you started.
    """
    with _Session() as session:
        try:
            result = services.trace_lineage(
                session,
                event_frame_id,
                direction,
                max_depth,
                max_frames,
                exclude_event_frame_template_ids or (),
            )
        except ServiceError as exc:
            return {"error": str(exc)}
        for frame in result["frames"]:
            zone = zone_for_frame(
                session, session.get(EventFrame, frame["id"])
            )
            frame["started_at"] = from_utc(frame["started_at"], zone)
            frame["ended_at"] = (
                from_utc(frame["ended_at"], zone)
                if frame["ended_at"] is not None
                else None
            )
            frame["timezone"] = zone
        return result


@mcp.tool
@_guard()
def list_event_frame_attributes(
    element_id: int | None = None,
    event_frame_attribute_template_id: int | None = None,
) -> list[dict]:
    """List the tags a piece of equipment's batches write through.

    Wiring is per equipment (not per batch): every batch on this element
    records its attribute values on these tags. Each row gives the attribute
    name and the ``tag_id``/``tag_name`` holding the data.
    """
    with _Session() as session:
        rows = services.list_event_frame_attributes(
            session, element_id, event_frame_attribute_template_id
        )
        return [
            event_frame_attribute_dict(session, a)
            for a in _visible(session, rows)
        ]


@mcp.tool
@_guard(event_frame_attribute_id=(EventFrameAttribute, READ))
def get_event_frame_attribute(event_frame_attribute_id: int) -> dict:
    """Return one event frame attribute wiring (with its name and tag)."""
    with _Session() as session:
        try:
            a = services.get_event_frame_attribute(
                session, event_frame_attribute_id
            )
        except ServiceError as exc:
            return {"error": str(exc)}
        return event_frame_attribute_dict(session, a)


@mcp.tool
@_guard()
def list_measurement_views(
    event_frame_template_id: int | None = None,
) -> list[dict]:
    """List measurement views, optionally one batch type's.

    A view is a named choice of a batch type's measurements, such as "Daily
    checks" on a fermentation, that staff use to narrow a batch's page.
    ``measurements`` are the ones it shows. ``is_default`` marks the one a
    batch opens on; with none, it opens on "All", which shows everything,
    is always offered and is not listed here.
    """
    with _Session() as session:
        rows = services.list_measurement_views(
            session, event_frame_template_id
        )
        return [measurement_view_dict(v) for v in _visible(session, rows)]


@_guard()
def list_measurement_units(enterprise_id: int | None = None) -> list[dict]:
    """List measurement units, optionally filtered by enterprise (admin)."""
    with _Session() as session:
        units = services.list_measurement_units(session, enterprise_id)
        return [unit_dict(u) for u in _visible(session, units)]


@_guard(enterprise_id=(Enterprise, CONFIGURE))
def create_measurement_unit(
    enterprise_id: int,
    abbreviation: str,
    name: str,
    description: str | None = None,
) -> dict:
    """Create a measurement unit under an enterprise (admin, write).

    ``abbreviation`` and ``name`` must be unique within the enterprise.
    Returns the created unit, or an ``error`` describing the rule it broke.
    """
    with _Session() as session:
        try:
            unit = services.create_measurement_unit(
                session, enterprise_id, abbreviation, name, description
            )
            result = unit_dict(unit)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(unit_id=(MeasurementUnit, CONFIGURE))
def update_measurement_unit(
    unit_id: int,
    abbreviation: str | None = None,
    name: str | None = None,
    description: str | None = None,
) -> dict:
    """Update a measurement unit; only provided fields change (admin)."""
    with _Session() as session:
        try:
            unit = services.update_measurement_unit(
                session, unit_id, abbreviation, name, description
            )
            result = unit_dict(unit)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(unit_id=(MeasurementUnit, CONFIGURE))
def delete_measurement_unit(unit_id: int, confirm: bool = False) -> dict:
    """Delete a measurement unit (admin, destructive).

    Without ``confirm=true`` this only previews and does not delete; call
    again with ``confirm=true`` to remove it. Refuses if any tag still
    references the unit.
    """
    with _Session() as session:
        try:
            unit = services.get_measurement_unit(session, unit_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            return {
                "confirm_required": True,
                "unit": unit_dict(unit),
                "message": (
                    f"Would delete measurement unit {unit_id} "
                    f"({unit.name}). Call again with confirm=true."
                ),
            }
        try:
            services.delete_measurement_unit(session, unit_id)
            session.commit()
            return {"deleted": unit_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(enterprise_id=(Enterprise, CONFIGURE))
def add_default_measurement_units(enterprise_id: int) -> dict:
    """Add the standard brewing measurement units to a company (admin).

    New companies already get these. Use this to backfill a company created
    before the defaults existed, or one whose units were cleared. Safe to
    call twice: units that already exist (by symbol or name) are skipped,
    not duplicated, and nothing existing is renamed or removed.
    """
    with _Session() as session:
        try:
            added = services.add_default_measurement_units(
                session, enterprise_id
            )
            result = {
                "enterprise_id": enterprise_id,
                "added": [unit_dict(u) for u in added],
                "added_count": len(added),
                "skipped_count": (
                    len(services.DEFAULT_MEASUREMENT_UNITS) - len(added)
                ),
            }
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard()
def list_lookups(enterprise_id: int | None = None) -> list[dict]:
    """List lookups, optionally filtered by enterprise (admin)."""
    with _Session() as session:
        rows = services.list_lookups(session, enterprise_id)
        return [lookup_dict(lk) for lk in _visible(session, rows)]


@_guard(enterprise_id=(Enterprise, CONFIGURE))
def create_lookup(enterprise_id: int, name: str) -> dict:
    """Create a list of text options (admin, write).

    Use a list wherever a measurement is text rather than a number -- vessel
    status, brand. Add its options with `create_lookup_value`.
    """
    with _Session() as session:
        try:
            lookup = services.create_lookup(session, enterprise_id, name)
            result = lookup_dict(lookup)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(lookup_id=(Lookup, CONFIGURE))
def update_lookup(lookup_id: int, name: str | None = None) -> dict:
    """Rename a lookup (admin, write)."""
    with _Session() as session:
        try:
            lookup = services.update_lookup(session, lookup_id, name)
            result = lookup_dict(lookup)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(lookup_id=(Lookup, CONFIGURE))
def delete_lookup(lookup_id: int, confirm: bool = False) -> dict:
    """Delete a lookup and its values (admin, destructive).

    Without ``confirm=true`` this only previews. Refuses if a tag uses the
    lookup or a recorded reading references one of its values.
    """
    with _Session() as session:
        try:
            lookup = services.get_lookup(session, lookup_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            return {
                "confirm_required": True,
                "lookup": lookup_dict(lookup),
                "message": (
                    f"Would delete lookup {lookup_id} ({lookup.name}) "
                    "and its values. Call again with confirm=true."
                ),
            }
        try:
            services.delete_lookup(session, lookup_id)
            session.commit()
            return {"deleted": lookup_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard()
def list_lookup_values(lookup_id: int) -> list[dict]:
    """List the options on a list.

    Read these rather than assuming -- every brewery names its vessel statuses
    and brands differently.
    """
    with _Session() as session:
        rows = services.list_lookup_values(session, lookup_id)
        return [lookup_value_dict(v) for v in _visible(session, rows)]


@_guard(lookup_id=(Lookup, CONFIGURE))
def create_lookup_value(
    lookup_id: int, name: str, is_selectable: bool = True
) -> dict:
    """Create a value under a lookup (admin, write)."""
    with _Session() as session:
        try:
            value = services.create_lookup_value(
                session, lookup_id, name, is_selectable
            )
            result = lookup_value_dict(value)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(value_id=(LookupValue, CONFIGURE))
def update_lookup_value(
    value_id: int,
    name: str | None = None,
    is_selectable: bool | None = None,
) -> dict:
    """Update a lookup value; only provided fields change (admin)."""
    with _Session() as session:
        try:
            value = services.update_lookup_value(
                session, value_id, name, is_selectable
            )
            result = lookup_value_dict(value)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(value_id=(LookupValue, CONFIGURE))
def delete_lookup_value(value_id: int, confirm: bool = False) -> dict:
    """Delete a lookup value (admin, destructive).

    Without ``confirm=true`` this only previews. Refuses if any recorded
    reading references the value.
    """
    with _Session() as session:
        try:
            value = services.get_lookup_value(session, value_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            return {
                "confirm_required": True,
                "lookup_value": lookup_value_dict(value),
                "message": (
                    f"Would delete lookup value {value_id} "
                    f"({value.name}). Call again with confirm=true."
                ),
            }
        try:
            services.delete_lookup_value(session, value_id)
            session.commit()
            return {"deleted": value_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(tag_id=(Tag, READ))
def get_tag(tag_id: int) -> dict:
    """Return one tag's full configuration by id (admin).

    Use the operator `list_tags` to browse tags in an area; this returns the
    raw config fields (lookup_id, measurement_unit_id) needed for editing.
    """
    with _Session() as session:
        try:
            return tag_dict(services.get_tag(session, tag_id))
        except ServiceError as exc:
            return {"error": str(exc)}


@_guard(
    area_id=(Area, CONFIGURE),
    lookup_id=(Lookup, READ),
    measurement_unit_id=(MeasurementUnit, READ),
)
def create_tag(
    area_id: int,
    name: str,
    description: str | None = None,
    lookup_id: int | None = None,
    measurement_unit_id: int | None = None,
) -> dict:
    """Create a tag under an area (admin, write).

    A tag is either lookup-typed (pass ``lookup_id``) or numeric (pass
    ``measurement_unit_id``, or neither) — not both. Any referenced lookup or
    unit must belong to the area's enterprise.
    """
    with _Session() as session:
        try:
            tag = services.create_tag(
                session,
                area_id,
                name,
                description,
                lookup_id,
                measurement_unit_id,
            )
            result = tag_dict(tag)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(tag_id=(Tag, CONFIGURE))
def update_tag(
    tag_id: int,
    name: str | None = None,
    description: str | None = None,
) -> dict:
    """Update a tag's name and/or description (admin, write).

    Changing a tag's type (lookup vs numeric) is not supported here.
    """
    with _Session() as session:
        try:
            tag = services.update_tag(session, tag_id, name, description)
            result = tag_dict(tag)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(tag_id=(Tag, CONFIGURE))
def delete_tag(tag_id: int, confirm: bool = False) -> dict:
    """Delete a tag and all of its recorded readings (admin, destructive).

    Readings cannot outlive their tag, so they go with it. Without
    ``confirm=true`` this previews how many readings would be destroyed and
    over what period. Refused while an element or event frame attribute is
    still wired to the tag.
    """
    with _Session() as session:
        try:
            tag = services.get_tag(session, tag_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            count, first, last = session.execute(
                select(
                    func.count(TagValue.id),
                    func.min(TagValue.observed_at),
                    func.max(TagValue.observed_at),
                ).where(TagValue.tag_id == tag_id)
            ).one()
            zone = zone_for_tag(session, tag)
            span = (
                f" recorded between {from_utc(first, zone)} and "
                f"{from_utc(last, zone)}"
                if count
                else ""
            )
            return {
                "confirm_required": True,
                "tag": tag_dict(tag),
                "reading_count": count,
                "first_reading": (
                    from_utc(first, zone) if count else None
                ),
                "last_reading": from_utc(last, zone) if count else None,
                "timezone": zone,
                "message": (
                    f"Would delete tag {tag_id} ({tag.name}) and its "
                    f"{count} reading(s){span}. This cannot be undone. "
                    "Call again with confirm=true."
                ),
            }
        try:
            services.delete_tag(session, tag_id)
            session.commit()
            return {"deleted": tag_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(area_id=(Area, READ))
def get_area(area_id: int) -> dict:
    """Return one area's full configuration by id (admin).

    Use the operator `list_areas` to browse areas within a site.
    """
    with _Session() as session:
        try:
            return area_dict(services.get_area(session, area_id))
        except ServiceError as exc:
            return {"error": str(exc)}


@_guard(site_id=(Site, CONFIGURE))
def create_area(
    site_id: int,
    abbreviation: str,
    name: str,
    description: str | None = None,
) -> dict:
    """Create an area within a brewery (admin, write).

    A physical zone -- brewhouse, cellar, packaging -- or a virtual grouping
    such as utilities for boilers, glycol and compressed air. Areas hold the
    tags for the equipment in them.
    """
    with _Session() as session:
        try:
            area = services.create_area(
                session, site_id, abbreviation, name, description
            )
            result = area_dict(area)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(area_id=(Area, CONFIGURE))
def update_area(
    area_id: int,
    abbreviation: str | None = None,
    name: str | None = None,
    description: str | None = None,
) -> dict:
    """Update an area; only provided fields change (admin, write)."""
    with _Session() as session:
        try:
            area = services.update_area(
                session, area_id, abbreviation, name, description
            )
            result = area_dict(area)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(area_id=(Area, CONFIGURE))
def delete_area(area_id: int, confirm: bool = False) -> dict:
    """Delete an area and its tags (admin, destructive).

    Without ``confirm=true`` this previews and reports how many tags would be
    removed. Refuses if any recorded reading exists under the area's tags.
    """
    with _Session() as session:
        try:
            area = services.get_area(session, area_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            tag_count = session.scalar(
                select(func.count())
                .select_from(Tag)
                .where(Tag.area_id == area_id)
            )
            return {
                "confirm_required": True,
                "area": area_dict(area),
                "tag_count": tag_count,
                "message": (
                    f"Would delete area {area_id} ({area.name}) and its "
                    f"{tag_count} tag(s). Refused if any readings exist. "
                    "Call again with confirm=true."
                ),
            }
        try:
            services.delete_area(session, area_id)
            session.commit()
            return {"deleted": area_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(site_id=(Site, READ))
def get_site(site_id: int) -> dict:
    """Return one site's full configuration by id (admin).

    Use the operator `list_sites` to browse sites within an enterprise.
    """
    with _Session() as session:
        try:
            return site_dict(services.get_site(session, site_id))
        except ServiceError as exc:
            return {"error": str(exc)}


@_guard(enterprise_id=(Enterprise, CONFIGURE_ENTERPRISE))
def create_site(
    enterprise_id: int,
    abbreviation: str,
    name: str,
    description: str | None = None,
    timezone: str = "UTC",
) -> dict:
    """Create a brewery location (admin, write).

    Usually named for the place ("Atlanta") or the house name ("Brew 1").
    ``timezone`` is an IANA name (e.g. "America/New_York"); every reading and
    batch time at this site is entered and displayed in it, so set it now.
    Defaults to "UTC".
    """
    with _Session() as session:
        try:
            site = services.create_site(
                session,
                enterprise_id,
                abbreviation,
                name,
                description,
                timezone,
            )
            result = site_dict(site)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(site_id=(Site, CONFIGURE))
def update_site(
    site_id: int,
    abbreviation: str | None = None,
    name: str | None = None,
    description: str | None = None,
    timezone: str | None = None,
) -> dict:
    """Update a site; only provided fields change (admin, write).

    ``timezone`` is an IANA name (e.g. "America/New_York").
    """
    with _Session() as session:
        try:
            site = services.update_site(
                session,
                site_id,
                abbreviation,
                name,
                description,
                timezone,
            )
            result = site_dict(site)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(site_id=(Site, CONFIGURE_ENTERPRISE))
def delete_site(site_id: int, confirm: bool = False) -> dict:
    """Delete a site and its areas/tags (admin, destructive).

    Without ``confirm=true`` this previews and reports how many areas and tags
    would be removed. Refuses if any recorded reading exists under the site.
    """
    with _Session() as session:
        try:
            site = services.get_site(session, site_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            area_count = session.scalar(
                select(func.count())
                .select_from(Area)
                .where(Area.site_id == site_id)
            )
            tag_count = session.scalar(
                select(func.count())
                .select_from(Tag)
                .join(Area, Tag.area_id == Area.id)
                .where(Area.site_id == site_id)
            )
            return {
                "confirm_required": True,
                "site": site_dict(site),
                "area_count": area_count,
                "tag_count": tag_count,
                "message": (
                    f"Would delete site {site_id} ({site.name}) with its "
                    f"{area_count} area(s) and {tag_count} tag(s). Refused "
                    "if any readings exist. Call again with confirm=true."
                ),
            }
        try:
            services.delete_site(session, site_id)
            session.commit()
            return {"deleted": site_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(enterprise_id=(Enterprise, READ))
def get_enterprise(enterprise_id: int) -> dict:
    """Return one enterprise's full configuration by id (admin).

    Use the operator `list_enterprises` to browse all enterprises.
    """
    with _Session() as session:
        try:
            return enterprise_dict(
                services.get_enterprise(session, enterprise_id)
            )
        except ServiceError as exc:
            return {"error": str(exc)}


@_guard(superuser=True)
def create_enterprise(
    abbreviation: str,
    name: str,
    description: str | None = None,
) -> dict:
    """Create an enterprise (admin, write).

    ``abbreviation`` and ``name`` are globally unique. The company starts
    with the standard brewing measurement units (°C, °P, bbl, hL, IBU, ...);
    list them before creating one, and add only what is missing.
    """
    with _Session() as session:
        try:
            ent = services.create_enterprise(
                session, abbreviation, name, description
            )
            result = enterprise_dict(ent)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(enterprise_id=(Enterprise, CONFIGURE))
def update_enterprise(
    enterprise_id: int,
    abbreviation: str | None = None,
    name: str | None = None,
    description: str | None = None,
) -> dict:
    """Update an enterprise; only provided fields change (admin, write)."""
    with _Session() as session:
        try:
            ent = services.update_enterprise(
                session, enterprise_id, abbreviation, name, description
            )
            result = enterprise_dict(ent)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(superuser=True)
def delete_enterprise(enterprise_id: int, confirm: bool = False) -> dict:
    """Delete an enterprise and its entire subtree (admin, destructive).

    Without ``confirm=true`` this previews and reports the full blast radius
    (sites, areas, tags, lookups, measurement units). Refuses if any recorded
    reading exists under the enterprise, or if any of its lookup values are
    referenced by a reading.
    """
    with _Session() as session:
        try:
            ent = services.get_enterprise(session, enterprise_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            sites = session.scalar(
                select(func.count())
                .select_from(Site)
                .where(Site.enterprise_id == enterprise_id)
            )
            areas = session.scalar(
                select(func.count())
                .select_from(Area)
                .join(Site, Area.site_id == Site.id)
                .where(Site.enterprise_id == enterprise_id)
            )
            tags = session.scalar(
                select(func.count())
                .select_from(Tag)
                .join(Area, Tag.area_id == Area.id)
                .join(Site, Area.site_id == Site.id)
                .where(Site.enterprise_id == enterprise_id)
            )
            lookups = session.scalar(
                select(func.count())
                .select_from(Lookup)
                .where(Lookup.enterprise_id == enterprise_id)
            )
            units = session.scalar(
                select(func.count())
                .select_from(MeasurementUnit)
                .where(MeasurementUnit.enterprise_id == enterprise_id)
            )
            return {
                "confirm_required": True,
                "enterprise": enterprise_dict(ent),
                "site_count": sites,
                "area_count": areas,
                "tag_count": tags,
                "lookup_count": lookups,
                "measurement_unit_count": units,
                "message": (
                    f"Would delete enterprise {enterprise_id} "
                    f"({ent.name}) and its entire subtree: {sites} site(s), "
                    f"{areas} area(s), {tags} tag(s), {lookups} lookup(s), "
                    f"{units} measurement unit(s). Refused if any readings "
                    "exist. Call again with confirm=true."
                ),
            }
        try:
            services.delete_enterprise(session, enterprise_id)
            session.commit()
            return {"deleted": enterprise_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard()
def list_element_templates(site_id: int | None = None) -> list[dict]:
    """List element templates, optionally filtered by site (admin).

    Each row includes ``parent_id`` (null for a top-level template), so the
    site's template tree can be reconstructed from the flat list.
    """
    with _Session() as session:
        rows = services.list_element_templates(session, site_id)
        return [element_template_dict(t) for t in _visible(session, rows)]


@_guard(
    site_id=(Site, CONFIGURE),
    parent_id=(ElementTemplate, CONFIGURE),
)
def create_element_template(
    site_id: int,
    name: str,
    description: str | None = None,
    parent_id: int | None = None,
    exclusive: bool = True,
) -> dict:
    """Define a KIND of equipment (admin, write).

    One template per kind -- "Fermenter", "Kettle", "Mash Mixer" -- not one
    per vessel; the individual vessels are created later as elements. Pass
    ``parent_id`` to nest a kind inside another (a Mash Mixer within a
    Brewhouse). Name is unique within the site.

    ``exclusive`` (default true) means only one batch at a time can run on a
    vessel of this kind -- right for a mash mixer or fermenter. Set it false
    for umbrella equipment such as a brewhouse, where several brews can be in
    progress at once. Batches on non-exclusive equipment hold properties
    only, never measurements, since overlapping batches would share the
    readings.
    """
    with _Session() as session:
        try:
            t = services.create_element_template(
                session, site_id, name, description, parent_id, exclusive
            )
            result = element_template_dict(t)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(
    template_id=(ElementTemplate, CONFIGURE),
    parent_id=(ElementTemplate, CONFIGURE),
)
def update_element_template(
    template_id: int,
    name: str | None = None,
    description: str | None = None,
    parent_id: int | None = None,
    make_top_level: bool = False,
    exclusive: bool | None = None,
) -> dict:
    """Update an element template (admin, write).

    Re-parenting: set ``parent_id`` to move the template under another
    template (same site, no cycles), or set ``make_top_level=true`` to
    promote it to a top-level template. Leave both unset to keep the current
    parent. ``name``/``description``/``exclusive`` change only when provided.
    Making equipment non-exclusive is refused while a batch type on it has
    a measurement; the refusal names them.
    """
    with _Session() as session:
        try:
            if make_top_level:
                t = services.update_element_template(
                    session,
                    template_id,
                    name,
                    description,
                    parent_id=None,
                    exclusive=exclusive,
                )
            elif parent_id is not None:
                t = services.update_element_template(
                    session,
                    template_id,
                    name,
                    description,
                    parent_id=parent_id,
                    exclusive=exclusive,
                )
            else:
                t = services.update_element_template(
                    session,
                    template_id,
                    name,
                    description,
                    exclusive=exclusive,
                )
            result = element_template_dict(t)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(template_id=(ElementTemplate, CONFIGURE))
def delete_element_template(
    template_id: int, confirm: bool = False
) -> dict:
    """Delete an element template (admin, destructive).

    Without ``confirm=true`` this previews and reports the child count.
    Refuses if the template has child templates (delete or reparent those
    first).
    """
    with _Session() as session:
        try:
            t = services.get_element_template(session, template_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            child_count = session.scalar(
                select(func.count())
                .select_from(ElementTemplate)
                .where(ElementTemplate.parent_id == template_id)
            )
            return {
                "confirm_required": True,
                "element_template": element_template_dict(t),
                "child_count": child_count,
                "message": (
                    f"Would delete element template {template_id} "
                    f"({t.name}). Refused if it has children "
                    f"({child_count}). Call again with confirm=true."
                ),
            }
        try:
            services.delete_element_template(session, template_id)
            session.commit()
            return {"deleted": template_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(
    element_template_id=(ElementTemplate, CONFIGURE),
    tag_area_id=(Area, CONFIGURE),
    parent_id=(Element, CONFIGURE),
)
def create_element(
    element_template_id: int,
    name: str,
    description: str | None = None,
    tag_area_id: int | None = None,
    parent_id: int | None = None,
) -> dict:
    """Create one actual piece of equipment (admin, write).

    This is a specific vessel or machine -- FV01, Kettle 2 -- instancing a
    kind defined by ``element_template_id``. Give it ``tag_area_id`` (an area
    in the same site) and its measurements are wired up automatically, so
    define the kind's attributes before creating the equipment. Pass
    ``parent_id`` when this sits inside another piece of equipment (a mash
    mixer within a brewhouse).
    """
    with _Session() as session:
        try:
            el = services.create_element(
                session,
                element_template_id,
                name,
                description,
                tag_area_id,
                parent_id,
            )
            result = element_dict(el)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(
    element_id=(Element, CONFIGURE),
    tag_area_id=(Area, CONFIGURE),
    parent_id=(Element, CONFIGURE),
)
def update_element(
    element_id: int,
    name: str | None = None,
    description: str | None = None,
    tag_area_id: int | None = None,
    clear_tag_area: bool = False,
    parent_id: int | None = None,
) -> dict:
    """Update an element (admin, write).

    ``name``/``description`` change when provided. Set ``tag_area_id`` to
    assign a tag area (same site), or ``clear_tag_area=true`` to unassign it.
    Set ``parent_id`` to move the element under another valid parent (one
    instancing the template's parent template). The element's template can't
    be changed.
    """
    kwargs: dict = {}
    if clear_tag_area:
        kwargs["tag_area_id"] = None
    elif tag_area_id is not None:
        kwargs["tag_area_id"] = tag_area_id
    if parent_id is not None:
        kwargs["parent_id"] = parent_id
    with _Session() as session:
        try:
            el = services.update_element(
                session, element_id, name, description, **kwargs
            )
            result = element_dict(el)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(element_id=(Element, CONFIGURE))
def delete_element(element_id: int, confirm: bool = False) -> dict:
    """Delete an element (admin, destructive).

    Without ``confirm=true`` this previews and reports the child count.
    Refuses if the element has child elements.
    """
    with _Session() as session:
        try:
            el = services.get_element(session, element_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            child_count = session.scalar(
                select(func.count())
                .select_from(Element)
                .where(Element.parent_id == element_id)
            )
            return {
                "confirm_required": True,
                "element": element_dict(el),
                "child_count": child_count,
                "message": (
                    f"Would delete element {element_id} ({el.name}). "
                    f"Refused if it has children ({child_count}). Call "
                    "again with confirm=true."
                ),
            }
        try:
            services.delete_element(session, element_id)
            session.commit()
            return {"deleted": element_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard()
def list_element_attribute_templates(
    element_template_id: int | None = None,
) -> list[dict]:
    """List element attribute templates, optionally filtered by template.

    Each attribute template defines an attribute (name + optional lookup or
    measurement unit) on an element template.
    """
    with _Session() as session:
        rows = services.list_element_attribute_templates(
            session, element_template_id
        )
        return [attribute_template_dict(t) for t in _visible(session, rows)]


@_guard(
    element_template_id=(ElementTemplate, CONFIGURE),
    lookup_id=(Lookup, READ),
    measurement_unit_id=(MeasurementUnit, READ),
)
def create_element_attribute_template(
    element_template_id: int,
    name: str,
    description: str | None = None,
    lookup_id: int | None = None,
    measurement_unit_id: int | None = None,
) -> dict:
    """Define a measurement that a kind of equipment carries (admin, write).

    For example temperature or pressure on a Fermenter. Numeric measurements
    take ``measurement_unit_id``; text measurements (a vessel status, a brand)
    take ``lookup_id`` naming the list of options -- one or the other, never
    both. Every vessel of this kind gets the measurement automatically, and
    existing vessels are updated too.
    """
    with _Session() as session:
        try:
            t = services.create_element_attribute_template(
                session,
                element_template_id,
                name,
                description,
                lookup_id,
                measurement_unit_id,
            )
            result = attribute_template_dict(t)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(attribute_template_id=(ElementAttributeTemplate, CONFIGURE))
def update_element_attribute_template(
    attribute_template_id: int,
    name: str | None = None,
    description: str | None = None,
) -> dict:
    """Update an attribute template's name and/or description (admin, write).

    Changing its type (lookup vs numeric) is not supported here.
    """
    with _Session() as session:
        try:
            t = services.update_element_attribute_template(
                session, attribute_template_id, name, description
            )
            result = attribute_template_dict(t)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(attribute_template_id=(ElementAttributeTemplate, CONFIGURE))
def delete_element_attribute_template(
    attribute_template_id: int, confirm: bool = False
) -> dict:
    """Delete an attribute template (admin, destructive).

    Without ``confirm=true`` this only previews.
    """
    with _Session() as session:
        try:
            t = services.get_element_attribute_template(
                session, attribute_template_id
            )
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            return {
                "confirm_required": True,
                "element_attribute_template": attribute_template_dict(t),
                "message": (
                    f"Would delete attribute template "
                    f"{attribute_template_id} ({t.name}). Call again with "
                    "confirm=true."
                ),
            }
        try:
            services.delete_element_attribute_template(
                session, attribute_template_id
            )
            session.commit()
            return {"deleted": attribute_template_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(
    element_id=(Element, CONFIGURE),
    element_attribute_template_id=(ElementAttributeTemplate, READ),
    tag_id=(Tag, CONFIGURE),
)
def wire_element_attribute(
    element_id: int,
    element_attribute_template_id: int,
    tag_id: int | None = None,
) -> dict:
    """Wire an attribute template onto an element (admin, write).

    Attributes are normally wired automatically when an element is created (or
    gains a tag area, or when a new attribute template is added), so this is
    for the manual case -- in particular, passing ``tag_id`` links an existing
    tag instead of auto-creating one. Without ``tag_id``, the tag is found or
    created by generated name (e.g. ``Cellar.FV01.Temperature``).
    """
    with _Session() as session:
        try:
            element = services.get_element(session, element_id)
            template = services.get_element_attribute_template(
                session, element_attribute_template_id
            )
            ea = services.wire_element_attribute(
                session, element, template, tag_id
            )
            result = element_attribute_dict(session, ea)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(element_attribute_id=(ElementAttribute, CONFIGURE))
def unwire_element_attribute(
    element_attribute_id: int, confirm: bool = False
) -> dict:
    """Remove an element attribute (admin, destructive).

    An auto-created tag is deleted with it only when it is disposable (no
    readings, nothing else wired to it); a tag carrying history or an adopted
    tag is left standing. Without ``confirm=true`` this only previews.
    """
    with _Session() as session:
        try:
            ea = services.get_element_attribute(
                session, element_attribute_id
            )
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            readings = session.scalar(
                select(func.count())
                .select_from(TagValue)
                .where(TagValue.tag_id == ea.tag_id)
            )
            if not ea.owns_tag:
                fate = "its tag was adopted and will be left in place"
            elif readings:
                fate = (
                    f"its tag has {readings} reading(s) and will be left "
                    "standing"
                )
            else:
                fate = "its tag would be deleted too (if unused elsewhere)"
            return {
                "confirm_required": True,
                "element_attribute": element_attribute_dict(session, ea),
                "tag_reading_count": readings,
                "message": (
                    f"Would remove element attribute "
                    f"{element_attribute_id}; {fate}. Call again with "
                    "confirm=true."
                ),
            }
        try:
            services.unwire_element_attribute(
                session, element_attribute_id
            )
            session.commit()
            return {"removed": element_attribute_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(
    element_template_id=(ElementTemplate, CONFIGURE),
    parent_id=(EventFrameTemplate, CONFIGURE),
    allowed_source_template_ids=(EventFrameTemplate, READ),
    allowed_destination_template_ids=(EventFrameTemplate, READ),
)
def create_event_frame_template(
    element_template_id: int,
    name: str,
    step_order: int | None = None,
    description: str | None = None,
    parent_id: int | None = None,
    parent_flow: str | None = None,
    allowed_source_template_ids: list[int] | None = None,
    allowed_destination_template_ids: list[int] | None = None,
    source_required: bool = False,
    destination_required: bool = False,
) -> dict:
    """Define a KIND of batch that a kind of equipment runs (admin, write).

    A "Brew" on the brewhouse, a "Fermentation" on the fermenter, a "Canning
    Run" on the canning line. Pass ``parent_id`` to nest a batch inside
    another -- a Mashing within a Brew -- which requires this batch's
    equipment to sit directly inside the parent batch's equipment.

    When nesting, ``step_order`` says which step this is within the parent
    batch -- Mashing 1, Lautering 2, Boil 3 -- and no two steps under the
    same parent can share a number. A batch type that isn't nested inside
    another doesn't need one.

    If the step moves beer out of, or into, the batch it sits inside, say so
    with ``parent_flow`` and that end of the transfer is recorded on every
    batch of this type without anyone entering it: "source" when the step
    draws from its parent (wort cooling inside a brew -- the wort comes from
    that brew), "destination" when it delivers into its parent (a yeast pitch
    inside a wort cooling). Leave it out for a step that moves nothing, like
    mashing. Only a nested batch type can have one.

    ``allowed_source_template_ids`` / ``allowed_destination_template_ids``
    are the kinds of batch this one can take beer from and send it to: a wort
    cooling goes to a Fermentation; a centrifugation comes from a
    Fermentation and goes to a Conditioning. An end left out can't be linked,
    and staff aren't offered it. Only the batch that records the move needs
    them -- the Fermentation needs nothing for a wort cooling to go to it. A
    batch type that can link to its own kind is added with
    `update_event_frame_template` afterwards.

    ``source_required`` stops a batch of this type starting without a
    source, and ``destination_required`` stops it finishing without a
    destination. Each needs that end to allow something.
    """
    with _Session() as session:
        try:
            t = services.create_event_frame_template(
                session,
                element_template_id,
                name,
                step_order,
                description,
                parent_id,
                parent_flow,
                allowed_source_template_ids or (),
                allowed_destination_template_ids or (),
                source_required,
                destination_required,
            )
            result = event_frame_template_dict(t)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(
    template_id=(EventFrameTemplate, CONFIGURE),
    parent_id=(EventFrameTemplate, CONFIGURE),
    allowed_source_template_ids=(EventFrameTemplate, READ),
    allowed_destination_template_ids=(EventFrameTemplate, READ),
)
def update_event_frame_template(
    template_id: int,
    name: str | None = None,
    description: str | None = None,
    parent_id: int | None = None,
    make_top_level: bool = False,
    step_order: int | None = None,
    parent_flow: str | None = None,
    clear_parent_flow: bool = False,
    allowed_source_template_ids: list[int] | None = None,
    allowed_destination_template_ids: list[int] | None = None,
    source_required: bool | None = None,
    destination_required: bool | None = None,
) -> dict:
    """Update an event frame template (admin, write).

    Re-parent by setting ``parent_id`` (A1 mirror still applies) or
    ``make_top_level=true``; leave both unset to keep the current parent.
    ``name``/``description`` change only when provided. ``step_order``
    re-positions this step among the other steps under the same parent --
    that number has to be free. Promoting a batch type out to the top level
    resets it to 1.

    ``parent_flow`` ("source" or "destination") marks the step as moving beer
    out of, or into, the batch it sits inside; ``clear_parent_flow=true``
    removes that. Batches already recorded are not rewritten -- they pick the
    rule up the next time their transfer is linked.

    ``allowed_source_template_ids`` / ``allowed_destination_template_ids``
    each REPLACE the whole list of batch types that end can be, so include
    the ones to keep; ``[]`` means that end can't be linked, and leaving it
    out changes nothing. Links already recorded stay. Setting
    ``parent_flow`` empties the list for that end.

    ``source_required`` stops a batch of this type starting without a
    source, and ``destination_required`` stops it finishing without a
    destination; false makes the end optional again. Batches already
    finished are left alone, but one running now needs its destination to
    finish. Check first that staff record the batches it would need.
    """
    with _Session() as session:
        kwargs: dict = {
            "step_order": step_order,
            "allowed_source_template_ids": allowed_source_template_ids,
            "allowed_destination_template_ids": (
                allowed_destination_template_ids
            ),
            "is_source_required": source_required,
            "is_destination_required": destination_required,
        }
        if make_top_level:
            kwargs["parent_id"] = None
        elif parent_id is not None:
            kwargs["parent_id"] = parent_id
        if clear_parent_flow:
            kwargs["parent_flow"] = None
        elif parent_flow is not None:
            kwargs["parent_flow"] = parent_flow
        try:
            t = services.update_event_frame_template(
                session, template_id, name, description, **kwargs
            )
            result = event_frame_template_dict(t)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(template_id=(EventFrameTemplate, CONFIGURE))
def delete_event_frame_template(
    template_id: int, confirm: bool = False
) -> dict:
    """Delete an event frame template (admin, destructive).

    Without ``confirm=true`` this previews and reports the child count.
    Refuses if the template has child templates.
    """
    with _Session() as session:
        try:
            t = services.get_event_frame_template(session, template_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            child_count = session.scalar(
                select(func.count())
                .select_from(EventFrameTemplate)
                .where(EventFrameTemplate.parent_id == template_id)
            )
            return {
                "confirm_required": True,
                "event_frame_template": event_frame_template_dict(t),
                "child_count": child_count,
                "message": (
                    f"Would delete event frame template {template_id} "
                    f"({t.name}). Refused if it has children "
                    f"({child_count}). Call again with confirm=true."
                ),
            }
        try:
            services.delete_event_frame_template(session, template_id)
            session.commit()
            return {"deleted": template_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard()
def list_event_frame_attribute_templates(
    event_frame_template_id: int | None = None,
) -> list[dict]:
    """List event frame attribute templates (admin, read).

    Each defines an attribute (name + optional lookup or unit) on an event
    frame template, with default start/end values applied at the frame's
    boundaries.
    """
    with _Session() as session:
        rows = services.list_event_frame_attribute_templates(
            session, event_frame_template_id
        )
        return [
            event_frame_attribute_template_dict(t)
            for t in _visible(session, rows)
        ]


@_guard(
    event_frame_template_id=(EventFrameTemplate, CONFIGURE),
    lookup_id=(Lookup, READ),
    measurement_unit_id=(MeasurementUnit, READ),
    default_start_lookup_value_id=(LookupValue, READ),
    default_end_lookup_value_id=(LookupValue, READ),
)
def create_event_frame_attribute_template(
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
    inputs: dict[str, str] | None = None,
    decimal_places: int | None = None,
) -> dict:
    """Define something recorded on a kind of batch (admin, write).

    Numeric measurements take ``measurement_unit_id``; text ones take
    ``lookup_id``. The defaults are recorded automatically when a batch starts
    and ends -- so a Fermentation's status can be set to "Ready to fill" on
    start and "Empty" on close. Numeric defaults use
    ``default_start_value``/``default_end_value``; text defaults use
    ``default_start_lookup_value_id``/``default_end_lookup_value_id``, which
    must be selectable options on the attribute's list.

    ``is_property=true`` makes it a property instead of a measurement: what
    the batch IS, one value for the whole batch, picked when it starts --
    its brand is the usual one. A property is kept on each batch rather than
    on the equipment's tag, so it is the only safe way to give a batch on
    equipment that runs several at once (a brew on a brewhouse) a value of
    its own: a measurement on such a batch type is refused, and belongs on
    one of its steps instead. Ask the user whether something is a property
    or a measurement when it is not obvious: a brand, a can format or a
    recipe is a property; a gravity, a temperature or a status is a
    measurement. This cannot be changed later. ``is_required=true``
    (properties only) means a batch of this type cannot start without it;
    set it for Brand so grouping by brand has no gaps. A property takes a
    start default at most. A batch type that has no brand, such as a
    cleaning, simply doesn't define one.

    ``calculation`` makes it CALCULATED: a formula over other things
    recorded on the same kind of batch, such as an apparent degree of
    fermentation (%) of ``(OE - Gravity) / OE * 100`` with OE in Plato.
    Numbers, + - * / and brackets only. Each name stands for the attribute
    of that name (underscores for spaces: ``Lower_temperature``); pass
    ``inputs`` ({"name in formula": "attribute name"}) only where they
    differ. Nobody enters or edits a calculated value -- Brewery Pi works
    it out whenever an input changes -- so it is numeric, never required
    and has no defaults. A calculated PROPERTY (``is_property=true``) uses
    properties only and gives one value per batch; a calculated
    measurement follows exactly one measurement and gives a value at each
    of its readings. Adding or subtracting values in different units is
    refused, so write the formula for the units the brewery uses: in
    Plato, ADF has no ``- 1``. Whether it is calculated cannot be changed
    later. Saving it works it out for every batch of this type already
    run, too. Draft the formula with the user and confirm it, with its
    units, before creating it. ``decimal_places`` (0-6, calculated only)
    is how many places its values are shown to, such as 1 for an ADF of
    83.1 %; ask the user, since a formula gives far more digits than
    anyone reads. Left out, values show as stored. It changes only the
    display and can be changed at any time.
    """
    with _Session() as session:
        try:
            t = services.create_event_frame_attribute_template(
                session,
                event_frame_template_id,
                name,
                description,
                lookup_id,
                measurement_unit_id,
                default_start_value,
                default_end_value,
                default_start_lookup_value_id,
                default_end_lookup_value_id,
                is_property,
                is_required,
                calculation,
                inputs,
                decimal_places,
            )
            result = event_frame_attribute_template_dict(t)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(
    attribute_template_id=(EventFrameAttributeTemplate, CONFIGURE),
    default_start_lookup_value_id=(LookupValue, READ),
    default_end_lookup_value_id=(LookupValue, READ),
)
def update_event_frame_attribute_template(
    attribute_template_id: int,
    name: str | None = None,
    description: str | None = None,
    default_start_value: float | None = None,
    default_end_value: float | None = None,
    default_start_lookup_value_id: int | None = None,
    default_end_lookup_value_id: int | None = None,
    is_required: bool | None = None,
    calculation: str | None = None,
    inputs: dict[str, str] | None = None,
    decimal_places: int | None = None,
    clear_decimal_places: bool = False,
) -> dict:
    """Update an event frame attribute template (admin, write).

    Edits name/description, the default values (a provided default is set,
    re-validated against the attribute's type) and/or whether a property is
    required (applies to batches started from then on). Changing the type,
    whether it is a property, or whether it is calculated, is not supported
    here. A calculated one's ``calculation`` and/or ``inputs`` can be
    changed; the formula is checked again as on create, and every batch of
    this type is worked out again with the new one, so no batch mixes two
    formulas. Renaming an input needs no change here: the formula follows
    it. ``decimal_places`` (0-6) sets how many places a calculated one's
    values are shown to; ``clear_decimal_places=true`` shows them as stored
    again. Neither touches the values themselves.
    """
    kwargs: dict = {}
    if default_start_value is not None:
        kwargs["default_start_value"] = default_start_value
    if default_end_value is not None:
        kwargs["default_end_value"] = default_end_value
    if default_start_lookup_value_id is not None:
        kwargs["default_start_lookup_value_id"] = (
            default_start_lookup_value_id
        )
    if default_end_lookup_value_id is not None:
        kwargs["default_end_lookup_value_id"] = default_end_lookup_value_id
    if is_required is not None:
        kwargs["is_required"] = is_required
    if calculation is not None:
        kwargs["calculation"] = calculation
    if inputs is not None:
        kwargs["inputs"] = inputs
    if decimal_places is not None and clear_decimal_places:
        return {
            "error": "give decimal_places or clear_decimal_places, not both"
        }
    if decimal_places is not None:
        kwargs["decimal_places"] = decimal_places
    elif clear_decimal_places:
        kwargs["decimal_places"] = None
    with _Session() as session:
        try:
            t = services.update_event_frame_attribute_template(
                session, attribute_template_id, name, description, **kwargs
            )
            result = event_frame_attribute_template_dict(t)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(attribute_template_id=(EventFrameAttributeTemplate, CONFIGURE))
def delete_event_frame_attribute_template(
    attribute_template_id: int, confirm: bool = False
) -> dict:
    """Delete an event frame attribute template (admin, destructive).

    Without ``confirm=true`` this only previews. Deleting a property deletes
    its value on every batch that has one; the preview says how many.
    Deleting a calculated measurement deletes the values worked out for it
    (they can be worked out again); a measurement entered by hand keeps its
    readings.
    """
    with _Session() as session:
        try:
            t = services.get_event_frame_attribute_template(
                session, attribute_template_id
            )
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            held = services.property_count(session, attribute_template_id)
            also = (
                f" and its value on {held} batch(es)"
                if t.is_property and held
                else ""
            )
            worked_out = (
                services.calculated_reading_count(
                    session, attribute_template_id
                )
                if t.is_calculated and not t.is_property
                else 0
            )
            if worked_out:
                also += f" and its {worked_out} worked-out value(s)"
            return {
                "confirm_required": True,
                "event_frame_attribute_template": (
                    event_frame_attribute_template_dict(t)
                ),
                "batches_with_a_value": held,
                "message": (
                    f"Would delete event frame attribute template "
                    f"{attribute_template_id} ({t.name}){also}. Call again "
                    "with confirm=true."
                ),
            }
        try:
            services.delete_event_frame_attribute_template(
                session, attribute_template_id
            )
            session.commit()
            return {"deleted": attribute_template_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(
    element_id=(Element, CONFIGURE),
    event_frame_attribute_template_id=(EventFrameAttributeTemplate, READ),
    tag_id=(Tag, CONFIGURE),
)
def wire_event_frame_attribute(
    element_id: int,
    event_frame_attribute_template_id: int,
    tag_id: int | None = None,
) -> dict:
    """Wire an event frame attribute template onto an element (admin, write).

    Normally automatic (on element creation, tag-area assignment, or when a
    new attribute template is added), so this is for the manual case --
    notably passing ``tag_id`` to link an existing tag instead of
    auto-creating one.
    """
    with _Session() as session:
        try:
            element = services.get_element(session, element_id)
            template = services.get_event_frame_attribute_template(
                session, event_frame_attribute_template_id
            )
            a = services.wire_event_frame_attribute(
                session, element, template, tag_id
            )
            result = event_frame_attribute_dict(session, a)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(event_frame_attribute_id=(EventFrameAttribute, CONFIGURE))
def unwire_event_frame_attribute(
    event_frame_attribute_id: int, confirm: bool = False
) -> dict:
    """Remove an event frame attribute wiring (admin, destructive).

    An auto-created tag is deleted with it only when it is disposable (no
    readings, nothing else wired to it); otherwise it is left standing.
    """
    with _Session() as session:
        try:
            a = services.get_event_frame_attribute(
                session, event_frame_attribute_id
            )
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            readings = session.scalar(
                select(func.count())
                .select_from(TagValue)
                .where(TagValue.tag_id == a.tag_id)
            )
            if not a.owns_tag:
                fate = "its tag was adopted and will be left in place"
            elif readings:
                fate = (
                    f"its tag has {readings} reading(s) and will be left "
                    "standing"
                )
            else:
                fate = "its tag would be deleted too (if unused elsewhere)"
            return {
                "confirm_required": True,
                "event_frame_attribute": event_frame_attribute_dict(
                    session, a
                ),
                "tag_reading_count": readings,
                "message": (
                    f"Would remove event frame attribute "
                    f"{event_frame_attribute_id}; {fate}. Call again with "
                    "confirm=true."
                ),
            }
        try:
            services.unwire_event_frame_attribute(
                session, event_frame_attribute_id
            )
            session.commit()
            return {"removed": event_frame_attribute_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(
    event_frame_template_id=(EventFrameTemplate, CONFIGURE),
    measurement_ids=(EventFrameAttributeTemplate, READ),
)
def create_measurement_view(
    event_frame_template_id: int,
    name: str,
    measurement_ids: list[int],
    is_default: bool = False,
) -> dict:
    """Create a measurement view on a batch type (admin, write).

    A view narrows a batch's page to some of its measurements, by name, for
    everyone at the site. ``measurement_ids`` are ids from
    ``list_event_frame_attribute_templates``, all of this batch type's own
    (not its steps') and none of them a property. ``is_default`` makes
    batches open on it and takes the default from any other view of the
    batch type. The name "All" is taken: it always shows everything.
    """
    with _Session() as session:
        try:
            view = services.create_measurement_view(
                session,
                event_frame_template_id,
                name,
                measurement_ids,
                is_default,
            )
            result = measurement_view_dict(view)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(
    view_id=(MeasurementView, CONFIGURE),
    measurement_ids=(EventFrameAttributeTemplate, READ),
)
def update_measurement_view(
    view_id: int,
    name: str | None = None,
    measurement_ids: list[int] | None = None,
    is_default: bool | None = None,
) -> dict:
    """Update a measurement view; only provided fields change (admin).

    ``measurement_ids`` replaces the whole list, so include the ones to
    keep. ``is_default=false`` on the default view leaves the batch type
    opening on "All".
    """
    with _Session() as session:
        try:
            view = services.update_measurement_view(
                session, view_id, name, measurement_ids, is_default
            )
            result = measurement_view_dict(view)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(view_id=(MeasurementView, CONFIGURE))
def delete_measurement_view(view_id: int, confirm: bool = False) -> dict:
    """Delete a measurement view (admin, destructive).

    Without ``confirm=true`` this only previews. Measurements and readings
    are kept. Deleting the default leaves the batch type opening on "All".
    """
    with _Session() as session:
        try:
            view = services.get_measurement_view(session, view_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            return {
                "confirm_required": True,
                "measurement_view": measurement_view_dict(view),
                "message": (
                    f"Would delete measurement view {view_id} ({view.name}); "
                    "its measurements and readings are kept. Call again "
                    "with confirm=true."
                ),
            }
        try:
            services.delete_measurement_view(session, view_id)
            session.commit()
            return {"deleted": view_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


def _existing_lists(
    scope: str, enterprise_id: int | None
) -> list[tuple[str, str]] | None:
    """Return (name, options) for the lookups a company already has.

    Only for a "site" workbook. That scope deliberately has no editable
    Lists tab, so this reference is the only way someone filling in a
    further site can see what exists. Unselectable values are included:
    they are still options on the list, and inventing a duplicate to get
    one back is the failure this prevents.
    """
    if scope != "site":
        return None
    with _Session() as session:
        found = [
            (
                lookup.name,
                ", ".join(
                    value.name
                    for value in services.list_lookup_values(
                        session, lookup.id
                    )
                ),
            )
            for lookup in _visible(
                session, services.list_lookups(session, enterprise_id)
            )
        ]
    return found or None


def _company_name(enterprise_id: int | None) -> str | None:
    """Return the company a further site belongs to, if unambiguous.

    ``Site.enterprise_id`` is required, and a site workbook otherwise
    says nothing about which company it is for, so the agent has to
    infer it. With several companies and no id given, this returns None
    and the prompt stays blank: a blank is a question the agent asks,
    where a guess is a site attached to the wrong business.
    """
    with _Session() as session:
        rows = _visible(session, session.scalars(select(Enterprise)))
        if enterprise_id is not None:
            match = next(
                (e for e in rows if e.id == enterprise_id), None
            )
            return match.name if match else None
        return rows[0].name if len(rows) == 1 else None


def _existing_units(enterprise_id: int | None) -> list[tuple[str, str]]:
    """Return (symbol, name) for the measurement units a company has.

    Every scope gets these, not just "site": the "units or list" column
    wants the symbol, and a new company already has the seeded list from
    the moment it exists, so the reference is useful on the first
    workbook as much as the fifth.
    """
    with _Session() as session:
        return [
            (unit.abbreviation, unit.name)
            for unit in _visible(
                session,
                services.list_measurement_units(session, enterprise_id),
            )
        ]


@_guard(enterprise_id=(Enterprise, READ))
def get_configuration_workbook(
    scope: str = "all",
    example: bool = False,
    enterprise_id: int | None = None,
) -> EmbeddedResource | dict:
    """Hand back a spreadsheet for describing a brewery's setup.

    Send the file to the user to fill in and upload back, rather than
    asking for a whole brewery a question at a time. One tab per part of
    the setup: the company and its lists, the site, its equipment, the
    batches each kind of equipment runs, and what gets recorded.

    ``scope`` picks how much of it to include: "all" for a new company
    and its first site, "enterprise" for the company-wide answers alone,
    "site" for one further site at a company that already exists.

    ``example`` fills every tab in for a brewery that does not exist, as
    a reference for what a completed workbook looks like. Never treat a
    returned example as real configuration.

    A "site" workbook also lists the company's existing lists on a
    reference tab, so a further site reuses "FV Status" rather than
    inventing "Fermenter Status" beside it.
    """
    # Validate before touching the database: a bad argument should not
    # cost a query, and the reference reads below run as arguments, which
    # are evaluated before build_from_brief could reject anything.
    if scope not in workbook.SCOPES:
        return {
            "error": "scope must be one of %s" % (workbook.SCOPES,)
        }
    try:
        content = workbook.build_from_brief(
            scope=scope,
            example=example,
            existing_lists=(
                None
                if example
                else _existing_lists(scope, enterprise_id)
            ),
            existing_units=(
                None if example else _existing_units(enterprise_id)
            ),
            company_name=(
                None
                if example or scope != "site"
                else _company_name(enterprise_id)
            ),
        )
    except (ValueError, FileNotFoundError) as exc:
        return {"error": str(exc)}
    name = "brewery-pi-%s%s.xlsx" % (scope, "-example" if example else "")
    return EmbeddedResource(
        type="resource",
        resource=BlobResourceContents(
            uri="file:///%s" % name,
            mime_type=workbook.XLSX_MEDIA_TYPE,
            blob=base64.b64encode(content).decode(),
        ),
    )


def _people_scope() -> set[int] | None:
    """Enterprises whose people the caller manages; None means all of them.

    Managing who belongs to a company takes an admin of every site in it --
    a site-restricted admin could otherwise grant themselves the rest.
    """
    user = current_user()
    if user is None or user.is_superuser:
        return None
    return {
        g.enterprise_id
        for g in user.grants
        if g.role == "admin" and g.site_ids is None
    }


_NO_PEOPLE_ACCESS = (
    "managing people needs an administrator of every site in a company, "
    "or a Brewery Pi superuser"
)


def _sees_user(user: User, scope: set[int] | None) -> bool:
    me = current_user()
    return (
        scope is None
        or (me is not None and me.id == user.id)
        or any(m.enterprise_id in scope for m in user.memberships)
    )


@_guard()
def list_users(enterprise_id: int | None = None) -> list[dict]:
    """List the people who can sign in, optionally for one company (admin).

    You see the people in the companies you administer. Each row says
    whether they have signed in yet and lists their access.
    """
    scope = _people_scope()
    with _Session() as session:
        return [
            user_dict(u, scope)
            for u in services.list_users(session)
            if _sees_user(u, scope)
            and (
                enterprise_id is None
                or any(m.enterprise_id == enterprise_id for m in u.memberships)
            )
        ]


@_guard()
def get_user(user_id: int) -> dict:
    """Return one person, with the access they have (admin)."""
    scope = _people_scope()
    with _Session() as session:
        try:
            user = services.get_user(session, user_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        if not _sees_user(user, scope):
            return {"error": f"no user with id {user_id}"}
        return user_dict(user, scope)


@_guard()
def create_user(
    email: str,
    name: str | None = None,
    timezone: str | None = None,
    is_superuser: bool = False,
) -> dict:
    """Add someone to the list of people who can sign in (admin, write).

    They sign in with this email -- Google, Microsoft, or a code sent to
    it. Being on the list grants nothing: give them access to a company
    with `create_membership` next. Leave ``timezone`` unset for on-site
    staff (they see each site's own time); set an IANA zone for someone
    who works remotely. Only a superuser can create another superuser.
    """
    scope = _people_scope()
    if scope is not None and (not scope or is_superuser):
        return {
            "error": (
                "only a Brewery Pi superuser can create a superuser"
                if is_superuser and scope
                else _NO_PEOPLE_ACCESS
            )
        }
    with _Session() as session:
        try:
            user = services.create_user(
                session, email, name, timezone, is_superuser
            )
            result = user_dict(user, scope)
            session.commit()
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}
    result["message"] = (
        f"{result['email']} can now sign in, but has no access yet; give "
        "them a role with create_membership."
    )
    return result


@_guard()
def update_user(
    user_id: int,
    name: str | None = None,
    timezone: str | None = None,
    is_superuser: bool | None = None,
    is_active: bool | None = None,
    reset_sign_in: bool = False,
) -> dict:
    """Change someone's details or standing (admin, write).

    Anyone can change their own ``name`` and ``timezone``; a blank value
    clears it. Everything else is server-wide, so it needs a superuser:
    ``is_active=false`` locks someone out of every company (to remove them
    from just yours, use `delete_membership`), ``is_superuser``, and
    ``reset_sign_in=true``, for when someone's Google or Microsoft account
    was recreated and their next sign-in must link afresh by email.
    """
    me = current_user()
    if me is not None and not me.is_superuser and (
        user_id != me.id
        or is_superuser is not None
        or is_active is not None
        or reset_sign_in
    ):
        return {
            "error": (
                "only a Brewery Pi superuser can change that; you can "
                "change your own name and timezone, and remove someone "
                "from your company with delete_membership"
            )
        }
    with _Session() as session:
        try:
            user = services.update_user(
                session, user_id, name, timezone, is_superuser, is_active
            )
            if reset_sign_in:
                services.reset_sign_in(session, user_id)
            result = user_dict(user, _people_scope())
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(superuser=True)
def delete_user(user_id: int, confirm: bool = False) -> dict:
    """Delete someone and all their access (superuser, destructive).

    Refused once any reading or batch names them: use `update_user` with
    ``is_active=false`` for someone who has left. Without ``confirm=true``
    this only previews.
    """
    with _Session() as session:
        try:
            user = services.get_user(session, user_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            readings, batches = services.attributed_counts(session, user_id)
            if readings or batches:
                return {
                    "confirm_required": False,
                    "user": user_dict(user, None),
                    "message": (
                        f"Cannot delete {user.email}: {readings} reading(s) "
                        f"and {batches} batch(es) name them. Deactivate them "
                        "instead."
                    ),
                }
            return {
                "confirm_required": True,
                "user": user_dict(user, None),
                "message": (
                    f"Would delete {user.email} and their "
                    f"{len(user.memberships)} membership(s). Call again "
                    "with confirm=true."
                ),
            }
        try:
            services.delete_user(session, user_id)
            session.commit()
            return {"deleted": user_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard()
def list_memberships(
    enterprise_id: int | None = None, user_id: int | None = None
) -> list[dict]:
    """List who has access to which company, and their role (admin).

    ``site_ids`` is null when the access covers every site, including ones
    opened later; otherwise it lists the only sites the person sees.
    """
    scope = _people_scope()
    with _Session() as session:
        return [
            membership_dict(m)
            for m in services.list_memberships(session, user_id, enterprise_id)
            if scope is None or m.enterprise_id in scope
        ]


@_guard(enterprise_id=(Enterprise, CONFIGURE_ENTERPRISE))
def create_membership(
    email: str,
    enterprise_id: int,
    role: str,
    site_ids: list[int] | None = None,
) -> dict:
    """Give someone a role in a company (admin, write).

    ``role`` is "operator" (reads, records readings, runs batches) or
    "admin" (also changes the setup). Leave ``site_ids`` out for every
    site, including ones opened later; pass a list to restrict them to
    those sites. The person must already be on the sign-in list (see
    `create_user`). Takes effect on their next request -- no reconnect.
    """
    with _Session() as session:
        try:
            user = services.get_user_by_email(session, email)
        except ServiceError as exc:
            return {"error": f"{exc}; add them first with create_user"}
        try:
            membership = services.create_membership(
                session, user.id, enterprise_id, role, site_ids
            )
            result = membership_dict(membership)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(membership_id=(Membership, CONFIGURE_ENTERPRISE))
def update_membership(
    membership_id: int,
    role: str | None = None,
    has_all_sites: bool | None = None,
    site_ids: list[int] | None = None,
) -> dict:
    """Change someone's role or sites in a company (admin, write).

    ``site_ids`` replaces their site list; ``has_all_sites=true`` opens
    every site to them again. Only what you pass changes.
    """
    with _Session() as session:
        try:
            membership = services.update_membership(
                session, membership_id, role, has_all_sites, site_ids
            )
            result = membership_dict(membership)
            session.commit()
            return result
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


@_guard(membership_id=(Membership, CONFIGURE_ENTERPRISE))
def delete_membership(membership_id: int, confirm: bool = False) -> dict:
    """Remove someone's access to a company (admin, destructive).

    They stay on the sign-in list and keep any access elsewhere. Without
    ``confirm=true`` this only previews.
    """
    with _Session() as session:
        try:
            membership = services.get_membership(session, membership_id)
        except ServiceError as exc:
            return {"error": str(exc)}
        if not confirm:
            return {
                "confirm_required": True,
                "membership": membership_dict(membership),
                "message": (
                    f"Would remove {membership.user.email}'s access to "
                    f"enterprise {membership.enterprise_id}. Call again "
                    "with confirm=true."
                ),
            }
        try:
            services.delete_membership(session, membership_id)
            session.commit()
            return {"deleted": membership_id}
        except ServiceError as exc:
            session.rollback()
            return {"error": str(exc)}


def _register_config_tools(server: FastMCP) -> None:
    """Register the admin-only configuration CRUD tools on a server."""
    for tool in (
        list_measurement_units,
        create_measurement_unit,
        update_measurement_unit,
        delete_measurement_unit,
        add_default_measurement_units,
        get_configuration_workbook,
        list_lookups,
        create_lookup,
        update_lookup,
        delete_lookup,
        list_lookup_values,
        create_lookup_value,
        update_lookup_value,
        delete_lookup_value,
        get_tag,
        create_tag,
        update_tag,
        delete_tag,
        get_area,
        create_area,
        update_area,
        delete_area,
        get_site,
        create_site,
        update_site,
        delete_site,
        get_enterprise,
        create_enterprise,
        update_enterprise,
        delete_enterprise,
        list_element_templates,
        create_element_template,
        update_element_template,
        delete_element_template,
        create_element,
        update_element,
        delete_element,
        list_element_attribute_templates,
        create_element_attribute_template,
        update_element_attribute_template,
        delete_element_attribute_template,
        wire_element_attribute,
        unwire_element_attribute,
        create_event_frame_template,
        update_event_frame_template,
        delete_event_frame_template,
        list_event_frame_attribute_templates,
        create_event_frame_attribute_template,
        update_event_frame_attribute_template,
        delete_event_frame_attribute_template,
        wire_event_frame_attribute,
        unwire_event_frame_attribute,
        create_measurement_view,
        update_measurement_view,
        delete_measurement_view,
        list_users,
        get_user,
        create_user,
        update_user,
        delete_user,
        list_memberships,
        create_membership,
        update_membership,
        delete_membership,
    ):
        server.tool(tool)


# The tier decides which tools are offered. The default "operator" tier reads
# and runs batches; the admin tier (MCP_ROLE=admin) additionally exposes the
# config CRUD tools, and its sign-in admits only admins. Run the admin tier
# as its own process, on its own hostname.
if os.getenv("MCP_ROLE", "operator") == "admin":
    _register_config_tools(mcp)


def main() -> None:
    """Run the MCP server over streamable HTTP.

    Sign-in is attached here rather than when the module is imported, so
    tests (which call the tool functions directly) never need it. A server
    with sign-in neither configured nor explicitly disabled refuses to
    start.
    """
    tier = os.getenv("MCP_ROLE", "operator")
    if tier not in TIERS:
        raise SystemExit(f"MCP_ROLE must be one of {', '.join(TIERS)}")
    # On localhost, refuse any other hostname (421). Asked for by name
    # because only newer FastMCP releases do it by default.
    host_check = "auto"
    if mcp_auth.auth_mode() == "authkit":
        # Caddy forwards the public hostname to localhost, so that check
        # would refuse every real request. Sign-in protects the server here;
        # without it (below) the check is all there is, so it stays on.
        host_check = False
        mcp.auth = mcp_auth.build_auth_provider()
        mcp.add_middleware(
            mcp_auth.SignInMiddleware(lambda: _Session(), tier)
        )
    else:
        logging.getLogger(__name__).warning(
            "MCP_AUTH=none: no sign-in -- every tool is open to anyone "
            "who can reach this server. Local development only."
        )
    host = os.getenv("MCP_HOST", "127.0.0.1")
    port = int(os.getenv("MCP_PORT", "8000"))
    path = os.getenv("MCP_PATH", "/mcp")
    mcp.run(
        transport="http",
        host=host,
        port=port,
        path=path,
        host_origin_protection=host_check,
    )


if __name__ == "__main__":
    main()
