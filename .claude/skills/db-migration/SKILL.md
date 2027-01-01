---
name: db-migration
description: Change the database schema of lncrawl. Use when adding or changing a field of a DAO model, or writing or reviewing an Alembic migration.
---

# Schema changes

Models are in `lncrawl/dao/`, scripts in `lncrawl/migrations/versions/`. At each start `ctx.db.bootstrap()`
(`services/db/`) brings a database up to date, in one of three ways:

| Database                | What happens                                                                        |
| ----------------------- | ----------------------------------------------------------------------------------- |
| New, of any kind        | Made from the models, and stamped as the newest. No script runs                     |
| SQLite that exists      | **No script runs.** What the models have and it lacks is added: tables, columns, indexes. Nothing is dropped, renamed or converted |
| Postgres or MySQL       | The scripts run (`upgrade head`). A revision it does not know ends in `DatabaseTooNew` |

So every model change needs a script (CI checks), and has to work on SQLite without one:

- **A new column is nullable or has a `server_default`.**
- A rename, a split or a backfill does not reach SQLite. To carry data over there, share the conversion between the
  script and `update_sqlite` (`services/db/sqlite.py`), as `migrations/read_history.py` does, and add a line to
  `parts` in `_fingerprint`, or it does not run.
- A NOT NULL column without a `server_default` stays in old SQLite files after it left the model, and every insert
  fails. Drop it in `update_sqlite` as well.

## Recipe

1. Edit the model in `lncrawl/dao/`.
2. `uv run python -m lncrawl dev migrate add "message"`. `-n` makes an empty one, to write by hand.
3. Review it. `downgrade()` mirrors `upgrade()`. Guard what differs with
   `dialect = op.get_context().dialect.name`. No explanatory comments.
4. `uv run python -m lncrawl dev migrate verify`: replays every script and compares with the models, as CI does.
   `dev migrate up`, `down` and `status` work on the local database.

Keep `revision` and `down_revision` as plain strings in double quotes, as the template writes them:
`latest_in_text` reads them from the text.

## Models

- Extend `BaseTable` (`dao/_base.py`): a UUID string `id`, `created_at` and `updated_at` in UNIX ms, a JSON
  `extra`. Set `table=True` and `__tablename__`. Composite indexes go in `__table_args__`.
- An IntEnum column uses `sa_type=IntEnumType(SomeEnum)` and stores the number. A string enum uses
  `sa_type=sa.Enum(SomeEnum, native_enum=False)` and stores the **name**. Large numbers use `sa.BigInteger`.
- **A new enum member needs no migration**, with one exception: a name in `UserRole` or `OutputFormat` that is
  longer than any before (5 characters now). Widen the `VARCHAR` in a script. `verify` does not see this on SQLite.
- **Free text uses `sa_type=sa.Text`**, such as a title, an address or an error: a plain `str` holds 255 letters on
  MySQL. An index there needs a length, and takes `a` and `A` as the same. Where they differ, as in the address of a
  novel or a tag, use `exact_text()` (`dao/_text.py`).
- A renamed IntEnum member that a table ever held by name goes into `OLD_NAMES` (`migrations/enum_names.py`).
- Sessions: `with ctx.db.session() as sess:`. Nothing commits by itself, so call `sess.commit()`.

## Dialects

- Put index changes inside `with op.batch_alter_table(...)`, a plain `create_index` too.
- SQLite follows foreign keys, but keeps the `ondelete` it was made with: a changed rule does not reach it. Old
  rows can point at nothing, so a conversion joins the tables it refers to.
- MySQL: a JSON column takes a default only as `sa.text("('{}')")`. A `VARCHAR` needs a length. `alter_column`
  makes a column nullable unless it gets `existing_nullable=False`.
- MySQL refuses an `UPDATE` or `DELETE` that reads its own table in a subquery, and MariaDB locks all of it. Give it
  the ids from `ids_to_write` (`services/jobs/queries.py`).
- MySQL sets the columns of an `UPDATE` one after the other, and a later one sees the new value of an earlier one.
  Where that matters, use `.ordered_values(...)`.
- MySQL drops its index for a foreign key once another one starts with that column. A downgrade that drops the
  other one first makes one for the key (`if dialect == "mysql": op.create_index("<table>_<column>_fkey", ...)`),
  and the upgrade ends with `drop_spare_index` (`migrations/mysql_indexes.py`).
- Downgrades work only on a database that the scripts built, since they drop constraints by name.
