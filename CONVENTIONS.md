# Naming Conventions

A practical naming standard for a project, covering two areas: **database identifiers**
(tables, columns, constraints) and **files and directories** (source code, docs, config).
The conventions are framework-neutral, with notes for Python and SQLAlchemy where
relevant. Adopt them from day one — they cost almost nothing to follow up front and are
expensive to retrofit later.

The database sections come first; file and directory naming follows.

## Core principle

**Be consistent.** Any reasonable convention applied uniformly beats a "better"
convention applied unevenly. Everything below exists to give you one defensible default
to apply everywhere.

## Case and formatting

- **Use lowercase `snake_case` for every identifier** — tables, columns, indexes,
  constraints. Example: `order_items`, `created_at`, `customer_id`.
- **Why lowercase matters:** many databases fold unquoted identifiers to a single case
  (PostgreSQL lowercases them). Anything with capitals (`CamelCase`, `mixedCase`) then
  has to be wrapped in double quotes *everywhere* it's used. Lowercase `snake_case`
  means you never quote an identifier and your schema ports cleanly between databases
  (e.g. SQLite → PostgreSQL).
- **Allowed characters:** letters, numbers, and underscores only; start with a letter.
  No spaces, hyphens, or special characters.
- **Avoid reserved words** as names: `user`, `order`, `group`, `table`, `select`,
  `timestamp`, and similar. They force quoting and invite subtle bugs. When in doubt,
  pick a more specific name (`app_user` instead of `user`).

## Tables

- **Format:** lowercase `snake_case` (`order_items`, `audit_logs`).
- **Plural vs singular — recommended default: plural.** A table holds many rows, so
  `users`, `orders`, `readings` reads naturally. (Singular — `user`, `order` — is a
  valid alternative favored by some ORMs; if you prefer it, that's fine, just never
  mix the two.)
- **No prefixes** like `tbl_`. They're legacy noise.
- **Join (many-to-many) tables:** combine the two singular table names in alphabetical
  order, e.g. `order_product`, or use a meaningful name if the relationship is itself
  an entity (`enrollments` for students↔courses).

## Columns

- **Format:** lowercase `snake_case`, descriptive but not over-abbreviated.
- **Primary key — recommended default: `id`.** Simple and works smoothly with most ORMs.
  (The alternative is a table-qualified key like `customer_id` as the PK of `customers`,
  which makes joins read symmetrically at the cost of verbosity. Pick one and stick to
  it.)
- **Foreign keys:** name them `<referenced_table_singular>_id`. A column referencing
  `customers.id` is `customer_id`. This makes joins self-documenting.
- **Don't prefix a column with its own table name.** In `customers`, the column is
  `name` and `email`, not `customer_name` / `customer_email` — the table already
  supplies that context.
- **Timestamps and dates:** suffix `_at` for a timestamp (`created_at`, `updated_at`,
  `deleted_at`) and `_date` for a plain calendar date (`start_date`, `birth_date`).
- **Booleans:** prefix with `is_` or `has_` so the name reads as a yes/no predicate:
  `is_active`, `is_deleted`, `has_shipped`.
- **Encode units in measurement columns.** When a numeric column always holds one unit,
  put the unit in the name: `temperature_c`, `pressure_bar`, `duration_seconds`,
  `weight_kg`. This prevents an entire class of unit-confusion bugs. (If you instead
  store a generic `value` alongside a separate `unit` column, that's a reasonable
  flexible-schema alternative — just choose deliberately.)
- **Audit columns:** it's common and worthwhile to add `created_at` and `updated_at`
  to most tables from the start.

## Constraints and indexes

Give constraints predictable names rather than letting the database auto-generate them,
so migrations diff cleanly and you can reference constraints by name. A common scheme:

| Object | Pattern | Example |
|---|---|---|
| Primary key | `pk_<table>` | `pk_orders` |
| Foreign key | `fk_<table>_<column>_<ref_table>` | `fk_orders_customer_id_customers` |
| Unique | `uq_<table>_<column>` | `uq_users_email` |
| Index | `ix_<table>_<column>` | `ix_readings_recorded_at` |
| Check | `ck_<table>_<name>` | `ck_orders_total_positive` |

### SQLAlchemy: enforce it automatically

Set a naming convention on your `MetaData` once, and SQLAlchemy (and Alembic
autogenerate) will name constraints consistently for you:

```python
from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
```

Do this before your first migration — applying it later renames existing constraints.

## Quick reference: database identifiers

| Element | Convention | Example |
|---|---|---|
| Table | lowercase, `snake_case`, plural | `order_items` |
| Column | lowercase, `snake_case` | `unit_price` |
| Primary key | `id` | `id` |
| Foreign key | `<singular_table>_id` | `customer_id` |
| Timestamp | `*_at` | `created_at` |
| Date | `*_date` | `ship_date` |
| Boolean | `is_*` / `has_*` | `is_active` |
| Measurement | `<name>_<unit>` | `weight_kg` |

## File and directory naming

### General rules

- **Default to lowercase**, and **avoid spaces and special characters**. Spaces force
  quoting and break many command-line tools and scripts; a name like `my-report.md` is
  safe everywhere, `My Report.md` is not.
- **Pick one word-separator per context:** `snake_case` for Python code, `kebab-case`
  for anything that appears in a URL or as a doc, and `PascalCase` only where a language
  or framework expects it (class files, React components).

### Source code files

- **Python:** use `snake_case.py` for modules (`process_data.py`, `claude_via_mcp.py`),
  per PEP 8. Package directories should be short, all-lowercase, and ideally without
  underscores (`api`, `models`). There's no class-per-file rule in Python — group
  related classes in one module.
- **JavaScript / TypeScript:** conventions vary by ecosystem — `kebab-case` or
  `camelCase` for modules, `PascalCase.tsx` for React components. Follow your
  framework's lead and stay consistent.
- **Match the file name to its main contents:** a module centered on `OrderService`
  belongs in `order_service.py`.

### Directories

- Lowercase and short, using `snake_case` or `kebab-case`. For Python, package
  directories must be valid import names, so use `snake_case` with **no hyphens**
  (`data_access/`, not `data-access/`).
- Conventional top-level folders: your package or `src/`, plus `tests/`, `docs/`,
  and `scripts/`.

### Documentation and meta files

- **Root-level meta files go in ALL-CAPS:** `README.md`, `LICENSE`, `CONTRIBUTING.md`,
  `CHANGELOG.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, `CONVENTIONS.md`. Uppercase sorts
  them to the top of a directory listing and signals "repo-level, read first." A subset
  (`README`, `LICENSE`, `CONTRIBUTING`, `CODE_OF_CONDUCT`, `SECURITY`) is also
  auto-recognized and surfaced by GitHub.
- **Docs inside `docs/`:** lowercase `kebab-case` (`docs/getting-started.md`,
  `docs/naming-conventions.md`). The all-caps treatment is only for the root; once a doc
  lives in a subfolder, lowercase is idiomatic.

### Config and dotfiles

- Use the exact lowercase names the tools expect: `.gitignore`, `.env`, `.env.example`,
  `requirements.txt`, `pyproject.toml`, `docker-compose.yml`. `Dockerfile` is the one
  conventional exception that stays capitalized, because the tooling looks for that name.

### Cross-platform case sensitivity

This one causes real bugs: **Windows and macOS treat filenames case-insensitively, but
Linux and Git are case-sensitive.** So `Utils.py` and `utils.py` look like the same file
on your machine but are two different files on a Linux CI server or a teammate's box — a
classic "works locally, fails in CI" trap. Keeping every filename lowercase avoids it
entirely, which matters most when you develop on Windows and run CI or deploy on Linux.

### Quick reference: files and directories

| Item | Convention | Example |
|---|---|---|
| Python module | `snake_case.py` | `order_service.py` |
| Python package dir | lowercase `snake_case` | `data_access/` |
| Root meta doc | `ALL_CAPS.md` | `README.md`, `CONVENTIONS.md` |
| Doc in `docs/` | lowercase `kebab-case` | `getting-started.md` |
| Config / dotfile | exact lowercase tool name | `.gitignore`, `pyproject.toml` |

## MCP tool naming

The MCP server runs two tiers (`operator` and `admin`; the admin tier is a
superset). Tool names follow one rule: **admin tools never shadow operator
tools.**

- **Writes are uniform.** `create_<table>`, `update_<table>`, and
  `delete_<table>` are used everywhere. They never collide with operator
  tools, which are read-only apart from `record_tag_value`. A write that is
  neither a single-row create nor an edit takes a verb that says what it
  does — `wire`/`unwire_element_attribute`, and
  `add_default_measurement_units`, which bulk-seeds a whole standard list
  and is idempotent rather than conflicting.
- **Reads split by whether the operator tier already browses that table:**
  - **Hierarchy tables** (`enterprise`, `site`, `area`, `tag`) — the operator
    tier already lists them (this is the browse tree behind
    `browse_hierarchy`). The admin tier **reuses that operator `list_<table>`**
    for browsing and adds **`get_<table>`** for the full editable record,
    because the operator list is a lossy display view (e.g. `list_tags`
    returns a unit abbreviation and a `lookup_typed` flag, not `lookup_id` /
    `measurement_unit_id`).
  - **Reference tables** (`measurement_units`, `lookups`, `lookup_values`) —
    the operator tier does not list them, so the admin tier **owns
    `list_<table>`**, and since that list returns complete records there is no
    separate `get_`.

The resulting asymmetry (some admin tables expose `list_`, others `get_`) is
intentional: it tracks a real difference in the tables' roles (browse tree vs
reference data), not an accident. Prefer this over blanket `admin_`-prefixing,
which is more verbose and would force renaming already-shipped tools.

- **Instance tables split by consumer.** For tables an operator *navigates*
  during normal work but doesn't configure — `elements`, `element_attributes`,
  `event_frame_templates`, `measurement_views` — the **reads live on the operator tier** and the
  writes stay admin. The test is who consumes the data during operations: an
  operator has to walk FV01 → Temperature → readings, and to pick a batch type
  before starting one, so those `list_`/`get_` tools are decorated
  `@mcp.tool`. Defining the asset model remains admin-only.
- **Operational writes belong to the operator.** `event_frames` are the
  exception to "writes are uniform and admin-only": starting, closing,
  reopening, correcting, and deleting a batch is operational work, not
  configuration, so the whole `create`/`close`/`reopen`/`update`/
  `delete_event_frame` lifecycle is operator-tier (alongside
  `record_tag_value` and the reading corrections). Their *wiring*
  (`wire`/`unwire_event_frame_attribute`) stays admin, since that shapes the
  model. Note this widens the operator write surface, which a shared-secret
  connector cannot scope further — per-user identity is the eventual fix.

Destructive admin tools (`delete_*`) take a `confirm: bool = False` and only
preview until called again with `confirm=true`. Operator-tier destructive
tools (`delete_event_frame`, `delete_tag_value`) follow the same rule.

Every tool declares its access with `@_guard`, directly under `@mcp.tool`
(or as the outermost decorator on a config tool): one keyword per id
argument, naming the model and the level the call needs on it --
`@_guard(element_id=(Element, OPERATE), parent_id=(EventFrame, OPERATE))`.
Check every id the tool takes, not just the main one. A list tool takes
`@_guard()` and passes its rows through `_visible`. A tool without a guard
fails `test_every_tool_is_guarded`; see `brewerypi/access.py` for the
levels.

`users` and `memberships` follow the reference-table pattern (the admin
tier owns `list_`). `create_membership` takes the person's `email` rather
than a `user_id`, because an admin cannot see someone who has no access
yet -- so cannot look up their id -- but knows who they are inviting.

## When to deviate

Override any of these only for a deliberate reason: an existing schema or codebase you
must match, a team or company standard already in place, or a language/framework that
strongly assumes a different convention. In those cases, consistency with the
established standard wins over this one.
