# Brewery Pi — Project Context

Persistent context for Claude Code. Brewery Pi is a process-data historian for
breweries (originally Raspberry Pi-based). This repo modernizes the existing
BreweryPi project (github.com/brewerypi/brewerypi, MIT), which the maintainer
owns and has rights to. Keep the name `brewerypi` everywhere.

Design decisions that are NOT visible in the code — the transfer/lineage
model, the vocabulary layer, identity and access, and the delete philosophy — live
in `docs/design-decisions.md`. Read it before extending event frames or adding
delete guards.

## Stack & layout
- Python 3.10+, `src/` layout, import package `brewerypi`.
- SQLAlchemy 2.0 ORM style (`DeclarativeBase`, `Mapped`, `mapped_column`).
- SQLite for local dev via `DATABASE_URL` in `src/brewerypi/config.py`
  (default `sqlite:///app.db`); designed to swap to Postgres/Turso later.
- Consumers: an MCP server (`src/brewerypi/mcp_server.py`) with two tiers,
  selected by `MCP_ROLE`: the default **operator** tier (browse/query + one
  write tool `record_tag_value`), and an **admin** tier (`MCP_ROLE=admin`)
  that also exposes config CRUD tools (measurement units so far) wrapping the
  service layer. The tiers run as separate processes on separate ports, one
  hostname each; built and deployed for demos. Both require WorkOS AuthKit
  sign-in (`mcp_auth.py`) checked against the `users` allowlist. A web app
  (`src/brewerypi/web/`, FastAPI + Jinja) is being built for brewery staff,
  because an artifact shared from one Claude account gets no connector access
  for viewers outside its organization. So far it has sign-in, batch
  screens that view and change batches, and reading entry (record, correct,
  delete; several at once on a batch or equipment page), including a
  batch's own measurements on its page. It shares
  `access.py`,
  `identity.py`, `timezones.py` and `serializers.py` with the MCP tools, so a
  consumer never needs its own copy of the access rules, time conversion or
  result format.
- `pyproject.toml` is the single source of build, dependency, and tool config.

## Commands
- Install (editable + dev tools): `pip install -c constraints.txt -e ".[dev]"`
- Update packages: `constraints.txt` locks exact versions for every
  supported Python (CI and the server install from it). Regenerate after
  changing dependencies in `pyproject.toml`, or to take new releases:
  `uv pip compile pyproject.toml --all-extras --universal
  --python-version 3.10 -o constraints.txt --upgrade`
- Run / initialize the database: `python -m brewerypi.main`
- Seed sample data: `python scripts/seed_sample_data.py`
- Tests: `pytest`
- Lint (PEP 8): `ruff check .`  (auto-fix: `ruff check . --fix`)
- Enable the commit hook: `pre-commit install`
- Run the MCP server: `pip install -c constraints.txt -e ".[mcp]"` then `brewerypi-mcp`
  (locally: `MCP_AUTH=none brewerypi-mcp` -- with sign-in neither
  configured nor explicitly disabled it refuses to start)
- Run the web app: `pip install -c constraints.txt -e ".[web]"` then `brewerypi-web` (env:
  `WORKOS_CLIENT_ID`, `WORKOS_API_KEY`, `WEB_BASE_URL`, `WEB_SESSION_SECRET`,
  `WEB_HOST`/`WEB_PORT`; there is no way to run it with sign-in off). The test
  suite needs this extra too.
- Manage users / bootstrap the first superuser: `brewerypi-users --help`
- Migrations (Alembic): `pip install -c constraints.txt -e ".[migrations]"`, then
  `alembic upgrade head` (new DB) or `alembic stamp head` (adopt on an
  existing create_all DB); `alembic revision --autogenerate -m "..."` for
  schema changes.
  (env: `MCP_HOST`/`MCP_PORT`/`MCP_PATH`, `DATABASE_URL`, `MCP_AUTH`,
  `AUTHKIT_DOMAIN`/`MCP_BASE_URL`/`WORKOS_API_KEY`). Deploy guide:
  `docs/deploy-mcp-hetzner.md`.

## Conventions (full detail in CONVENTIONS.md)
- Tables: plural `snake_case` (`enterprises`, `sites`, `areas`).
- Columns: `snake_case`; primary key `id`; foreign key `<parent>_id`.
- Timestamps end in `_at`; booleans start with `is_`/`has_`; measurement
  columns carry their unit (`total_cents`, `temperature_c`).
- Constraint names come from the naming convention on `Base.metadata` in
  `database.py` (`pk_`/`fk_`/`uq_`/`ix_`/`ck_`). Because the `uq` name keys off
  the FIRST column, order columns inside a composite `UniqueConstraint` so the
  two constraints on a table get distinct names (see `Site` in `models.py`).
- Files: `snake_case.py` modules; ALL-CAPS root meta files; lowercase
  `kebab-case` docs under `docs/`.
- PEP 8 enforced by ruff at line-length 79 (configured in `pyproject.toml`).
- MCP tool naming (see CONVENTIONS.md): admin tools never shadow operator
  tools. Writes are uniform `create_/update_/delete_<table>`. Reads: hierarchy
  tables (enterprise/site/area/tag) reuse the operator `list_<table>` and add
  `get_<table>`; reference tables (measurement_units/lookups/lookup_values)
  own `list_<table>`. Destructive tools take `confirm=true`.

## Current models (src/brewerypi/models.py)
- Equipment hierarchy: `Enterprise` 1—* `Site` 1—* `Area` 1—* `Tag` 1—*
  `TagValue` (ISA-95 style). `Enterprise` also owns `Lookup` (1—*
  `LookupValue`) and `MeasurementUnit`. `Tag.name` is `String(255)` (unlike the
  45-char names elsewhere) so it can hold generated element-attribute tag
  paths like `Cellar.FV01.Temperature`; unique within its area.
- `Enterprise`/`Site`/`Area` each have `id`, `abbreviation` (10), `name` (45),
  `description` (255, nullable), a parent FK with `index=True`, and composite
  unique constraints (name/abbreviation unique within the parent). Cascade.
- `Tag` belongs to `Area` with nullable `lookup_id` and `measurement_unit_id`;
  `lookup_id` presence marks a lookup-typed tag vs a numeric one.
- `TagValue` is the time-series table: an `observed_at` column (the reading's
  time, UTC — new writes default to `datetime.now(timezone.utc)`) plus two
  nullable value columns — `value` (Float) for numeric tags, `lookup_value_id`
  for lookup-typed — with a `CHECK` enforcing exactly one is set.
  `lookup_value_id` uses `ON DELETE RESTRICT` + `passive_deletes=True` so
  historical readings can't be silently deleted. This is the high-volume table
  that motivates the
  eventual Postgres/Timescale move. Nullable `recorded_by_id`/`updated_by_id`
  (→ `users`, RESTRICT) say who entered it and who last corrected it; NULL
  means not known.
- Timezones: readings are stored UTC; `Site.timezone` (IANA) is the display/
  entry zone. `brewerypi/timezones.py` converts at the tool boundary
  (`to_utc`/`from_utc`, DST-aware via `zoneinfo`); `resolve_timezone(session,
  site)` is the seam: the signed-in user's own zone when set (via
  `identity.current_user()`, driving both entry and display), else the
  site's. The model never does timezone math.
- `ElementTemplate`: site-scoped, self-referential template tree — `site_id`,
  nullable `parent_id` (NULL = top-level, e.g. a Brewhouse with Mash Tun /
  Lauter Tun children), `name` (unique per site), `description`, and
  `exclusive` (bool, default True) marking its elements single-occupancy for
  event frames (True = no overlapping frames; False = umbrella like a
  brewhouse). `Site` cascade-deletes its templates. Service delete refuses if
  a template has children (leaf-upward).
- `Element`: an instance of an `element_template` (e.g. FV01/FV02 of a
  Fermenter). Required immutable `element_template_id`, nullable `tag_area_id`
  (→ `areas`, where its tags get stored, assignable later), nullable self-FK
  `parent_id`; `name`, `description`. Its parent tree mirrors the template tree
  (A1: parent instances the template's parent template — service-enforced),
  and tag_area/parent must be same-site. Unique `(parent_id, name)`; roots
  unique within the template (service-level). `ElementTemplate` cascades its
  elements (so a site delete unwinds cleanly). Operators read; admins write.
- `ElementAttributeTemplate`: defines an attribute on an `element_template`
  (e.g. Temperature/Pressure on a Fermenter). Required `element_template_id`,
  `name` (unique per template), `description`, and nullable
  `lookup_id`/`measurement_unit_id` — mutually exclusive (lookup/numeric/
  neither, like Tag), same-enterprise (service-enforced). Flat (no parent).
  `ElementTemplate` cascades its attribute templates. Admin-only config. An
  `ElementAttribute` instance carries the tag_id link.
- `ElementAttribute`: an attribute template realized on one element and wired
  to a `Tag` (required `element_id`, `element_attribute_template_id`, `tag_id`;
  unique `(element_id, element_attribute_template_id)`). `owns_tag` (bool)
  records provenance: True = the app auto-created the tag for this attribute
  (removed with the attribute, if it has no readings); False = an existing tag
  was adopted by name (only the link is removed). `tag_id` is `ON DELETE
  RESTRICT` + `passive_deletes`, so a wired tag can't be deleted out from
  under an attribute. `Element` and `ElementAttributeTemplate` cascade their
  attributes; deleting an element unwires its attributes but leaves tags and
  readings intact.
- Element attribute WIRING lives in `services/element_attributes.py`. Tag names
  are the element path + attribute (`Cellar.FV01.Temperature`, separator from
  `TAG_PATH_SEPARATOR`). Find-or-create: create the tag (`owns_tag=True`) or
  adopt a same-named one if its type matches (`owns_tag=False`; mismatch =
  error; shared adopted tags allowed). Wiring fires on element create, on
  tag-area assignment, and retroactively when an attribute template is added.
  Rename/re-parent resyncs owned tag names across the descendant subtree
  (element AND event frame attribute tags). Unwiring ALWAYS succeeds; an owned
  tag is removed only when disposable (no readings, and `tag_is_referenced`
  false — that checks BOTH attribute kinds, mirroring upstream
  `Tag.isReferenced`, since adopt-by-name routinely shares a tag between an
  element attribute and an event frame attribute). `delete_tag` deletes a tag
  WITH its readings (`tag_values.tag_id` is NOT NULL, so they can't outlive
  it) behind a confirm preview naming the count and date range, and refuses
  only while something is still wired to it.
- Event frame attribute WIRING lives in `services/event_frame_attributes.py`
  and is ELEMENT-scoped: one row per element+template, shared by every frame on
  that element. Same naming/find-or-create/adopt rules as element attributes.
  Fires on element create, tag-area assignment, and retroactively when an event
  frame attribute template is added.
- Event frame LIFECYCLE lives in `services/event_frames.py`: create (open),
  close, reopen, update, delete, plus `link_transfer` (set/clear source and
  destination late — the receiving batch often does not exist when beer starts
  moving). Guards: element instances the template; A1
  instance mirror for nesting; child window within parent's; and overlap —
  refused on an `exclusive` element (across ALL templates), unlimited on a
  non-exclusive one. FLOW guards: endpoints must differ from each other and
  from the frame, be at the same site, and CONTAIN the transfer's window at
  BOTH ends (open endpoint = +infinity). Containment is re-checked whenever an
  endpoint moves or closes, so closing a batch a transfer is still running
  through is refused; deleting one is refused too (whole cascade subtree
  checked, via `transfers_blocking_delete`; `delete_element` checks the same).
  The rule makes frame boundaries a convention: a brew must stay open until
  its wort has left and the fermentation must already be open — see
  `docs/design-decisions.md` before loosening it.
  ALLOWED ENDS: a link being MADE must be to a batch type the template
  allows at that end (`EventFrameTemplateFlow`); none listed = that end
  can't be linked. Links already recorded are never re-checked for this, and
  can always be cleared.
  IMPLIED ENDS: a transfer that is a step INSIDE the batch at one end (Wort
  cooling in a Brew, Yeast pitch in a Wort cooling) has that end fixed by its
  template's `parent_flow`. `_apply_parent_flow` writes the parent in on
  create and on `link_transfer`, and refuses to clear or redirect it; only
  the other end is chosen. Such a frame is both nested in and linked to its
  parent, so `close_event_frame` passes `closing_ids` to the linked-transfer
  check — a descendant being closed in the same call must not block it. A
  separate (non-descendant) transfer still does.
  Half-open intervals (open = +infinity), but on an EXCLUSIVE element
  touching is refused too: a batch must start at least a second after the
  previous one ended (a vessel empties before it fills; see *Back-to-back
  batches* in `docs/design-decisions.md`). Non-exclusive elements may
  touch and overlap freely.
  Open writes default START values as readings at `started_at`; close writes
  END values at `ended_at` and closes open descendants too. Reopen re-runs the
  guards and leaves readings alone. Boundary moves never touch readings — a
  frame is a lens over data it doesn't own — EXCEPT calculated ones, which
  the engine replaces for the new window and deletes with the batch.
- `EventFrameTemplate`: a batch-window type defined
  for an `element_template` (`element_template_id`), self-referential
  (`parent_id`) so a "Brew" on a Brewhouse nests a "Mashing" on the Mash Mixer
  child. Name unique per element template. `ElementTemplate` cascades them.
  `step_order` (non-null) is the position of the step within its parent
  process — Mashing 1, Lautering 2, Boil 3 — unique among siblings via
  `UniqueConstraint("parent_id", "step_order")`. A top-level template is the
  process, not a step inside one, so it ALWAYS holds 1: that is what makes
  the single constraint sufficient despite SQL's NULL-is-never-equal-to-NULL
  rule, since every row where uniqueness matters has a non-NULL `parent_id`,
  and two top-level templates both at 1 is the intended outcome (they list
  alphabetically). The service requires `step_order` when nesting and rejects
  it (other than 1) at top level; promoting to top-level resets it to 1;
  `list_` orders by `step_order, name`.
  `parent_flow` (nullable `source`/`destination`, service-validated, nested
  templates only, cleared on promote to top-level) declares which end of a
  transfer the parent batch is; see IMPLIED ENDS under the event frame
  lifecycle. Changing it never rewrites existing frames. The A1 nesting
  mirror, `default_start/end` attribute values and the instance side are
  built — see the event frame LIFECYCLE entry above.
- `EventFrameTemplateFlow` (`event_frame_template_flows`): one batch type
  allowed at one end (`role` = `source`/`destination`) of a template's
  transfers. Set as whole lists through `create_`/
  `update_event_frame_template` (`allowed_source_template_ids`,
  `allowed_destination_template_ids`; None leaves, `[]` clears), read with
  `services.allowed_flow_templates(template, role)`. Same site only; an end
  `parent_flow` fills in never has rows. Rows go when either template does.
  Test fixtures must allow what they link. REQUIRED ENDS:
  `is_source_required` / `is_destination_required` on the template (off by
  default; MCP `source_required` / `destination_required`) refuse a START
  without a source and a FINISH without a destination, on every path that
  sets an end; read them with `services.required_flow_ends(template)`,
  which ignores an end with nothing allowed. `close_event_frame` takes
  `destination_event_frame_id` to link and close at once. `link_transfer`
  can change but not clear an end in `required_links(session, frame)`. See *Rules* under transfer
  frames in `docs/design-decisions.md`.
- `EventFrameAttributeTemplate`: an attribute on an `event_frame_template` —
  same type pattern as `ElementAttributeTemplate` (lookup/numeric/neither,
  same-enterprise, unique per template) plus `default_start_value`/
  `default_end_value` and `default_start_lookup_value_id`/
  `default_end_lookup_value_id` (the "Ready to fill"/"Empty" boundary defaults,
  mirroring TagValue's float-or-lookup storage). `EventFrameTemplate` cascades
  them. A MEASUREMENT (not `is_property`) needs exclusive equipment: the
  service refuses one on a batch type whose element template isn't
  exclusive, and `update_element_template` refuses turning `exclusive` off
  while such a measurement exists -- overlapping batches would share its
  readings (*Batches running side by side* in `docs/design-decisions.md`).
  Element attributes are unaffected.
  CALCULATED (`is_calculated` + `calculation` formula text, fixed at
  creation; DB CHECKs: both or neither, and numeric, not required, no
  defaults): `CalculationInput` (`calculation_inputs`) binds each formula
  variable to an input template by id (input RESTRICT, so a used input
  can't be deleted). Parser `formulas.py` (`ast` allow-list, never `eval`;
  unit check), save rules and the hand-entry refusals in
  `services/calculations.py`; a calculated tag is never shared. The
  ENGINE (`services/recalculation.py`) is the one writer: synchronous, in
  the caller's transaction, REPLACING a batch's results (series over the
  window, both ends counted; property row or none). Triggers: reading
  writes (`recalculate_for_readings`), property writes and every window
  change (`recalculate_batch`, old window passed so stale points go),
  batch delete (`clear_batch`), formula saved/changed
  (`recalculate_batch_type`), wiring/unwiring a calculated measurement or
  an input (unwiring a calculated one deletes its readings so the tag
  goes). A NEW path that writes readings, properties or windows must call
  it. Web: no box or Edit/Delete for a calculated value, a *Calculated
  from ...* note instead; forms use `property_templates(entered_only=
  True)`. DISPLAY: `decimal_places` (0-6, calculated only, DB CHECK) is
  how many places it is shown to; the full value is always stored. The
  web rounds half up in `web/measurements.number` (`value_text` looks it
  up with `services.decimal_places_for_tag`; lists of properties use
  `property_decimal_places`); blank = as stored. MCP returns full values
  plus `decimal_places`. Read *Calculated measurements* in
  `docs/design-decisions.md`.
- `MeasurementView` (`measurement_views`) / `MeasurementViewItem`: a named
  choice of one batch type's OWN measurements ("Daily checks"; never
  properties or a step's), shared site-wide. At most one `is_default` per
  batch type (partial unique index; the service clears the old one first).
  "All" is never stored and its name is refused. Admins write (web and
  MCP), operators read. Rules in `services/measurement_views.py`. Deleting
  a measurement drops it from its views.
- `EventFrame`: one batch window on an element (`element_id`,
  `event_frame_template_id`, self-FK `parent_id`, `name`, `started_at`,
  nullable `ended_at` = open). Half-open `[started_at, ended_at)`; CHECK
  enforces `ended_at > started_at`. Times UTC, converted at the boundary.
  `Element` cascades its frames, a parent frame cascades children. Name is a
  free label. The overlap guard (via `element_template.exclusive`),
  containment, tag wiring, and open/close/reopen live in the service layer
  (`services/event_frames.py`).
  Two more self-FKs, `source_event_frame_id` / `destination_event_frame_id`
  (both nullable, `ON DELETE RESTRICT`), make a frame a TRANSFER: beer moving
  out of one batch into another. That is FLOW, not containment — `parent_id`
  nests under A1 and cascades, while flow runs between siblings, may point at
  closed batches, and legitimately CYCLES (a brite tank returning beer to the
  fermentation it came from points at the ORIGINAL frame — same batch). Three
  self-FKs means every self-relationship needs an explicit `foreign_keys=`.
  Multiplicity is the number of transfers: two brews into one fermentation is
  two knockout frames sharing a destination. Volume is an attribute, not a
  column. Nullable `started_by_id`/`ended_by_id`/`updated_by_id` (→ `users`,
  RESTRICT) are attribution; reopening clears `ended_by_id`.
- `EventFrameAttribute`: wiring from an **element** to the tag backing one
  event frame attribute (`element_id`, `event_frame_attribute_template_id`,
  `tag_id`, `owns_tag`; unique per element+template). Element-scoped, NOT
  frame-scoped (matches upstream): one row per element+template, shared by
  every frame run on that element — avoids per-batch row duplication and
  ambiguous tag ownership. Holds no value; boundary defaults are written as
  readings on the linked tag at the frame's `started_at`/`ended_at`. `tag_id`
  is `ON DELETE RESTRICT`; `Element` and `EventFrameAttributeTemplate` cascade
  the wiring, while deleting an event *frame* touches nothing. MEASUREMENTS
  ONLY: `is_property` on the shared template decides which table an
  attribute uses -- `event_frame_attributes` (wiring, per element) or
  `event_frame_properties` (values, per batch).
- `EventFrameProperty` (`event_frame_properties`): BATCH PROPERTIES, what a
  batch is (its brand), from an `EventFrameAttributeTemplate` with
  `is_property` (fixed at creation) and optionally `is_required` (only a
  property; checked at start). One row per frame+template (`event_frame_id`,
  `event_frame_attribute_template_id`, `value` float XOR `lookup_value_id`
  RESTRICT, `recorded_by_id`/`updated_by_id`), no time. FRAME-scoped, so
  overlapping brews on a non-exclusive brewhouse never share one -- the fix
  for the window edge in `docs/design-decisions.md` (*Batch properties*).
  A property has no tag/wiring and a start default at most (DB CHECKs
  `required_needs_property`, `property_no_end_default`). Rules in
  `services/event_frame_properties.py`: `create_event_frame(properties=)`
  takes values by property name (option names for lists); a blank one takes
  the start default, then the source batch's value on the same list;
  `update_event_frame_property` sets/changes/clears; `property_conflicts`
  warns when a batch's sources disagree on a list (one hop, so yeast pitches
  never count). `list_event_frames(property_value=)` groups by brand. A frame
  and a property template cascade their values; `delete_lookup_value` and
  `delete_user` count them.
- Derived from upstream BreweryPi's schema; tested in `tests/test_models.py`.

## OPEN DECISION — schema naming (parked; decide before renaming anything)
Our conventions rename upstream's existing identifiers — e.g. table `Enterprise`
with PK `EnterpriseId` and FK `SiteId` — to `enterprises` / `id` / `enterprise_id`.
- For NEW tables this is free; apply the conventions.
- For the EXISTING tables it is a BREAKING change: live BreweryPi deployments
  have the old names, so renaming requires an Alembic migration + a major
  version (v2) bump.
- Modernization splits in two: the `src/` layout, SQLAlchemy 2.0 API,
  ruff/pre-commit, and conventions-for-new-tables are all NON-breaking and safe
  to adopt now. The 2.0 API works fine with the OLD names too.
- IMPORTANT: `models.py` currently uses the NEW convention names — i.e. it
  encodes the v2/greenfield path. If backward compatibility is required, the
  existing models must instead keep the original names
  (`__tablename__ = "Enterprise"`, `EnterpriseId`, …).
- Two resolutions when resumed: (a) preserve existing names (non-breaking, map
  2.0 models onto current databases), or (b) commit to v2 with an Alembic
  migration that renames tables/columns.

## Gotchas
- A server's engine comes from `database.create_app_engine`, not plain
  `create_engine`: SQLite leaves foreign keys off and doesn't wait on locks
  unless told, per connection.
- Re-running the seed script on a populated database fails (unique constraints
  on enterprise name/abbreviation). Clear the DB first — delete `app.db`, or
  drop and recreate the tables — then seed.
- For the MCP-server path, set `DATABASE_URL` to an ABSOLUTE sqlite path, since
  the server is launched from a different working directory than the repo root.
- Line endings: `.gitattributes` pins `* text=auto eol=lf`; keep the editor on LF.
- Adding a FOREIGN KEY column on SQLite: `op.add_column` fails (SQLite cannot
  ALTER in a constraint) and plain `op.batch_alter_table` rebuilds from
  reflection, which silently DROPS `CHECK` constraints and a column-level FK's
  `ON DELETE` clause — SQLAlchemy's SQLite dialect reflects neither. Spell the
  pre-migration table out in the migration and pass it as `copy_from` (see
  `d52f7c1a9e04`), then re-create every index afterwards, since the rebuild
  takes them with the old table. Verify with `alembic check` — it catches
  exactly this drift.
- `tzdata` is an UNCONDITIONAL runtime dependency, deliberately. `zoneinfo`
  reads the OS's IANA tz database; Windows ships none, so `zoneinfo.TZPATH` was
  empty and every `ZoneInfo(...)` raised `ZoneInfoNotFoundError` — even for
  `"UTC"` — making `is_valid_timezone` reject every zone and anything creating
  a `Site` fail (~44 test failures on Windows, invisible to the Linux CI, which
  has a system tzdb). Not marked `; sys_platform == "win32"`: shipping the same
  tzdb everywhere keeps zone rules identical across deployments, and a
  historian must not reinterpret stored UTC differently from host to host when
  DST rules change. If zone lookups ever fail again, check that `tzdata` is
  actually installed in the active environment (`pip install -e .`).

## Not done yet
- Automated backups of the live database. Today the only plan is copying
  `/opt/brewerypi/app.db` off the box by hand
  (`docs/deploy-mcp-hetzner.md`), and that file holds the pilot's real data.
  Planned: Litestream streaming the WAL to object storage at a different
  provider than the server, with a retention window for point-in-time
  restores, a restore that has actually been tested, and an alert if
  replication stops. Document it in the deploy guide. A restore rolls back the
  demo company and the pilot together, since they share the file.
- `create_all` (in `main.py`) still builds the schema for the throwaway
  demo DB; Alembic is now the mechanism for versioned schema changes. Adopt
  Alembic on the existing server DB with `alembic stamp head`.
- Add a branch-protection ruleset on GitHub requiring the CI checks to pass
  before merging to `main` (repo is pushed; ruleset not yet configured).
- `brewerypi` is unclaimed on PyPI; reserve it if you plan to publish.
- Repo split (e.g. `brewerypi-db`) intentionally deferred until a second
  consumer exists and the schema stabilizes.
- Schema-naming decision (see above) is still open.
- Decide whether numeric tags and attribute templates should need a
  measurement unit. Optional for now, deliberately: counts and ratios have no
  natural unit. Options: keep optional; have the admin instructions ask "what
  unit?" when one is omitted; or require it, which forces a decision on every
  existing unitless row, plus a migration if the database enforces it.

## In place
- MIT `LICENSE`, CI (GitHub Actions: ruff + pytest on 3.10–3.13 on Linux plus
  one `windows-latest` job on 3.13, installing every extra at the versions in
  `constraints.txt`, and running `alembic check` against a migrated database),
  pre-commit hook, `.gitattributes` (LF). The Windows job exists to catch
  platform breakage (missing system tz database, paths, line endings) that a
  Linux-only matrix structurally cannot see — keep it when editing the matrix.
- Pushed to GitHub at `github.com/brewerypi/brewerypi-v2`.
- Alembic migrations in `migrations/` (initial migration captures the current
  schema; `env.py` wired to `Base.metadata` + `DATABASE_URL`).
- Service layer (`src/brewerypi/services/`): reusable CRUD/business logic
  shared by MCP tools and future consumers; raises a `ServiceError` hierarchy;
  callers own the Session/transaction. Module per table:
  `measurement_units`, `lookups`, `lookup_values`, `tags`, `areas`, `sites`,
  `enterprises`, `element_templates`, `elements`,
  `element_attribute_templates`, `event_frame_templates`,
  `event_frame_attribute_templates`, `event_frames`, plus
  `default_measurement_units` (not a table: the ported upstream default unit
  list) and `lineage` (not a table either: the flow-graph walk —
  `trace_lineage(frame, direction, max_depth=None, max_frames=500,
  exclude_event_frame_template_ids=())` returns flat frames + edges,
  visited-set guarded because the graph cycles. Unbounded in depth by
  default: yeast repitching makes trails long, so size (`max_frames`) is the
  bound and excluding the Yeast pitch template is how a caller asks the
  wort-only question. `truncated` means a limit cut it, never an exclusion) (shared `clean_str` /
  `optional_str` /
  `clean_name_segment` in `_validation.py`; `clean_name_segment` is used for
  element and attribute-template names — trims, collapses internal whitespace,
  rejects the `.` tag-path separator — since they become segments of generated
  tag names like `Cellar.FV01.Temperature`).
  `elements` enforces the A1 mirror rule +
  same-site tag_area; its guards also extended `delete_element_template`
  (refuse if instances) and `delete_area` (refuse if used as a tag area).
  `element_attribute_templates` reuses the Tag type-pattern (lookup/numeric/
  neither, same-enterprise) and extended `delete_lookup` /
  `delete_measurement_unit` (refuse if an attribute template references them);
  admin owns its `list_`/`create`/`update`/`delete` tools.
  Operators read elements; admins write. MCP tools: operator tier 30
  (the browse tree and reading tools, element reads, element-attribute reads,
  `list_measurement_views`, and event-frame-template reads —
  operators browse batch types to start instances, and run the whole event
  frame lifecycle: create/close/reopen/update/delete_event_frame, plus
  `update_event_frame_property`, `link_transfer` and
  `trace_batch_lineage`), admin tier
  94 (adds the people tools -- `list`/`get`/`create`/`update`/
  `delete_user`, `list`/`create`/`update`/`delete_membership` --
  `create`/`update`/`delete_element`, the config tables' CRUD, the element
  attribute template tools, `wire`/`unwire_element_attribute`,
  `add_default_measurement_units`,
  `create`/`update`/`delete_event_frame_template`, the event frame
  attribute template tools, wire/unwire_event_frame_attribute,
  `create`/`update`/`delete_measurement_view`, and
  `get_configuration_workbook`).
  `element_templates` is a config table the operator tier doesn't
  browse, so admin OWNS `list_element_templates` (reference-table pattern);
  its update re-parents via `parent_id` / promotes via `make_top_level`.
  Hierarchy deletes guard on readings in the subtree; hierarchy tables' admin
  read reuses operator `list_<table>` + adds `get_<table>`.
- `tag_values` (historian data, not config): create = operator
  `record_tag_value`, over `services.record_tag_value` (shared with the web,
  so the type and list-option rules live once; `NotSelectableError.allowed`
  names the options); read = operator `get_tag_values` over
  `services.list_tag_values` (now includes reading `id`). Operators also get corrective `get_tag_value` / `update_tag_value` /
  `delete_tag_value` (update enforces the tag's numeric/lookup type; delete
  takes `confirm=true`) — on the operator tier so they can fix their own
  mis-entries.
- MCP server built, tested (`tests/test_mcp_server.py`), and deployed for a
  demo: Hetzner VPS + Caddy (HTTPS), added as a custom connector. Moved
  to WorkOS Production sign-in on 2026-10-31 (`operator.mcp` /
  `admin.mcp`); the old secret-path host `mcp.brewerypi.com` is retired.
- Identity phase 1 (`docs/design-decisions.md`, Identity and access):
  `User` (`email` unique, stored lowercased; `auth_subject` = the IdP's
  `sub`, linked on first sign-in by verified email; nullable `timezone`;
  `is_superuser`; `is_active`), `Membership` (user x enterprise, `role`
  operator|admin under a CHECK, `has_all_sites`), `MembershipSite` (the
  site list when `has_all_sites` is false -- an explicit flag, so a site
  delete fails closed instead of widening access). Services `users` /
  `memberships` (+ `PermissionDeniedError`); `identity.py` holds the
  per-call `current_user()` contextvar and `authorize_tier`; `mcp_auth.py`
  has the `AuthKitProvider` setup and `SignInMiddleware` (allowlist + tier
  gate on every tool call). Both are attached in `main()`, so tests that
  call tools directly run with no user. CLI `users_cli.py`
  (`brewerypi-users`).
- Identity phase 2 (scoping): `access.py` decides what the caller may do
  -- `locate(session, row)` walks FKs up to `Place(enterprise_id,
  site_id)`, `allowed`/`check`/`visible` compare it with
  `CurrentUser.grants` (a per-call snapshot of memberships). Levels READ <
  OPERATE (every role) < CONFIGURE (admin at the row's site; a site-less
  row needs an ALL-sites admin) < CONFIGURE_ENTERPRISE (all-sites admin:
  create/delete site, people) < SUPERUSER (create/delete enterprise,
  server-wide user fields). Out of scope = "not found" (no leak); visible
  but forbidden = PermissionDeniedError. Every MCP tool carries
  `@_guard(arg=(Model, LEVEL), ...)` (`superuser=True` for superuser-only)
  checking each id it names (every id of a list argument); list tools carry `@_guard()` and filter with
  `_visible`. `test_every_tool_is_guarded` fails any tool without one --
  a new tool must declare its access. Cross-row rules (same site/
  enterprise) stay in the services, which is why checking the named rows
  suffices.
- Identity phase 3 (attribution; `docs/design-decisions.md`, *How attribution
  is recorded*): authors are columns on `tag_values` and `event_frames`, and a
  change keeps the author and sets `updated_by_id`. Services take the user id
  as a parameter and the tools pass `caller_id()`, so a NEW write path must
  pass it too and get a test in `tests/test_mcp_attribution.py`. `delete_user`
  refuses anyone named (`attributed_counts`); it checks in the service because
  only the MCP server turns on SQLite's foreign key enforcement, so the CLI
  would otherwise leave dangling ids. Only the latest change is kept and
  deletes leave no trace: a full history would be a separate log, not built.
- Web sign-in (`web/auth.py`, `docs/design-decisions.md`, *Signing in to the
  web app*): the same allowlist as MCP via `link_sign_in`, gated like the
  operator tier. The cookie holds only the WorkOS subject and session id;
  `SignInMiddleware` re-resolves the subject on every request and publishes it
  with `signed_in_as`, so `current_user()`, `access` and `resolve_timezone`
  work unchanged in routes. It is ASGI middleware rather than a FastAPI
  dependency because a sync dependency runs in a copied context, so the user
  wouldn't reach the route. Pages use `Depends(signed_in_user)`.
- Web batch writes (`web/batch_actions.py`; `docs/design-decisions.md`,
  *Changing batches from the web*): one form, one press; only deletes keep
  a confirm page. Pressing runs the real service call, so a refusal comes
  back on the form and no rule is copied into the web layer; a WARNING
  stops the save once and "... anyway" accepts exactly the warnings shown
  (`forms.unaccepted`). Every form carries a one-use pass from the session
  (last `KEPT_PASSES` kept, so several tabs work); a spent one brings the
  form back with what was typed. Time boxes show and take the second
  (`step="1"`; a browser may send `:00` left off, so `forms.box_changed`
  compares as times, not text), and pages always show seconds. A box
  offering "now" also carries the exact moment, fraction included, in a
  hidden `<name>_exact` field (`forms.prefill_time`), and `parse_time` uses
  it when the box comes back unchanged; without it, a batch started and
  closed within one second is refused. The pass, warnings, time-parsing and
  read/operate checks are in
  `web/forms.py`, breadcrumbs in `web/navigation.py`. A NEW web write must
  follow this pattern, pass `caller_id()`, and get a test in its module's
  test file (`tests/test_web_batch_actions.py`, `tests/test_web_readings.py`).
- Web steps (`web/steps.py`, route `POST /batches/{id}/steps` in
  `web/batches.py`; tests `tests/test_web_steps.py`): a batch's page lists
  its type's steps in step order. Start or Finish is one press with the
  section's shared time; the equipment is the one of the step's kind
  inside the batch's element (a button per piece when there are several),
  the parent is the batch, and the name is the batch's. Nothing finishes
  automatically (steps overlap), and a finished step offers "Start
  another". A required property with no default, or a step with running
  steps of its own, goes to the start or close page instead. The accepted
  key includes the `action`, so "... anyway" repeats only the press that
  was warned. The page is ONE form with one time (`observed_at`); step
  buttons post to `/steps` via `formaction` and save any typed boxes in
  the same transaction (all or nothing). Each step run's measurements sit
  under it: boxes while running, a summary once finished. A step's
  breadcrumb goes through its parent batch (`navigation.batch_page_trail`).
- Web properties (`web/properties.py`; tests `tests/test_web_properties.py`):
  a batch's page has a Properties section above Measurements, in the page's
  one form, so Save properties, Record readings and the step buttons all
  save everything typed. Each box has a hidden `<name>_was`; only a box that
  differs from it is written (`changed_properties`), so a stale page never
  undoes someone else's change. A finished batch's form holds only its
  properties and posts to `/batches/{id}/properties`. The start and edit
  pages share `property_fields`.
- Web measurement views (`web/measurement_views.py`; tests
  `tests/test_web_measurement_views.py`): `?view=` (`all`, an id, or blank
  for the default) narrows a batch's own measurements via `view_choice` and
  `narrowed`; steps show everything. The form carries it as `view`, and
  redirects to a batch use `batch_url` to keep it. On a running batch the
  buttons post to `/batches/{id}/view`, which saves nothing and keeps what
  was typed; a typed box stays visible in any view. The setup pages
  (`/sites/{id}/views`, `/batch-types/{id}/views/new`, `/views/{id}/edit`
  and `/delete`) are the web's only configuration pages: admins only,
  through `forms.configurable`.
- Web sources and destinations: the start form and the transfer page show an
  end only when the batch type allows something there, listing only those
  types; a required source is asked for on the start form, a missing
  required destination on the close page (a step's button goes there
  instead of one press). `batch_actions.linkable_ends` decides it for a batch, and also
  counts an end already linked so it can be cleared. No such end = no
  Source / Destination button.
- Web reading pages (`web/readings.py`, helpers in `web/measurements.py`):
  equipment lists its element attributes; an area page lists its STANDALONE
  tags (`services.list_standalone_tags`: wired to no element or event frame
  attribute -- continuous data like a utility meter), linked from the site
  page. A measurement page records, and each reading can be corrected or
  deleted by any role at the site, as on the MCP operator tier. Running
  batch and equipment pages also take SEVERAL at once (`web/entry.py`;
  routes in `web/batches.py`, since a refusal re-renders those pages):
  one shared time, blank boxes skipped, all or nothing. A batch page
  sums up only its batch type's measurements (event frame attributes --
  equipment measurements stay on the equipment), over the batch's window
  with BOTH ends inclusive so the close's end value counts; `?batch=` keeps a
  measurement page and its record/edit/delete to that window, and is "not
  found" unless the tag holds one of that batch's measurements. Overlapping
  batches on non-exclusive equipment share tags (touching batches can't
  share a boundary instant on exclusive equipment: refused) -- read
  `docs/design-decisions.md`, *Batch measurements and their window*, before adding measurements to a brew-like
  batch type.
- Web batch screens (`web/batches.py`, Jinja templates in `web/templates/`,
  autoescaped): a page checks the row its address names with `_readable`, and
  lists filter through `access.visible`. Anything missing or out of scope gets
  the same 404 page, byte for byte. The site page lists only top-level
  equipment (children are reached from their parent's page) and its running
  batches (`?running=`), both grouped by area (`_areas_of`: the element's
  `tag_area_id`, else its parent's, else the one its insides share, else
  "No area set"); finished ones are on their own page,
  `/sites/{id}/finished` (`?type=`, a database query by template ids sharing
  that name, because that list pages), linked from the site page with a
  count. Both filters offer every top-level batch type at the site, at 0 when
  none is in the list, and appear once the site has two; equipment counts as
  busy when it or anything inside it runs a batch. Only `base.html` holds
  CSS, and it holds
  the scripts that reload a page restored on Back and drop a second tap
  on a form.
