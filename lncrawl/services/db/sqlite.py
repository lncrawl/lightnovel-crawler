"""How an SQLite library from another version gets the tables of this one, without any script.

Only what is missing is added. Nothing is dropped, renamed or converted to another type, so an older
app can still open the library afterwards.
"""

from collections.abc import Iterator
from contextlib import contextmanager
import hashlib
import logging
from pathlib import Path
import shutil
from typing import Any

from sqlalchemy.engine import Engine
import sqlmodel as sa

from ...context import ctx
from ...dao import SQLModel
from ...exceptions import DatabaseProblem

logger = logging.getLogger(__name__)


def update_sqlite(engine: Engine) -> None:
    """Bring a library up to date. One that is needs a single query, and no Alembic."""
    with engine.connect() as conn:
        if conn.exec_driver_sql("PRAGMA user_version").scalar() == _fingerprint():
            return
    logger.info("Schema changed; reconciling SQLite database with models.")
    with _put_back_on_failure(engine):
        _convert_read_history(engine)
        _index_read_history(engine)
        _add_missing(engine)
        _number_enums(engine)
        mark_updated(engine)


def mark_updated(engine: Engine) -> None:
    """Note in the library that it has all that the models have."""
    with engine.begin() as conn:
        conn.exec_driver_sql(f"PRAGMA user_version = {_fingerprint()}")


def _fingerprint() -> int:
    """A number for the tables, columns and indexes of the models, in the 31 bits SQLite has."""
    # What `update_sqlite` does beyond the models. A new line here makes it run again.
    parts = ["index read_history"]
    for table in sorted(SQLModel.metadata.tables.values(), key=lambda t: t.name):
        columns = ",".join(sorted(f"{c.name}:{c.type}" for c in table.columns))
        indexes = ",".join(sorted(str(i.name) for i in table.indexes))
        parts.append(f"{table.name}({columns})[{indexes}]")
    digest = hashlib.sha256("|".join(parts).encode()).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF


@contextmanager
def _put_back_on_failure(engine: Engine) -> Iterator[None]:
    """Keep a copy of the library while it is changed, and put it back when that fails."""
    path = Path(str(engine.url.database))
    backup = path.with_name(path.name + ".bak")
    engine.dispose()  # lets go of the file
    shutil.copy2(path, backup)
    logger.info(f"Database backed up to '{backup}'.")
    try:
        yield
    except Exception as e:
        engine.dispose()
        shutil.copy2(backup, path)
        logger.warning(
            f"Restored database from '{backup}' after a failed migration. "
            "Your data is intact; please report this so the migration can be fixed."
        )
        raise DatabaseProblem(
            "The database could not be updated for this version, and was put back as it was."
        ) from e
    try:
        backup.unlink()
    except OSError:
        logger.debug(f"Could not remove backup '{backup}'.")


def _convert_read_history(engine: Engine) -> None:
    """Carry over what was read, from before it was stored by novel.

    The old table stays, as every other one that is not used any more.
    """
    from ...migrations.read_history import convert_read_history

    with engine.begin() as conn:
        tables = sa.inspect(conn).get_table_names()
        if "read_history" not in tables or "read_progress" in tables:
            return
        # Python begins a transaction only before the first row, so a start that was cut here
        # left the new table empty, and the next one took it as done.
        conn.exec_driver_sql("BEGIN")
        SQLModel.metadata.tables["read_progress"].create(conn)
        total = convert_read_history(conn)
    logger.info(f"Converted the reading history of {total} novel(s).")


def _index_read_history(engine: Engine) -> None:
    """Keep the old reading history from slowing down the deletion of a novel.

    SQLite looks for each deleted chapter in every table that points at one. This one can hold a
    row for each chapter that was ever read, and deleting a novel took a minute.
    """
    with engine.begin() as conn:
        if "read_history" in sa.inspect(conn).get_table_names():
            for column in ("chapter_id", "volume_id"):
                conn.exec_driver_sql(
                    f"CREATE INDEX IF NOT EXISTS ix_read_history_{column}"
                    f" ON read_history ({column})"
                )


def _add_missing(engine: Engine) -> None:
    """Add the tables, columns and indexes that the models have and the library lacks."""
    from alembic.autogenerate import compare_metadata
    from alembic.runtime.migration import MigrationContext

    with engine.connect() as conn:
        options = {
            "compare_type": False,
            "include_object": ctx.db.revisions.include_object,
        }
        comparison = MigrationContext.configure(conn, opts=options)
        differences = compare_metadata(comparison, SQLModel.metadata)

    added: list[str] = []
    for difference in differences:
        match difference:
            case ("add_table", table):
                table.create(engine, checkfirst=True)
                added.append(table.name)
            case ("add_column", _, table, column):
                _add_column(engine, table, column)
                added.append(f"{table}.{column.name}")
            case ("add_index", index):
                index.create(engine, checkfirst=True)
    if added:
        logger.info(f"Added to the database: {', '.join(added)}")


def _add_column(engine: Engine, table: str, column: Any) -> None:
    """Add *column*, which is always nullable, as the rows that are there have no value for it."""
    dialect = engine.dialect
    ddl = f'ALTER TABLE "{table}" ADD COLUMN "{column.name}" {column.type.compile(dialect=dialect)}'
    # As a CREATE TABLE writes it: a text in quotes, and a value in place of its parameter
    compiler = dialect.ddl_compiler(dialect, None)  # type: ignore[arg-type]
    default = compiler.get_column_default_string(column)
    if default is not None:
        ddl += f" DEFAULT {default}"
    with engine.begin() as conn:
        conn.exec_driver_sql(ddl)


def _number_enums(engine: Engine) -> None:
    """Turn the names that older versions stored for an IntEnum into its numbers."""
    from ...dao._enum import IntEnumType
    from ...migrations.enum_names import stored_names

    with engine.begin() as conn:
        for table in SQLModel.metadata.sorted_tables:
            for column in table.columns:
                if not isinstance(column.type, IntEnumType):
                    continue
                # One pass over the table for a column, and not one for each member
                names = stored_names(column.type.enum_class)
                cases = " ".join("WHEN ? THEN ?" for _ in names)
                marks = ", ".join("?" for _ in names)
                conn.exec_driver_sql(
                    f'UPDATE "{table.name}" SET "{column.name}" = CASE "{column.name}" {cases} END'
                    f' WHERE "{column.name}" IN ({marks})',
                    (*(part for pair in names.items() for part in pair), *names),
                )
