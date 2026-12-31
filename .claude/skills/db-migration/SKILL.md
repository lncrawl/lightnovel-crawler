---
name: db-migration
description: Schema changes in lncrawl — SQLModel DAO models, Alembic migration workflow (dev migrate CLI), Postgres/SQLite dialect differences, enum-sync migrations. Use when adding/changing a DAO model field or writing/reviewing a migration.
---

# Schema changes

ORM: SQLModel/SQLAlchemy. Models in `lncrawl/dao/`, migrations in
`lncrawl/migrations/versions/`. `ctx.db.bootstrap()` runs on startup and **evolves the schema
differently per dialect** (`services/db.py`):

- **Fresh DB (any dialect):** built directly from the models with `create_all()` + `stamp head`
  — the migration history is never replayed on a new install.
- **Existing SQLite (single-user CLI/desktop):** **migration scripts are never executed at
  runtime.** A fingerprint of the models is cached in `PRAGMA user_version`; a matching
  fingerprint makes startup a single PRAGMA read (no Alembic import). On a mismatch the schema
  is reconciled *additively* — create missing tables/columns/indexes, skip drops and type
  changes — so an older app runs safely against a newer DB and no migration can corrupt data.
- **Existing Postgres/MySQL (server):** real Alembic migrations (`upgrade head`). A
  revision that the scripts here do not have is from a newer version: the start ends with
  `DatabaseTooNew` and changes nothing. The usual start is one query:
  `_at_newest_revision` compares `alembic_version` with the head that `_newest_revision` reads
  from the text of the scripts, and loads Alembic only when they differ. That reader wants
  `revision` and `down_revision` as plain strings in double quotes, as the template writes
  them; `dev migrate verify` fails when it and Alembic name different heads.

**Migration scripts still matter** — they are the mechanism for the server and the correctness
gate in CI (`dev migrate verify` replays every script from base and strict-checks against the
models). SQLite just doesn't consume them at runtime. Always generate a script for a model
change; CI fails otherwise.

**Additive-first discipline (what keeps SQLite self-healing):** prefer backward-compatible
model changes — new columns must be **nullable or have a `server_default`** (SQLite adds them
NULLable regardless). Renames, type narrowing, splits, and backfills are *non-additive*: they
apply on the server via the script, but on SQLite degrade to additive (the old column lingers,
data is not migrated). To carry data over there too, share the conversion between the script and
`_bootstrap_sqlite`, as `migrations/read_history.py` does. Watch for a column that is NOT NULL
without a `server_default`: once it is gone from the model it still lingers in an old SQLite
file, and every insert into that table fails. Drop it in `_bootstrap_sqlite` as well. What is added
there runs only when the fingerprint changes, so add a line to `parts` in `_schema_fingerprint`.

## DAO model conventions

- Every table extends `BaseTable` (`dao/_base.py`): UUID string `id` PK, `created_at`/
  `updated_at` as UNIX-ms `BigInteger` (auto-touched by a `before_update` event), and a JSON
  `extra` dict. Set `table=True` + `__tablename__`; composite indexes via `__table_args__`.
- Enum columns are stored as **plain scalars, never native DB enums**. IntEnum columns use
  `sa_type=IntEnumType(SomeEnum)` (`dao/_enum.py`) → `SMALLINT` holding the member **value**
  (correct numeric ordering on every dialect; reads return the enum member and tolerate legacy
  name strings). String-enum columns use `sa_type=sa.Enum(SomeEnum, native_enum=False)` →
  `VARCHAR` holding the member **name**. Because there is no native `ENUM` type, adding an enum
  member needs **no migration**, but for a long name in a string enum (step 4). Enums live in
  `lncrawl/enums.py` and are re-exported from `dao/__init__.py`, which also maintains the
  `models`/`tables` lists Alembic metadata uses.
- Use `sa_type=sa.BigInteger` for large ints, `index=True` for queried fields, and a
  `server_default` when adding a NOT NULL column to an existing table.

## Recipe

1. Edit the DAO model in `lncrawl/dao/*.py`.
2. Generate a revision: `uv run python -m lncrawl dev migrate add "message"` (autogenerate by
   default; `-n/--no-auto` for a hand-written one). Files land in `migrations/versions/` with
   a timestamp filename template and are auto-formatted by a `black` post-write hook — the
   Alembic config is built in code (`services/db.py`), not `alembic.ini`.
3. Review the generated `upgrade()`/`downgrade()` — keep them symmetric
   (`add_column`+`create_index` ↔ `drop_index`+`drop_column`). House style: module docstring
   with Revision ID/Revises/Create Date, `revision`/`down_revision` constants, and a
   `dialect = op.get_context().dialect.name` guard when behavior differs per dialect.
4. **Adding a member to an existing enum needs no migration** — enum columns are plain
   `SMALLINT`/`VARCHAR` (see the enum bullet above), so new members just work. The legacy
   `sync_*` revisions and `2026_07_14_*_drop_native_enums` are the historical record of
   removing the native types; don't add new enum-sync migrations. The exception is a member of
   `UserRole` or `OutputFormat` whose name is longer than any before: the `VARCHAR` is as long
   as the longest one (5 now), and Postgres and MySQL refuse more. Widen the column in a script.
   `dev migrate verify` does not see this on SQLite.
5. Verify: `uv run python -m lncrawl dev migrate verify` (upgrades to head + strict schema
   check — this is also the CI gate). Local apply/rollback/status:
   `dev migrate up` / `dev migrate down` / `dev migrate status`.

## Dialect notes

- SQLite is the default (`sqlite.db` in the data dir); `DATABASE_URL` switches to
  Postgres/MySQL. `env.py` enables `render_as_batch` only on SQLite (table-rebuild for
  ALTER/DROP support) — write normal Alembic ops and let batch mode handle it.
- SQLite follows foreign keys (`_keep_links` in `services/db.py`), except in `env.py`, where a table
  that batch mode drops would take the rows of others along. A SQLite database keeps the `ondelete`
  it was made with: changing the rule of a column in the model does not reach it, so a delete can be
  refused there. Rows that older versions left behind can point at nothing, so a conversion on SQLite
  joins the tables that it refers to.
- Index changes go inside `with op.batch_alter_table(...)`, also a plain `create_index`.
- MySQL: a JSON column takes a default only as an expression (`sa.text("('{}')")`), a
  `VARCHAR` needs a length (`AutoString()` has one), and `alter_column` makes a column
  nullable unless it gets `existing_nullable=False`.
- MySQL keeps an index for each foreign key and drops its own without a word once another
  index starts with that column. A downgrade that drops such an index creates one for the key
  first (`if dialect == "mysql": op.create_index("<table>_<column>_fkey", ...)`), and the
  upgrade ends with `drop_spare_index` (`migrations/mysql_indexes.py`) to remove it again.
- A database made from the models names its constraints as the database likes, so on MySQL
  the scripts cannot take it down: their downgrades drop foreign keys by the names the scripts
  gave. Downgrades are for a database that the scripts built.
- A member of an IntEnum that is renamed, and that a table ever held by name, goes into
  `OLD_NAMES` (`migrations/enum_names.py`). The script that turned names into numbers and the
  start of SQLite both read it, and a name they do not know becomes NULL or stays text.
- Scripts carry no explanatory comments.
- Session pattern in services: `with ctx.db.session() as sess:` — `expire_on_commit=False`
  and **no auto-commit**; every writer calls `sess.commit()` explicitly.
