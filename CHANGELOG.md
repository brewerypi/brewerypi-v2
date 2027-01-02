# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/), and this project aims to follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Measurement views: an administrator names a choice of a batch type's
  measurements, such as "Daily checks" on a Fermentation, and a batch's
  page can be switched between "All" and its type's views. One view per
  batch type can be the default that batches open on; with none, they open
  on "All", which is always there. Switching keeps anything typed but not
  saved. Administrators set views up on the site's Measurement views page,
  or over MCP with `create_`/`update_`/`delete_measurement_view`; operators
  can list them with `list_measurement_views`. A view covers a batch type's
  own measurements, not its steps' or its properties. **Requires
  `alembic upgrade head`.**
- Decimal places for calculated values: a calculated measurement or
  property takes `decimal_places` (0-6), how many places the web shows its
  values to, so ADF reads 83.1 % instead of 83.05084745762711 %. Set it on
  `create_event_frame_attribute_template`, and change it or clear it
  (`clear_decimal_places`) on `update_event_frame_attribute_template` at
  any time. The full value is always stored; only the display rounds, half
  up. Left blank, a value shows as stored. MCP returns full values with
  `decimal_places` beside them. Hand-entered values show as typed and take
  none. **Requires `alembic upgrade head`.**
- A batch type can require its source, its destination or both
  (`create_`/`update_event_frame_template`'s new `source_required` and
  `destination_required`). A batch then can't start without its source, or
  finish without its destination, which the web's start and close pages ask
  for. `close_event_frame` takes a `destination_event_frame_id`, so a batch
  can be closed and linked at once. A required end can be changed but not
  cleared. Batches already finished are left alone; one still running needs
  its destination to finish. Both are off until an admin turns them on. The
  configuration brief and workbook ask which are needed. **Requires
  `alembic upgrade head`.**
- Calculated measurements and properties: an admin defines one on a batch
  type with a formula, such as ADF as `(OE - Gravity) / OE * 100`
  (`create_event_frame_attribute_template`'s new `calculation` and
  `inputs`), and Brewery Pi works it out. A calculated measurement gets a
  value at each reading of the measurement it follows, within the batch;
  a calculated property, one value per batch. Every change to an input --
  a reading recorded, corrected or deleted, a property set or cleared, a
  batch started, closed, reopened or its times moved -- works the batch
  out again in the same save, and saving or changing a formula works out
  every batch already run. Saving checks the formula, its inputs and
  their units; nobody can enter or change a calculated value by hand, and
  an input can't be deleted while a formula uses it. The web shows a
  calculated value with what it is calculated from and no box to type in.
  Deleting a batch, or a calculated measurement, deletes the values worked
  out for it. **Requires `alembic upgrade head`.**
- Batch properties: what a batch is, such as its brand, kept on the batch
  itself rather than on a tag, so two brews running side by side on one
  brewhouse can no longer show each other's brand. An event frame attribute
  template marked `is_property` (and optionally `is_required`) stores one
  value per batch in the new `event_frame_properties` table. Batches take
  them when they start (the web start form; `create_event_frame`'s new
  `properties`), a blank one taking the start default or its source
  batch's value; they are changed on the web edit page or with the new
  operator tool `update_event_frame_property`. Batch pages and cards show
  them, `list_event_frames` filters by one (`property_value`), and
  `get_event_frame_template` lists a batch type's properties and options.
  Linking batches warns when the ones going into a batch disagree, such as
  Lager and IPA brews into one fermenter. The configuration brief and
  workbook gain a "What each batch is" table. **Requires `alembic upgrade
  head`.** Existing Brand measurements stay measurements; recreate them as
  properties.

### Changed
- Package versions are locked in `constraints.txt`, which CI, the docs and
  the server's update steps now install from. This moves to FastMCP 4, and
  on Python 3.11+ to SQLAlchemy 2.1, and picks up security fixes in
  `fastmcp`, `mcp`, `pyjwt` and others. FastMCP 4.1.2 is now the minimum.
  **To update a server, use `pip install -c constraints.txt -e
  ".[mcp,migrations,web]"`**; without `-c`, pip keeps old versions.
- CI checks that the migrations match the models.
- A batch can only be linked to kinds of batch its type allows. Each batch
  type lists what its source and its destination may be
  (`create_`/`update_event_frame_template`'s new
  `allowed_source_template_ids` and `allowed_destination_template_ids`): a
  Wort Cooling comes from a Brew and goes to a Fermentation. An end with
  none can't be linked, and the web no longer offers it; a batch with
  neither, such as a Brew, has no Source / Destination button. The lists
  offer only the allowed kinds. Links already recorded stay and can be
  cleared. The configuration brief and workbook gain a table of what comes
  from and goes to what. **Requires `alembic upgrade head`**, which allows
  every pair of batch types already linked. **Afterwards, review the batch
  types: any that should be linkable but never have been must be added.**
- On equipment that runs one batch at a time, a batch can no longer start
  at the very moment the previous one ended, or end at the very moment the
  next one starts: leave at least a second between them. A vessel empties
  before it fills again, and a shared moment put both batches' boundary
  values on one tag at one instant, inside both windows. Equipment that
  runs batches side by side, such as a brewhouse, is unchanged. Batches
  that already touch are kept, but a reopen or time edit on one is refused
  until the times are separated.
- A batch type on equipment that runs batches side by side, such as a Brew
  on a brewhouse, can no longer be given a measurement: two overlapping
  batches would share its readings. Give it properties, and put its
  measurements on its steps, whose equipment runs one batch at a time.
  Making equipment non-exclusive is likewise refused while a batch type on
  it has a measurement, and the refusal names them. Measurements defined
  before this are kept and still shown. Equipment measurements are
  unaffected.
- `delete_user` and `brewerypi-users remove` now refuse anyone a reading or
  batch names; deactivate them instead.
- The web app shows and takes times to the second: time boxes accept
  seconds, and every page shows them (`9:45:07 AM`, `9:45:00 AM`).

### Fixed
- The MCP servers answer on their public hostnames again. FastMCP 4 refuses
  them with `421 Misdirected Request` when it listens on localhost, as it
  does behind Caddy. The check is now off when sign-in is on, and still on
  with `MCP_AUTH=none`.

### Added
- Attribution (phase 3 of *Identity and access*). Readings now record who
  recorded them and who last corrected them (`recorded_by_id`,
  `updated_by_id`), and batches who started, closed and last changed them
  (`started_by_id`, `ended_by_id`, `updated_by_id`). Tools show these as the
  person's name, or email if they have none. Default values written at a
  batch's boundaries belong to whoever opened or closed it. Existing rows
  stay blank rather than guessed at. **Requires `alembic upgrade head`**,
  which rebuilds `tag_values` and `event_frames`; back up first.
- Per-company, per-site scoping (phase 2 of *Identity and access*). Every
  MCP tool now acts only within the signed-in person's memberships:
  lists and the browse tree show only their companies and sites, a row
  elsewhere answers "not found" exactly as a missing id does, and writes
  check the role where the row lives -- operators record readings and run
  batches at their sites; an admin configures their sites; the company
  itself, its lists and units, creating or deleting sites, and its people
  need an admin of every site; creating or deleting a company needs a
  superuser. Decisions live in the new `brewerypi.access`; each tool
  declares what it touches with `@_guard`, and a test refuses any tool
  without one. Memberships are snapshotted per call, so a change applies
  on the person's next request. Admin-tier people tools: `list_users`,
  `get_user`, `create_user`, `update_user`, `delete_user`,
  `list_memberships`, `create_membership` (by email), `update_membership`,
  `delete_membership`. One server can now hold several companies.
- Sign-in and a user list (phase 1 of *Identity and access* in
  `docs/design-decisions.md`). Staff sign in through WorkOS AuthKit (Google,
  Microsoft or an email magic link); the MCP server verifies AuthKit's
  tokens (FastMCP `AuthKitProvider`) and `SignInMiddleware` refuses every
  tool call from someone not on the list, deactivated, without a
  membership, or -- on the admin tier -- not an admin anywhere. New tables
  `users`, `memberships` (role `operator`/`admin` per enterprise, CHECK
  constrained) and `membership_sites` (an optional site restriction behind
  `has_all_sites`, so a site delete fails closed); migration
  `fc00cd54b37d`. A first sign-in is matched to the list by verified email
  via the WorkOS API and linked by subject (`users.auth_subject`). Services
  `users` / `memberships`; `brewerypi.identity` publishes the caller per
  call. The `brewerypi-users` CLI is the bootstrap (first superuser) and
  manages users and grants until admin tools arrive.
  `resolve_timezone` now prefers the signed-in user's own `timezone` for
  entry and display, falling back to the site's.

### Changed
- **The MCP server refuses to start without sign-in configured**
  (`AUTHKIT_DOMAIN`, `MCP_BASE_URL`, `WORKOS_API_KEY`); set `MCP_AUTH=none`
  explicitly to run open for local development. Deployments move from a
  secret path to one hostname per tier -- see "Moving a shared-secret
  deployment to sign-in" in `docs/deploy-mcp-hetzner.md`. Scoping each call
  to the caller's enterprises and sites is not built yet: host one company
  per server.

### Added
- Transfers that are steps inside a batch, and whole-trail lineage. Found by
  running the transfer work against a real brewhouse layout, where wort
  cooling is step 5 of the Brew rather than a separate knockout batch: the
  step had no source, so tracing upstream from a fermentation stopped at the
  wort cooling and never named the brew — and naming the brew by hand then
  blocked the brew from closing.
  `event_frame_templates` gains `parent_flow` (`source` / `destination`,
  nullable, nested templates only; migration `b7e2d9146a3c`), which declares
  the end of a transfer that the nesting already fixes. A Wort cooling draws
  from its Brew; a Yeast pitch delivers into its Wort cooling. The service
  fills that end in on create (before the other end exists) and on
  `link_transfer` (for frames older than the setting), and refuses to clear
  it or point it elsewhere, so only the other end is ever chosen. Existing
  frames are never rewritten when a template's setting changes.
  `close_event_frame` no longer lets a transfer block a close it is part of:
  a linked descendant being closed in the same call is judged at the instant
  it will end. A separate transfer still blocks, as before.
  `trace_lineage` now walks to the end of the trail: `max_depth` is optional
  and unset by default (was 10, capped at 50). `max_frames` (default 500,
  ceiling 5000) bounds the result instead, and
  `exclude_event_frame_template_ids` leaves a kind of transfer out of the
  walk — pass the Yeast pitch template to ask whose wort is in a batch, since
  following yeast reaches back through every generation it was repitched.
  `truncated` reports a limit cutting the trail, not an exclusion.
  `create_`/`update_event_frame_template` take `parent_flow` (and
  `clear_parent_flow`), template payloads include it, and
  `trace_batch_lineage` takes the three walk options. Design rationale,
  including the reversal of "knockout always gets its own transfer frame", in
  `docs/design-decisions.md`.
- Transfer frames and batch lineage — the link that ties one batch to the
  next. `event_frames` gains two nullable self-FKs,
  `source_event_frame_id` / `destination_event_frame_id` (`ON DELETE
  RESTRICT`, indexed), so a frame carrying either IS the transfer: a
  centrifugation on CF01 whose source is FV01's fermentation and whose
  destination is BBT03's conditioning. Multiplicity is the number of
  transfers (two brews into one fermentation = two knockout frames sharing a
  destination), volume is an event frame attribute rather than a column, and
  a direct rack can just name its source with no ceremonial transfer frame.
  Flow is deliberately not containment: `parent_id` nests under A1 and
  cascades, while flow runs between siblings and may cycle, since a brite
  tank returning beer points at the ORIGINAL fermentation frame.
  Guards in `services/event_frames.py`: endpoints must differ from each other
  and from the frame, sit at the same site, and CONTAIN the transfer's window
  at both ends (open endpoint = +infinity). One rule covers what look like
  several — closing a batch while a transfer still runs through it is refused
  because the open transfer no longer fits — and it is re-checked whenever an
  endpoint's window moves or closes, so the database never holds a link the
  create path would have rejected. It does make frame boundaries a
  convention: the brew must stay open until knockout finishes and the
  fermentation must already be open. Deletes refuse rather than cascade,
  across the whole subtree a delete would reach (`transfers_blocking_delete`,
  also enforced by `delete_element`), because no other row records that the
  beer moved.
  `services/lineage.py` walks the graph: `trace_lineage(frame, direction,
  max_depth)` returns flat frames (each with the depth it was first seen at)
  plus the edges between them, visited-set guarded because re-blends cycle,
  with `truncated` when `max_depth` cut the trail. New operator tools
  `link_transfer` (set or clear an end after the fact, for the routine case
  where the receiving batch did not exist when beer started moving) and
  `trace_batch_lineage` ("which brews are in this canning run?"), taking the
  operator tier to 28 and admin to 80; `create_event_frame` takes both
  endpoints, `list_event_frames` filters by `element_template_id` and by
  either flow link, and its payload now names the vessel, so picking a source
  reads as fermenters -> fermentations -> FV01 B123. Design rationale in
  `docs/design-decisions.md` (status flipped from "decided, not built").
- Default measurement units. `services/default_measurement_units.py` holds
  `DEFAULT_MEASUREMENT_UNITS` (49 pairs) and an idempotent
  `add_default_measurement_units`; a new enterprise gets them from
  `create_enterprise` (opt out with `include_default_units=False`), since
  units are enterprise-scoped and `create_all` has no enterprise to hang them
  on. Admin tool `add_default_measurement_units` backfills an existing
  company, skipping anything whose symbol or name is already taken rather
  than conflicting (admin tier now 77 tools). Ported from upstream's
  `addDefaultUnitsOfMeasurements` with the list normalized: singular
  sentence-case names with proper nouns capitalized (`Degree Celsius`), SI
  symbol style (`cells/mL`, `gal/min` not `gpm`), the ambiguous ones spelled
  out (US beer barrel, US gallon, metric ton per hour, `psi` vs `psig`), EBC
  and SRM named as color scales, upstream's `ASBC` dropped as a duplicate of
  SRM, and the missing metric counterparts added (`hL`, `°Bx`, `bar`,
  `mg/L`, `°C/min`, `L/min`, `g/hL`, `kg/hL`). Three upstream symbols did not
  fit `abbreviation`'s 10 characters and were shortened: `cells/mL°P`,
  `10⁶ cells`, `10¹² cells`.
- Brewery vocabulary glossary. The MCP server now ships an `instructions`
  block, tier-aware: both tiers get the entity mapping (equipment, batch,
  measurement, list), the three shapes of data, and the tone rules -- lead
  with brewery words but mirror schema terms back when the user uses them,
  follow the brewery's units, read lists rather than assuming their options,
  ask which kind of packaging run, answer first then flag, confirm writes.
  The admin tier additionally gets a setup order for configuring a brewery
  from nothing. Because it ships with the connector, every user inherits it
  with no setup.
- Configuration and batch tool descriptions rewritten in brewery language
  (`create_element_template` defines a KIND of equipment, `create_element`
  creates an actual vessel, `create_event_frame` starts a batch, and so on),
  so the mapping is taught at the point of use.
- `get_configuration_workbook` (admin): hands the brief back as an .xlsx
  the user fills in offline and uploads, for anyone who would rather not
  edit Markdown tables. `scope` picks how much of it to include -- the
  whole thing, the company-wide answers alone, or one further site -- and
  `example=True` returns it filled in for a brewery that does not exist.
  `brewerypi/workbook.py` derives the tabs from the brief's own tables at
  call time, so the spreadsheet cannot drift from the doc, and writes the
  .xlsx as zipped XML rather than adding a spreadsheet dependency. The
  workbook deliberately carries no guidance: instructions stay in the
  Markdown, and a test asserts no cell holds anything that is not a table
  row or a prompt from the brief. A "site" workbook additionally lists
  the company's existing lookups on a read-only reference tab, read from
  the database at call time. That scope has no editable Lists tab by
  design, so without the reference someone configuring a second site
  cannot see that "FV Status" exists and invents "Fermenter Status"
  beside it -- and because lookups are enterprise-scoped, the duplicate
  would then follow every later site. Every scope also gets a read-only
  tab of the company's measurement units, symbol beside name: the "units
  or list" column wants `°P`, and seeding means the units exist from the
  moment the company does, so the reference earns its place on the first
  workbook as much as the fifth. A site workbook also names the
  company it belongs to, prefilled: `sites.enterprise_id` is
  required and nothing else in that workbook implied it, so the
  agent was left to infer the owner and could attach a second site
  to nothing. Prefilled rather than asked, since a near-miss
  spelling of the company name reads as a new company. The nesting
  table carries an `Order` column, since `step_order` is required
  when nesting and row position is not a signal the agent can read.
- `docs/site-configuration-brief.md`: a fill-in-the-blanks brief the user
  pastes into an admin chat to configure one site. Batch-first, because a
  batch is what a brewery already writes down by hand -- a brew, a
  fermentation, a canning run, a few values at each boundary -- while
  hand-entered continuous readings only stay current where the cardinality
  is low, so equipment read on rounds (boiler pH, glycol) gets its own
  section rather than leading. Asks brewery questions that the agent maps
  to the schema: "can more than one batch run on one of these at once"
  rather than exclusivity, "part of" rather than parent ids, and one
  "units or list" column standing in for the mutually exclusive
  measurement-unit / lookup pair. Split company-wide from site-specific,
  since measurement units and lists are enterprise-scoped and would
  collide on the second site, while element templates are site-scoped and
  have to be restated anyway. Same paste boundary as the Project starter,
  with the worked example above it so it cannot be pasted as data.
- `docs/claude-project-starter.md`: a Project template for house-specific
  context -- house terms, process outline, what normal looks like, things to
  watch for -- which can be edited without a deploy, plus a table for logging
  what the agent got wrong during testing. Deliberately holds only what
  cannot be looked up: the equipment, sites and units a brewery is built from
  are read back out of the system once configured, so the template does not
  restate them and cannot go stale against them. The process outline takes a
  block per product line, since a seltzer or an RTD does not follow the beer
  path. Split at a marked boundary: guidance for the reader above it, the
  block to paste below it, and no HTML comments anywhere -- the destination
  is a plain custom-instructions box, never a rendered page, so a comment is
  not hidden from the agent, it is just text the agent reads.

### Added
- `docs/design-decisions.md`, recording decisions that shape the schema and
  services but are not visible in the code, each marked built or decided-not-
  built. Covers the transfer-frame / batch-lineage model (transfers are event
  frames carrying `source_event_frame_id` and `destination_event_frame_id`;
  multiplicity lives in the number of transfer frames, so blending and
  splitting need no join table; the flow graph legitimately cycles when beer
  returns to its original fermentation, making visited-set traversal
  mandatory), the vocabulary layer, the OAuth timezone seam, and the delete
  philosophy behind the non-uniform guards. Linked from README and CLAUDE.md.

### Changed
- `delete_tag` now deletes the tag's readings with it, behind a
  `confirm=true` preview stating the reading count and date range.
  `tag_values.tag_id` is NOT NULL and the relationship already cascaded, so
  keeping readings was never possible -- the old guard merely refused, which
  made any tag with history permanently undeletable and, through the
  reading-based guards above it, its area, site and enterprise too.
- Unwiring no longer refuses over history. `unwire_element_attribute`,
  `unwire_event_frame_attribute` and `delete_element` always succeed at the
  unwiring; an owned tag is removed only when disposable (no readings, no
  other referrer) and is otherwise left standing.

### Fixed
- `delete_event_frame_template` gained the missing guard against existing
  event frames (previously a raw `IntegrityError` under the FK enforcement
  the MCP server enables), matching `delete_element_template`.
- `delete_event_frame_template` no longer orphans tags: it unwires its
  attribute templates' wiring instead of letting the ORM cascade bypass the
  cleanup.
- `delete_tag` refuses with a clear message while an attribute is still wired
  to it, rather than surfacing a raw foreign-key error.
- `delete_area` refuses when any tag in the area is wired to an element or
  event frame attribute. The previous check only asked whether an element
  used the area as its *tag area*, so manual cross-area wiring slipped past
  it into a raw foreign-key error.

### Added
- Event frame MCP tools. The full batch lifecycle is **operator**-tier —
  `list_event_frames` (with `open_only`), `get_event_frame`,
  `create_event_frame`, `close_event_frame`, `reopen_event_frame`,
  `update_event_frame`, `delete_event_frame` (previews nested count,
  `confirm=true`) — plus `list_event_frame_attributes` /
  `get_event_frame_attribute` so an operator can see which tag a batch writes
  through. Admin keeps the wiring writes (`wire`/`unwire_event_frame_
  attribute`). Frame times convert at the tool boundary like readings, via the
  element's site and `resolve_timezone`. Operator tier now 26 tools, admin 76.
  Completes the event frame feature. Covered by
  `tests/test_mcp_event_frame_tools.py`.

### Added
- Event frame lifecycle service (`services/event_frames.py`):
  list/get/create/close/reopen/update/delete. Enforces the element-instances-
  the-template rule, the A1 instance mirror (a child frame needs a parent frame
  instancing the template's parent template, whose element is the child
  element's parent), child-within-parent containment, and the overlap guard —
  on an `exclusive` element no two frames may overlap across any template,
  while a non-exclusive element (a brewhouse) allows unlimited concurrency.
  Half-open intervals, so back-to-back frames may touch; an open frame extends
  to +infinity. Opening writes each attribute's default start value as a
  reading at `started_at`; `close_event_frame` writes the end values and also
  closes still-open descendants at the same instant (matching upstream).
  `reopen_event_frame` clears `ended_at` and re-runs the overlap/containment
  guards, leaving already-written readings alone. Moving a boundary
  re-validates (including that children still fit) but never touches readings.
  Deleting a frame cascades its children and leaves tags, readings, and wiring
  untouched. Covered by `tests/test_services_event_frames.py`.
- Event frame attribute wiring (`services/event_frame_attributes.py`),
  element-scoped: wires each element to the tags its frames write through,
  reusing the element-attribute naming and find-or-create rule (create the tag
  `owns_tag=True`, or adopt a compatible same-named one `owns_tag=False`; type
  conflicts error). Wiring runs on element creation, on tag-area assignment,
  and retroactively when an event frame attribute template is added. Unwiring
  removes an owned tag only when nothing else references it and it has no
  readings; `delete_element` and `delete_event_frame_attribute_template`
  unwire first.

### Fixed
- Orphan-tag cleanup now consults **both** element and event frame attributes
  via a new `tag_is_referenced` helper (mirroring upstream BreweryPi's
  `Tag.isReferenced`). Previously `unwire_element_attribute` checked only
  element attributes, so once event frame wiring existed it could try to
  delete a tag an event frame attribute still used — the `RESTRICT` FK would
  have caught it, but noisily. Adopt-by-name makes such sharing routine (a
  vessel's status tag backs both its element attribute and its event frame
  attribute).
- Renaming or re-parenting an element now also resyncs its owned **event
  frame** attribute tag names, not just its element attribute tags.
- `EventFrameAttribute` model and create-table migration (`75ae90dc029d`):
  wiring from an element to the tag backing one event frame attribute
  (`element_id`, `event_frame_attribute_template_id`, `tag_id`, `owns_tag`;
  unique per element+template). Scoped to the **element**, not to individual
  frames (matching upstream BreweryPi): FV01 has one "Status" wiring and every
  fermentation run on it writes through the same tag — one row per
  element+template instead of one per batch, with unambiguous tag ownership.
  Holds no value; a frame's boundary defaults are written as readings on the
  linked tag. `tag_id` is `ON DELETE RESTRICT`. `Element` and
  `EventFrameAttributeTemplate` cascade the wiring; deleting an event *frame*
  touches neither the wiring nor tags nor readings (verified). Completes the
  event-frame schema.
- `EventFrame` model and create-table migration (`ad94e98ab812`): one batch
  window on an element — `element_id`, `event_frame_template_id`, self-FK
  `parent_id` (nesting), `name`, `started_at`, nullable `ended_at` (NULL =
  open/running). Half-open interval; a `CHECK` enforces `ended_at > started_at`
  when set. Times stored UTC (naive), converted at the tool boundary. `Element`
  cascades its event frames and a parent frame cascades its children; site
  teardown of nested frames verified. Name is a free label (not
  uniqueness-constrained). Overlap/containment/wiring/open-close-reopen land in
  the service layer next.
- Event frame attribute template admin tools (admin owns
  list/create/update/delete, reference-table pattern; admin tier now 65):
  `create` takes the type (`lookup_id`/`measurement_unit_id`) and the default
  start/end values (floats or lookup-value ids per the type); `update` edits
  name/description and defaults. Completes the event-frame config side. Covered
  by `tests/test_mcp_event_frame_attribute_template_tools.py`.
- Service-layer CRUD for event frame attribute templates
  (`services/event_frame_attribute_templates.py`): the element-attribute-
  template validation (lookup/numeric/neither, mutually exclusive, same-
  enterprise, name unique per template — names use `clean_name_segment` since
  they feed tag paths) plus default-value rules — a lookup-typed attribute's
  defaults must be selectable lookup values belonging to its lookup, a numeric
  attribute's must be floats, never crossed. Update edits name/description and
  the defaults (re-validated against the type); type changes aren't supported.

### Changed
- Extended three delete guards for event frame attribute templates:
  `delete_lookup` and `delete_measurement_unit` refuse when one references
  them, and `delete_lookup_value` refuses when one uses it as a default start
  or end value. Covered by
  `tests/test_services_event_frame_attribute_templates.py`.
- `EventFrameAttributeTemplate` model and create-table migration
  (`9a8b0337489e`): an attribute on an event frame template, same type pattern
  as an element attribute template (mutually-exclusive `lookup_id`/
  `measurement_unit_id`, same-enterprise, name unique per template) plus
  `default_start_value`/`default_end_value` and
  `default_start_lookup_value_id`/`default_end_lookup_value_id` — the boundary
  defaults, mirroring TagValue's float-or-lookup-value storage (numeric attrs
  use the floats, lookup-typed use the lookup-value FKs). `EventFrameTemplate`
  cascades its attribute templates (verified; lookup values survive). Type and
  default validation lands with the service layer next.
- Event frame template MCP tools, reads-operator / writes-admin: operator
  `list_event_frame_templates` (filter by element template / parent) and
  `get_event_frame_template` — so an operator can see which batch types exist
  to start — and admin `create`/`update`/`delete_event_frame_template` (nesting
  via `parent_id`/`make_top_level`, A1 mirror enforced; delete previews the
  child count, `confirm=true`, refused with children). Unlike element
  templates (admin-only), the reads are on the operator tier because operators
  start event frame instances and need to browse batch types. Operator tier now
  17 tools, admin 61. Covered by
  `tests/test_mcp_event_frame_template_tools.py`.
- Service-layer CRUD for event frame templates
  (`services/event_frame_templates.py`): list/get/create/update/delete with
  the A1 nesting mirror — a child template's element template must be a direct
  child of the parent template's element template (a top-level template may sit
  on any element template). `element_template_id` immutable; name unique per
  element template; delete refuses if the template has children. The A1 rule
  makes nesting cycles structurally impossible. Covered by
  `tests/test_services_event_frame_templates.py`.
- `EventFrameTemplate` model and create-table migration (`76ca67faa837`): a
  type of event frame (batch window) defined for an element template
  (`element_template_id`), self-referential (`parent_id`) so a "Brew" template
  on a Brewhouse can nest a "Mashing" child on the Brewhouse's Mash Mixer
  child. Name unique per element template. `ElementTemplate` cascades its
  event frame templates (site teardown of the whole tree verified). The A1
  nesting mirror rule lands with the service layer next.
- `element_templates.exclusive` flag (bool, migration `324d3d5cb416`,
  backfilled to True): marks elements of the template as single-occupancy for
  event frames — when True, event frames on such an element may not overlap in
  time (across any template); False allows unlimited concurrency (umbrella
  equipment like a brewhouse). Settable via the element-template service and
  admin tools. Foundation for the event-frame overlap guard. Covered by
  `tests/test_services_element_templates.py`.

### Changed
- Reading tools now convert at the timezone boundary. `record_tag_value` and
  `update_tag_value` interpret an incoming `observed_at` as the site's local
  time and store UTC; `get_tag_values` and `tag_value_stats` interpret their
  `start`/`end` filters as local, and reads return `observed_at` in local time
  with the resolved `timezone`. The zone is resolved per reading via
  tag → area → site → `resolve_timezone`, the same seam OAuth will later point
  at the user. The service layer stays pure UTC; all conversion is
  deterministic (`zoneinfo`) at the tool boundary. Covered by
  `tests/test_mcp_reading_timezone.py`.

### Added
- Timezone foundation. `sites` gain an IANA `timezone` column (migration
  `4408e06fe84b`, backfilled to "UTC"), validated on create/update against
  `zoneinfo`. New `brewerypi/timezones.py` holds the deterministic,
  DST-aware conversion shell — `to_utc`/`from_utc` (readings stay UTC; local
  times convert at the boundary) and `resolve_timezone`, the single seam that
  today returns the site's zone and will prefer the authenticated user's once
  OAuth lands (driving both entry and display). Site admin tools take a
  `timezone` argument. Reading tools are wired to it in a follow-up. Covered by
  `tests/test_timezones.py`.
- Element attribute MCP tools, reads-operator / writes-admin: operator
  `list_element_attributes` (filter by element; each row carries the attribute
  name plus the `tag_id`/`tag_name` holding its data) and
  `get_element_attribute`; admin `wire_element_attribute` (manual wiring, incl.
  linking an existing tag) and `unwire_element_attribute` (previews, then
  `confirm=true`; refused when an owned tag has readings). Operator tier now 15
  tools, admin 56. Completes the element attribute feature. Covered by
  `tests/test_mcp_element_attribute_tools.py`.
- Element attribute wiring (`services/element_attributes.py`): generates tag
  names from the element's path plus the attribute name
  (`Cellar.FV01.Temperature`), and wires attributes find-or-create — creating
  the tag (`owns_tag=True`, typed from the attribute template) or adopting an
  existing same-named tag when its type is compatible (`owns_tag=False`;
  a type conflict is an error). Wiring runs at three moments: element
  creation, tag-area assignment, and retroactively when an attribute template
  is added to an element template. Renaming or re-parenting an element resyncs
  owned tag names across its whole descendant subtree (adopted tags are left
  alone). Unwiring removes an owned tag but refuses when it has readings;
  adopted tags are only unlinked. `delete_element` and
  `delete_element_attribute_template` unwire first, so neither can silently
  destroy history. Covered by `tests/test_services_element_attributes.py`.
- `ElementAttribute` model and create-table migration (`b88bd0361d50`): an
  attribute template realized on one element and wired to a tag
  (`element_id`, `element_attribute_template_id`, `tag_id`; unique per
  element+template). `owns_tag` records whether the app auto-created the tag
  (removed with the attribute when it has no readings) or adopted an existing
  one by name (only the link is removed). `tag_id` is `ON DELETE RESTRICT`, so
  a wired tag can't be deleted out from under an attribute; deleting an
  element unwires its attributes but leaves tags and readings intact
  (verified). Wiring logic (tag-path builder, find-or-create, resync) lands
  with the service layer next.
- `clean_name_segment` validator (`services/_validation.py`) for names that
  become segments of a generated tag path: it trims, collapses internal
  whitespace runs to single spaces (so "Hot Liquor Tank" stays readable), and
  rejects the `.` tag-path separator, which would make a generated path
  ambiguous. Applied to element names and element attribute template names on
  create and update. Existing names are untouched; the rule applies going
  forward. Covered by `tests/test_services_name_segments.py`.

### Changed
- Widened `tags.name` from 45 to 255 characters (model + migration
  `cf79f49e4ee9` + service validation), so it can hold generated
  element-attribute tag paths like `Cellar.FV01.Temperature`. Data-preserving
  batch `alter_column`.
- Renamed `tag_values.timestamp` to `observed_at` (avoids the reserved word
  and follows the `_at` convention) via a data-preserving Alembic migration
  (`ba9dc47dbd8c`, batch column rename). MCP tool inputs and outputs use
  `observed_at` to match the column. New readings now default their time to
  `datetime.now(timezone.utc)` (UTC by design, not by server-clock luck).

### Added
- Admin MCP tools for element attribute templates:
  `list_element_attribute_templates`, `create_element_attribute_template`,
  `update_element_attribute_template`, `delete_element_attribute_template`
  (admin tier now 52 tools; admin owns `list_`, reference-table pattern).
  Create takes optional `lookup_id`/`measurement_unit_id`; delete is
  `confirm=true`. Completes element attribute template CRUD. Covered by
  `tests/test_mcp_config_tools_element_attribute_templates.py`.
- Service-layer CRUD for element attribute templates
  (`services/element_attribute_templates.py`): list/get/create/update/delete.
  Reuses the `Tag` type-pattern — an attribute template is lookup-typed,
  numeric, or neither (mutually exclusive), and any referenced lookup/unit
  must belong to the template's enterprise (resolved element_template → site →
  enterprise). Name unique within the element template; update covers
  name/description only.

### Changed
- Extended two more delete guards: `delete_lookup` and
  `delete_measurement_unit` now also refuse when an element attribute template
  references them. Covered by
  `tests/test_services_element_attribute_templates.py`.
- `ElementAttributeTemplate` model and create-table migration
  (`c67d381354a0`): defines an attribute on an element template (name +
  optional lookup or measurement unit, mutually exclusive like Tag). Columns:
  required `element_template_id`, nullable `lookup_id`/`measurement_unit_id`,
  `name`, `description`; unique `(element_template_id, name)`.
  `ElementTemplate` cascade-deletes its attribute templates (site teardown
  verified). Structural/type rules land with the service layer next.
- Element MCP tools with a reads-operator / writes-admin split: operator
  `list_elements` (filter by template/site/parent) and `get_element`; admin
  `create_element`, `update_element` (assign/clear `tag_area`, re-parent), and
  `delete_element` (previews child count, `confirm=true`, refused with
  children). Operator tier now 13 tools, admin 48. Completes element CRUD.
  Covered by `tests/test_mcp_element_tools.py`.
- Service-layer CRUD for elements (`services/elements.py`):
  list/get/create/update/delete. Enforces the A1 mirror rule (an element's
  parent instances its template's parent template; a top-level template's
  instances are top-level), same-site `tag_area`, and name uniqueness
  (children within their parent, roots within the template).
  `element_template_id` is immutable; update can re-parent among valid
  instances, set/clear `tag_area`, or leave them unchanged. Delete refuses
  when the element has children.

### Changed
- Extended two delete guards for the new elements: `delete_element_template`
  now also refuses when the template has element instances, and `delete_area`
  now also refuses when an element uses it as its tag area. Covered by
  `tests/test_services_elements.py`.
- `Element` model and create-table migration (`7b210831a436`): an instance of
  an `element_template` (e.g. FV01/FV02 of a Fermenter). Columns: required
  `element_template_id`, nullable `tag_area_id` (where its tags are stored),
  nullable self-FK `parent_id`, `name`, `description`; unique `(parent_id,
  name)`. `ElementTemplate` cascade-deletes its element instances, so a site
  delete unwinds the whole tree (verified). Structural rules (A1 parent mirror,
  same-site, root uniqueness) land with the service layer next.
- Admin MCP tools for element templates: `list_element_templates`,
  `create_element_template`, `update_element_template`,
  `delete_element_template` (admin tier now 43 tools; admin owns `list_` since
  the operator tier doesn't browse them). Update re-parents via `parent_id` or
  promotes to top-level via `make_top_level=true`; delete previews the child
  count, requires `confirm=true`, and is refused when children exist. Covered
  by `tests/test_mcp_config_tools_element_templates.py`.
- Service-layer CRUD for element templates
  (`services/element_templates.py`): list/get/create/update/delete.
  Create/update validate name uniqueness within the site and that a parent
  belongs to the same site; re-parenting enforces no cycles (a template can't
  become its own ancestor). Update can re-parent (int), promote to top-level
  (`None`), or leave the parent unchanged (omit). Delete refuses when the
  template has children. Covered by
  `tests/test_services_element_templates.py`.
- `ElementTemplate` model and create-table migration (`223ac0a8de06`): a
  site-scoped, self-referential template tree (`site_id`, nullable `parent_id`,
  `name`, `description`; name unique within the site). `Site` cascade-deletes
  its element templates. This is the first migration that creates a new table.
- Admin MCP tools for enterprises: `get_enterprise`, `create_enterprise`,
  `update_enterprise`, `delete_enterprise` (admin tier now 39 tools). Listing
  reuses the operator `list_enterprises`. `delete_enterprise` previews the full
  subtree (site/area/tag/lookup/measurement-unit counts), requires
  `confirm=true`, and is refused when readings exist under the enterprise. This
  completes config CRUD for all seven tables. Covered by
  `tests/test_mcp_config_tools_enterprises.py`.
- Service-layer CRUD for enterprises (`services/enterprises.py`), the top of
  the hierarchy. Create/update validate global uniqueness of abbreviation and
  name; delete refuses if any recorded reading exists under its sites, or (as
  a defense-in-depth safety net) if any of its lookup values are referenced by
  a reading — either would destroy or block on history when the whole subtree
  cascades. Covered by `tests/test_services_enterprises.py`.
- Admin MCP tools for sites: `get_site`, `create_site`, `update_site`,
  `delete_site` (admin tier now 35 tools). Listing reuses the operator
  `list_sites`. `delete_site` previews with the area and tag counts, requires
  `confirm=true`, and is refused when readings exist below the site. Covered by
  `tests/test_mcp_config_tools_sites.py`.
- Service-layer CRUD for sites (`services/sites.py`). Create/update validate
  per-enterprise uniqueness of abbreviation and name; delete refuses when any
  recorded reading exists under the site (Site -> areas -> tags -> tag_values
  all cascade), so a structural delete can't silently destroy history. Covered
  by `tests/test_services_sites.py`.
- Operator MCP tools for correcting readings: `get_tag_value`,
  `update_tag_value` (value and/or observed_at), and `delete_tag_value`
  (`confirm=true`), on the operator tier so operators can fix their own
  mis-entries without an admin. `get_tag_values` now includes each reading's
  `id` so a reading can be targeted. Covered by
  `tests/test_mcp_tag_value_tools.py`.
- Service-layer read/update/delete for tag values (`services/tag_values.py`):
  `get_tag_value`, `update_tag_value` (corrects a reading's value and/or
  observed time, enforcing the tag's numeric-vs-lookup type so the XOR invariant
  holds), and `delete_tag_value`. Creation stays with the operator-tier
  `record_tag_value`; these are corrective operations on the operator tier.
  Covered by `tests/test_services_tag_values.py`.
- Admin MCP tools for areas: `get_area`, `create_area`, `update_area`,
  `delete_area` (admin tier now 28 tools). Listing reuses the operator
  `list_areas`. `delete_area` previews with the tag count, requires
  `confirm=true`, and is refused when readings exist below the area. Covered by
  `tests/test_mcp_config_tools_areas.py`.
- Service-layer CRUD for areas (`services/areas.py`), plus an `optional_str`
  helper in `_validation.py`. Create/update validate per-site uniqueness of
  abbreviation and name; delete refuses when any recorded reading exists under
  the area's tags (Area -> tags -> tag_values all cascade), so a structural
  delete can't silently destroy history. Covered by
  `tests/test_services_areas.py`.
- Documented the MCP tool naming convention in `CONVENTIONS.md` (with a
  pointer from `CLAUDE.md`): admin tools never shadow operator tools; hierarchy
  tables reuse the operator `list_<table>` and add `get_<table>`, reference
  tables own `list_<table>`; destructive tools require `confirm=true`.
- Admin MCP tools for tags: `get_tag`, `create_tag`, `update_tag`,
  `delete_tag` (admin tier now 24 tools). Listing reuses the operator
  `list_tags`; `get_tag` returns the raw config fields (lookup_id,
  measurement_unit_id) for editing. `delete_tag` previews, requires
  `confirm=true`, and is refused when the tag has readings. Covered by
  `tests/test_mcp_config_tools_tags.py`.
- Service-layer CRUD for tags (`services/tags.py`). Create validates the area,
  per-area name uniqueness, that a tag is either lookup-typed or numeric (not
  both), and that any referenced lookup or measurement unit belongs to the
  tag's own enterprise; delete refuses when the tag has recorded readings
  (which would otherwise cascade-delete history). Update covers name and
  description only. Covered by `tests/test_services_tags.py`.
- Admin MCP tools for lookups and lookup values (`list`/`create`/`update`/
  `delete` each), wrapping the service layer and registered on the admin tier
  next to the measurement-unit tools (admin tier is now 20 tools). Destructive
  deletes preview and require `confirm=true`. Covered by
  `tests/test_mcp_config_tools_lookups.py`.
- Service-layer CRUD for lookups and lookup values
  (`services/lookups.py`, `services/lookup_values.py`), plus a shared
  `clean_str` validator (`services/_validation.py`, now also used by
  measurement_units). Lookup delete refuses when a tag uses the lookup or a
  recorded reading references one of its values; lookup-value delete refuses
  when a reading references it. Covered by `tests/test_services_lookups.py`.
- Admin MCP tier: config-editing tools are gated by `MCP_ROLE=admin` and
  registered only on that tier, run as a separate process on its own port and
  secret path. First config CRUD exposed is measurement units
  (`list`/`create`/`update`/`delete_measurement_unit`, wrapping the service
  layer), with destructive deletes requiring an explicit `confirm=true` after
  a preview. Covered by `tests/test_mcp_config_tools.py`. Deploy guide gains
  the admin endpoint and the Alembic adoption/upgrade steps.
- Service layer (`src/brewerypi/services/`): reusable business logic shared by
  the MCP tools and future consumers, with a `ServiceError` hierarchy
  (`NotFoundError`/`ValidationError`/`ConflictError`). First slice is
  measurement-unit CRUD (`create`/`get`/`list`/`update`/`delete`) with
  enterprise-existence and per-enterprise uniqueness validation and a delete
  guard that refuses to remove a unit still referenced by tags. Covered by
  `tests/test_services_measurement_units.py`.
- Alembic migrations (`migrations/`) with an initial migration capturing the
  current schema, wired to `Base.metadata` and `DATABASE_URL`. Adds a
  `migrations` optional dependency (`alembic`); versioned schema changes now go
  through Alembic rather than `create_all`.
- `record_tag_value` write tool on the MCP server — appends a single reading
  to a tag, validating numeric vs lookup-typed tags and (for lookup tags)
  that the value is selectable. SQLite engine now enables `foreign_keys` and a
  busy-timeout for safe concurrent writes. **Auth is unchanged (one shared
  secret path), so anyone with the URL can write** — acceptable only because
  the demo database is a rebuildable throwaway.
- Read-only MCP server (`src/brewerypi/mcp_server.py`) exposing seven tools
  over the hierarchy and time series (`list_enterprises`, `list_sites`,
  `list_areas`, `list_tags`, `get_tag_values`, `tag_value_stats`,
  `browse_hierarchy`), served over streamable HTTP. Adds an optional `mcp`
  dependency group (`fastmcp`) and a `brewerypi-mcp` console script. Tests in
  `tests/test_mcp_server.py` cover the tools (CI installs the `mcp` extra to
  run them), and `docs/deploy-mcp-hetzner.md` documents deploying it on a
  Hetzner VPS behind Caddy with a secret-path gate.
- SQLAlchemy 2.0 models for `MeasurementUnit`, `Tag`, and `TagValue`.
  `MeasurementUnit` is enterprise-scoped (abbreviation, name, description).
  `Tag` belongs to `Area` with nullable `lookup_id` and `measurement_unit_id`
  FKs; `lookup_id` presence distinguishes lookup-typed from numeric tags.
  `TagValue` uses two nullable columns (`value` Float for numeric tags,
  `lookup_value_id` FK for lookup-typed tags) with a `CHECK` constraint
  (`ck_tag_values_value_xor_lookup_value_id`) enforcing exactly one is
  non-null. `lookup_value_id` carries `ON DELETE RESTRICT` to protect
  historical data; `LookupValue.tag_values` sets `passive_deletes=True` so
  the database — not the ORM — enforces the restriction.
- Tests for the new models covering navigation, cascade deletes, the XOR
  constraint, and `RESTRICT` enforcement; `PRAGMA foreign_keys=ON` now
  enabled in the test engine.
- Seed data now includes four measurement units (°C, °P, bar, pH) per
  enterprise.
- SQLAlchemy 2.0 models for `Lookup` and `LookupValue`, extending the
  hierarchy as `Enterprise 1——* Lookup 1——* LookupValue`; includes cascade
  deletes, composite unique constraints with distinct names, and a reverse
  `lookups` relationship on `Enterprise`.
- Tests for `Lookup`/`LookupValue` navigation and cascade delete added to
  `tests/test_models.py`.
- Project skeleton: `src/` layout, `pyproject.toml` packaging with a
  `brewerypi` console script, example tests, and a sample-data seed script.
- SQLAlchemy 2.0 models for the top of the BreweryPi equipment hierarchy —
  `Enterprise`, `Site`, `Area` — on a `Base` preconfigured with a constraint
  and index naming convention.
- `CONVENTIONS.md` documenting the naming standard for both database
  identifiers and project files.
- PEP 8 enforcement with ruff (line length 79; `E`/`W`/`F`/`I` rules) plus a
  pre-commit hook that runs it on every commit.
- Continuous integration: a GitHub Actions workflow running ruff and pytest on
  every push and pull request across Python 3.10–3.13.
- `LICENSE` (MIT) for the project.
- `CLAUDE.md` project-context file so Claude Code loads the project's
  decisions and conventions automatically.
- `.gitattributes` normalizing line endings to LF across platforms.

### Changed
- Expanded `.gitignore` to cover virtual environments, type-check and coverage
  caches, editor/OS files, and `CLAUDE.local.md`.
- README now links to the `LICENSE` file and notes the upstream attribution.
