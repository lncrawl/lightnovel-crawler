from collections.abc import Mapping, Sequence
from functools import cached_property
import logging
from pathlib import Path
import sys
import time
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import make_url
import sqlmodel as sa

from ..context import ctx
from ..dao import SQLModel
from ..exceptions import DatabaseProblem, DatabaseTooNew, DatabaseUnreachable

logger = logging.getLogger(__name__)

_DEFAULT_PORTS = {
    "postgresql": 5432,
    "mysql": 3306,
    "mariadb": 3306,
}


def _localhost_address(port: int, wait: float = 3.0) -> str | None:
    """The address of `localhost` that takes a connection on *port*, if it has several.

    Windows needs two seconds to give up on an address where nothing listens, and `::1` is
    tried first. A database in Docker is published on `127.0.0.1` alone, so every new
    connection to `localhost` waited those two seconds, and a start opens two of them.
    All addresses are tried at once here, and the one that answers is used from then on.
    """
    import select
    import socket

    try:
        found = socket.getaddrinfo("localhost", port, type=socket.SOCK_STREAM)
    except OSError:
        return None
    if len(found) < 2:
        return None

    opened: list[socket.socket] = []
    waiting: dict[socket.socket, str] = {}
    try:
        for family, kind, proto, _, address in found:
            try:
                sock = socket.socket(family, kind, proto)
            except OSError:
                continue
            opened.append(sock)
            sock.setblocking(False)
            sock.connect_ex(address)
            waiting[sock] = str(address[0])

        deadline = time.monotonic() + wait
        while waiting:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            pending = list(waiting)
            _, ready, failed = select.select([], pending, pending, left)
            for sock in ready:
                if sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) == 0:
                    return waiting[sock]
            for sock in (*ready, *failed):
                waiting.pop(sock, None)
        return None
    finally:
        for sock in opened:
            sock.close()


def _first_line(error: Exception) -> str:
    """What the driver of the database says of *error*, without the statement and the links."""
    text = str(getattr(error, "orig", None) or error).strip()
    return text.splitlines()[0] if text else type(error).__name__


def _log_failure(what: str, error: Exception) -> None:
    """Log all of *error*. In a terminal that takes `-l`, or its reason would be lost in it."""
    if ctx.logger.is_warn or not sys.stderr.isatty():
        logger.error(f"{what}.", exc_info=error)
    else:
        logger.error(f"{what}: {_first_line(error)} (-l shows more)")


def _keep_links(connection: Any, _record: Any) -> None:
    """Make SQLite follow the links between the tables, which it does not on a new connection.

    Without it a deleted novel leaves its chapters behind, and a deleted user their libraries.
    """
    connection.execute("PRAGMA foreign_keys=ON")


class DB:
    def __init__(self) -> None:
        pass

    @cached_property
    def engine(self):
        return self._create_engine(ctx.config.db.url)

    def close(self):
        if "engine" in self.__dict__:
            self.engine.dispose()
            self.__dict__.pop("engine")

    def ping(self) -> None:
        """Raises when the database does not answer."""
        with self.engine.connect() as conn:
            conn.execute(sa.text("SELECT 1"))

    def session(
        self,
        *,
        autoflush: bool = True,
        expire_on_commit: bool = False,
        enable_baked_queries: bool = True,
    ):
        return sa.Session(
            self.engine,
            autoflush=autoflush,
            expire_on_commit=expire_on_commit,
            enable_baked_queries=enable_baked_queries,
        )

    def exec(
        self,
        raw_sql: str,
        parameters: Sequence | None = None,
        execution_options: Mapping | None = None,
    ):
        r"""Executes a string SQL statement on the DBAPI cursor directly,
        without any SQL compilation steps.

         Multiple dictionaries::

             conn.exec_driver_sql(
                 "INSERT INTO table (id, value) VALUES (%(id)s, %(value)s)",
                 [{"id": 1, "value": "v1"}, {"id": 2, "value": "v2"}],
             )

         Single dictionary::

             conn.exec_driver_sql(
                 "INSERT INTO table (id, value) VALUES (%(id)s, %(value)s)",
                 dict(id=1, value="v1"),
             )

         Single tuple::

             conn.exec_driver_sql("INSERT INTO table (id, value) VALUES (?, ?)", (1, "v1"))

        """
        with self.engine.begin() as conn:
            return conn.exec_driver_sql(raw_sql, parameters, execution_options)

    # ------------------------------------------------------------------ #
    #                          Prepare Database                          #
    # ------------------------------------------------------------------ #

    def bootstrap(self) -> None:
        """Make the database ready for the models.

        Raises `DatabaseProblem` with the reason when that cannot be done. The database is not
        deleted or started anew then.
        """
        try:
            self._prepare()
        except DatabaseProblem:
            raise
        except Exception as e:
            _log_failure("Could not prepare the database", e)
            raise DatabaseProblem(self._reason(e)) from e

    def _reason(self, error: Exception) -> str:
        """What to tell of an error that has no words of its own, such as a damaged file."""
        said = _first_line(error)
        try:
            path = self._sqlite_path()
        except Exception:
            path = None
        what = f"The database file '{path}'" if path else "The database"
        return f"{what} cannot be used: {said.rstrip('.')}."

    def _prepare(self) -> None:
        # Schema evolution is split by dialect. SQLite (single-user CLI/desktop)
        # never executes migration scripts at runtime: a fresh DB is built
        # straight from the models and an existing DB is reconciled additively.
        # This keeps CLI startup near-free and immune to migration-replay bugs.
        # Server dialects (Postgres/MySQL, multi-user, unrecoverable data) keep
        # real Alembic migrations. See the `db-migration` skill for the rules.
        start_time = time.monotonic()
        logger.info(f"Database: '{make_url(ctx.config.db.url)}'")
        if not self._at_newest_revision():
            self._ensure_database()
            if not self.has_any_tables():
                self._bootstrap_fresh()
            elif self.engine.dialect.name == "sqlite":
                self._bootstrap_sqlite()
            else:
                self._bootstrap_server()
        logger.info(f"Bootstrap complete in {time.monotonic() - start_time:0.3} seconds")

    def _at_newest_revision(self) -> bool:
        """Whether a server database is at the newest revision already, in one query.

        The usual start of one. It loads neither Alembic nor the scripts, and opens no
        second connection to see that the database is there. Anything but a plain yes, such
        as a database that is not there yet, goes the long way.
        """
        if self.engine.dialect.name == "sqlite":
            return False
        newest = self._newest_revision()
        if not newest:
            return False
        try:
            with self.engine.connect() as conn:
                found = conn.exec_driver_sql("SELECT version_num FROM alembic_version").all()
        except Exception:
            return False
        return [row[0] for row in found] == [newest]

    def _newest_revision(self) -> str | None:
        """The newest revision as the scripts name it, read from their text.

        None when that is not plain to read: a script without an id, one that joins two
        others, or more than one end. Alembic then finds it, as `latest_revision` does.
        """
        import re

        line = re.compile(r'^(revision|down_revision)\b[^=\n]*=[ \t]*(?:"(\w+)"|None)[ \t]*$', re.M)
        versions = Path(__file__).parent.parent / "migrations" / "versions"
        revisions: set[str] = set()
        parents: set[str] = set()
        for script in versions.glob("*.py"):
            if script.name == "__init__.py":
                continue
            named = {m[1]: m[2] for m in line.finditer(script.read_text(encoding="utf-8"))}
            if not named.get("revision") or "down_revision" not in named:
                return None
            revisions.add(named["revision"])
            if named["down_revision"]:
                parents.add(named["down_revision"])
        ends = revisions - parents
        return ends.pop() if len(ends) == 1 else None

    def _bootstrap_fresh(self):
        """Build the current schema directly from models, skipping history."""
        SQLModel.metadata.create_all(self.engine)
        self._stamp_head()
        if self.engine.dialect.name == "sqlite":
            self._set_sqlite_user_version(self._schema_fingerprint())
        logger.info("Database initialized from models.")

    def _bootstrap_sqlite(self):
        """Reconcile an existing SQLite database with the models, no scripts.

        A fingerprint of the models is cached in SQLite's ``user_version``;
        when it matches, startup is a single PRAGMA read with no Alembic import.
        On a mismatch the schema is synced additively (see ``_sync_sqlite_schema``).
        """
        fingerprint = self._schema_fingerprint()
        if self._sqlite_user_version() == fingerprint:
            return  # fast path: schema already matches the models

        logger.info("Schema changed; reconciling SQLite database with models.")
        backup = self._backup_database()
        try:
            self._convert_read_history()
            self._index_read_history()
            self._sync_sqlite_schema()
            self._normalize_enum_values()
        except Exception as e:
            _log_failure("Schema reconciliation failed", e)
            self._restore_database(backup)
            raise DatabaseProblem(
                "The database could not be updated for this version, and was put back as it was."
            ) from e
        else:
            self._set_sqlite_user_version(fingerprint)
            self._discard_backup(backup)

    def _convert_read_history(self) -> None:
        """Carry over what was read, from before it was stored by novel.

        The old table stays, as every other one that is not used any more.
        """
        from ..migrations.read_history import convert_read_history

        with self.engine.begin() as conn:
            tables = sa.inspect(conn).get_table_names()
            if "read_history" not in tables or "read_progress" in tables:
                return
            # Python begins a transaction only before the first row, so a start that was cut here
            # left the new table empty, and the next one took it as done.
            conn.exec_driver_sql("BEGIN")
            SQLModel.metadata.tables["read_progress"].create(conn)
            total = convert_read_history(conn)
        logger.info(f"Converted the reading history of {total} novel(s).")

    def _index_read_history(self) -> None:
        """Keep the old reading history from slowing down the deletion of a novel.

        SQLite looks for each deleted chapter in every table that points at one. This one can
        hold a row for each chapter that was ever read, and deleting a novel took a minute.
        """
        with self.engine.begin() as conn:
            if "read_history" in sa.inspect(conn).get_table_names():
                for column in ("chapter_id", "volume_id"):
                    conn.exec_driver_sql(
                        f"CREATE INDEX IF NOT EXISTS ix_read_history_{column}"
                        f" ON read_history ({column})"
                    )

    def _normalize_enum_values(self) -> None:
        """Rewrite legacy enum rows that stored the member name as an integer.

        IntEnum columns used to be persisted by name (e.g. ``status='SUCCESS'``);
        they are now stored by value. Migration scripts handle this on the server,
        but SQLite reconciles at runtime, so convert any lingering name strings
        here. Idempotent: once converted, the WHERE clauses match nothing.
        """
        from ..dao._enum import IntEnumType
        from ..migrations.enum_names import stored_names

        columns = [
            (table.name, col.name, col.type.enum_class)
            for table in SQLModel.metadata.sorted_tables
            for col in table.columns
            if isinstance(col.type, IntEnumType)
        ]
        if not columns:
            return
        with self.engine.begin() as conn:
            for table, column, enum_class in columns:
                # One pass over the table for a column, and not one for each member
                names = stored_names(enum_class)
                cases = " ".join("WHEN ? THEN ?" for _ in names)
                marks = ", ".join("?" for _ in names)
                conn.exec_driver_sql(
                    f'UPDATE "{table}" SET "{column}" = CASE "{column}" {cases} END'
                    f' WHERE "{column}" IN ({marks})',
                    (*(part for pair in names.items() for part in pair), *names),
                )

    def _bootstrap_server(self):
        """Run real Alembic migrations for Postgres/MySQL deployments."""
        from alembic import command

        base = self.base_revision()
        if base and not self.current_revision():
            command.stamp(self.alembic_config, base)

        current, latest = self.current_revision(), self.latest_revision()
        if current == latest:
            return
        if current not in {x.revision for x in self.alembic_script.walk_revisions()}:
            # The way back is in a script that this version does not have.
            logger.error(f"The database is at revision {current}, and the app at {latest}.")
            raise DatabaseTooNew(
                "The database was last used by a newer version of Lightnovel Crawler."
                " Update the app to open it."
            )

        try:
            command.upgrade(self.alembic_config, "head")
            logger.info("Database migrations applied.")
        except Exception as e:
            _log_failure("Database migration failed", e)
            raise DatabaseProblem(
                "The database could not be updated for this version. Your library is still in it."
            ) from e

    def _stamp_head(self):
        from alembic import command

        command.stamp(self.alembic_config, "head")

    # ------------------------------------------------------------------ #
    #                     SQLite schema reconciliation                    #
    # ------------------------------------------------------------------ #

    def _schema_fingerprint(self) -> int:
        """Stable 31-bit fingerprint of the model schema (table/column/index names).

        Changes whenever a table, column or index is added/removed/retyped, which
        is exactly when SQLite needs reconciling. Fits SQLite's signed 32-bit
        ``user_version``.
        """
        import hashlib

        # What `_bootstrap_sqlite` does beyond the models. A new line here makes it run again.
        parts = ["index read_history"]
        for table in sorted(SQLModel.metadata.tables.values(), key=lambda t: t.name):
            cols = ",".join(sorted(f"{c.name}:{c.type}" for c in table.columns))
            indexes = ",".join(sorted(str(i.name) for i in table.indexes))
            parts.append(f"{table.name}({cols})[{indexes}]")
        digest = hashlib.sha256("|".join(parts).encode()).digest()
        return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF

    def _sqlite_user_version(self) -> int | None:
        with self.engine.connect() as conn:
            return conn.exec_driver_sql("PRAGMA user_version").scalar()

    def _set_sqlite_user_version(self, value: int) -> None:
        # PRAGMA does not accept bound parameters; value is a validated int.
        with self.engine.begin() as conn:
            conn.exec_driver_sql(f"PRAGMA user_version = {int(value)}")

    def _sync_sqlite_schema(self) -> None:
        """Apply only additive schema differences (create tables/columns/indexes).

        Drops and type changes are skipped: SQLite is dynamically typed so type
        changes are irrelevant, and skipping drops is what makes running an older
        app against a newer database non-destructive. Non-additive intent (renames,
        backfills) is carried by server migration scripts only; on SQLite it
        degrades to additive (stale columns remain, re-crawl to refresh).
        """
        from alembic.autogenerate import compare_metadata
        from alembic.runtime.migration import MigrationContext

        with self.engine.connect() as conn:
            mc = MigrationContext.configure(
                conn,
                opts={
                    "compare_type": lambda *a: False,
                    "include_object": self.include_object,
                },
            )
            diff = list(compare_metadata(mc, SQLModel.metadata))

        added_tables: list[str] = []
        added_columns: list[str] = []
        skipped: list[str] = []
        for op in diff:
            # alembic groups index/fk diffs inside a single-element list
            for entry in op if isinstance(op, list) else [op]:
                if not (isinstance(entry, tuple) and entry):
                    skipped.append(self._format_drift(entry))
                    continue
                kind = entry[0]
                if kind == "add_table":
                    entry[1].create(self.engine, checkfirst=True)
                    added_tables.append(entry[1].name)
                elif kind == "add_column":
                    table_name, column = entry[2], entry[3]
                    self._sqlite_add_column(table_name, column)
                    added_columns.append(f"{table_name}.{column.name}")
                elif kind == "add_index":
                    entry[1].create(self.engine, checkfirst=True)
                else:
                    skipped.append(self._format_drift(entry))

        if added_tables:
            logger.info(f"Added tables: {', '.join(added_tables)}")
        if added_columns:
            logger.info(f"Added columns: {', '.join(added_columns)}")
        if skipped:
            # Non-additive drift (extra columns from a newer app, renames, type
            # changes) is left untouched so old and new apps coexist safely.
            logger.info(f"Skipped {len(skipped)} non-additive schema difference(s).")

    def _sqlite_add_column(self, table_name: str, column) -> None:
        # Always add as NULLable: existing rows have no value, and SQLModel
        # supplies one on every insert, so nullability in the DB is harmless.
        dialect = self.engine.dialect
        col_type = column.type.compile(dialect=dialect)
        ddl = f'ALTER TABLE "{table_name}" ADD COLUMN "{column.name}" {col_type}'
        # As a CREATE TABLE writes it: a text in quotes, and a value in place of its parameter
        compiler = dialect.ddl_compiler(dialect, None)  # type: ignore[arg-type]
        default_sql = compiler.get_column_default_string(column)
        if default_sql is not None:
            ddl += f" DEFAULT {default_sql}"
        with self.engine.begin() as conn:
            conn.exec_driver_sql(ddl)

    @cached_property
    def alembic_config(self):
        from alembic.config import Config

        cfg = Config()
        migration_path = Path(__file__).parent.parent / "migrations"
        cfg.set_main_option("sqlalchemy.url", ctx.config.db.url.replace("%", "%%"))
        cfg.set_main_option("dialect", self.engine.dialect.name)
        cfg.set_main_option("script_location", migration_path.as_posix())
        cfg.set_main_option(
            "file_template",
            r"%%(year)d_%%(month).2d_%%(day).2d_%%(hour).2d_%%(minute).2d_%%(second).2d_%%(slug)s",
        )
        cfg.set_section_option("post_write_hooks", "hooks", "black")
        cfg.set_section_option("post_write_hooks", "black.type", "console_scripts")
        cfg.set_section_option("post_write_hooks", "black.entrypoint", "black")
        cfg.set_section_option("post_write_hooks", "black.options", "REVISION_SCRIPT_FILENAME")
        return cfg

    @cached_property
    def alembic_script(self):
        from alembic.script import ScriptDirectory

        return ScriptDirectory.from_config(self.alembic_config)

    def base_revision(self):
        return self.alembic_script.get_base()

    def latest_revision(self):
        return self.alembic_script.get_current_head()

    def has_any_tables(self):
        with self.engine.connect() as conn:
            return bool(sa.inspect(conn).get_table_names())

    def current_revision(self):
        from alembic.runtime.migration import MigrationContext

        with self.engine.connect() as conn:
            context = MigrationContext.configure(conn)
            return context.get_current_revision()

    def _create_engine(self, db_url: str, **kwargs):
        kwargs.setdefault("echo", ctx.logger.is_debug)

        # Connection arguments for database-specific settings
        connect_args: dict = kwargs.setdefault("connect_args", {})
        if "postgres" in db_url or "mysql" in db_url:
            connect_args.setdefault("connect_timeout", ctx.config.db.connect_timeout)

        # Pool configuration for connection management
        kwargs.setdefault("pool_size", ctx.config.db.pool_size)
        kwargs.setdefault("pool_timeout", ctx.config.db.pool_timeout)
        kwargs.setdefault("pool_recycle", ctx.config.db.pool_recycle)

        # Maximum overflow connections allowed
        kwargs.setdefault("max_overflow", ctx.config.db.pool_size * 3)

        # Test connections before using them (handles disconnects gracefully)
        kwargs.setdefault("pool_pre_ping", True)

        # Create the engine
        engine = sa.create_engine(self._reachable(db_url), **kwargs)
        if ctx.logger.is_debug:
            engine.logger = logger
        if engine.dialect.name == "sqlite":
            event.listen(engine, "connect", _keep_links)

        return engine

    def _reachable(self, db_url: str):
        """The address of a database on `localhost` with the name already resolved."""
        url = make_url(db_url)
        port = url.port or _DEFAULT_PORTS.get(url.get_backend_name())
        if sys.platform != "win32" or url.host != "localhost" or not port:
            return url
        address = _localhost_address(port)
        return url.set(host=address) if address else url

    def _sqlite_path(self) -> Path | None:
        url = make_url(ctx.config.db.url)
        if "sqlite" not in url.drivername:
            return None
        if not url.database or url.database == ":memory:":
            return None
        return Path(url.database)

    def _backup_database(self) -> Path | None:
        db_path = self._sqlite_path()
        if not db_path or not db_path.exists():
            return None
        import shutil

        backup_path = db_path.with_name(db_path.name + ".bak")
        self.close()  # flush and release the file handle before copying
        shutil.copy2(db_path, backup_path)
        logger.info(f"Database backed up to '{backup_path}'.")
        return backup_path

    def _restore_database(self, backup_path: Path | None) -> bool:
        db_path = self._sqlite_path()
        if not db_path or not backup_path or not backup_path.exists():
            return False
        import shutil

        self.close()  # release the half-migrated database before overwriting
        shutil.copy2(backup_path, db_path)
        logger.warning(
            f"Restored database from '{backup_path}' after a failed migration. "
            "Your data is intact; please report this so the migration can be fixed."
        )
        return True

    def _discard_backup(self, backup_path: Path | None) -> None:
        if not backup_path or not backup_path.exists():
            return
        try:
            backup_path.unlink()
        except OSError:
            logger.debug(f"Could not remove backup '{backup_path}'.")

    def _ensure_database(self, wait: float = 10.0) -> None:
        """Create the database if it doesn't exist (MySQL and PostgreSQL only).

        One that is still starting has *wait* seconds to answer. They are not counted in tries,
        as a try takes anything from no time to the whole `connect_timeout`.
        """
        url = make_url(ctx.config.db.url)
        scheme = url.drivername
        database = url.database

        if "sqlite" in scheme:
            return

        if not database:
            raise ValueError("No database name found in the URL")

        if "mysql" in scheme:
            # Not `None`, which `set` reads as "leave it": the address then still names the
            # database that is not there yet, and the server refuses the connection.
            server_url = url.set(database="")
            check_query = sa.text(
                "SELECT SCHEMA_NAME FROM INFORMATION_SCHEMA.SCHEMATA WHERE SCHEMA_NAME = :db_name"
            )
            create_query = sa.text(
                f"CREATE DATABASE `{database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
        elif "postgres" in scheme:
            server_url = url.set(database="postgres")
            check_query = sa.text("SELECT 1 FROM pg_database WHERE datname = :db_name")
            create_query = sa.text(f'CREATE DATABASE "{database}"')
        else:
            raise ValueError(f"Unsupported database scheme: {scheme}")

        engine = self._create_engine(server_url.render_as_string(hide_password=False))
        deadline = time.monotonic() + wait
        while True:
            try:
                logger.debug(f"Ensuring database '{database}' exists...")
                # AUTOCOMMIT is required for PostgreSQL; it is harmless for MySQL.
                with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                    result = conn.execute(check_query, {"db_name": database})
                    if result.fetchone() is None:
                        logger.info(f"Creating database '{database}'.")
                        conn.execute(create_query)
                        logger.info(f"Database '{database}' created.")
                engine.dispose()
                return
            except Exception as e:
                if time.monotonic() >= deadline:
                    engine.dispose()
                    logger.error(f"Could not connect to database: {_first_line(e)}")
                    port = url.port or _DEFAULT_PORTS.get(url.get_backend_name())
                    raise DatabaseUnreachable(
                        f"The database at {url.host or 'localhost'}:{port} cannot be opened."
                        " Check that it is running, and that the user name and the password in"
                        " its address are right."
                    ) from e
                logger.critical(
                    "Could not connect to database. Retrying...",
                    exc_info=ctx.logger.is_debug,
                )
                time.sleep(1)

    def include_object(
        self, item: Any, name: str | None, kind: str, reflected: bool, compare_to: Any
    ) -> bool:
        """Whether Alembic compares *item* of the models with the database.

        An index for one dialect names it in its `info`. Alembic does not read `ddl_if`, and
        would miss the index in every other database.
        """
        only = None if reflected or kind != "index" else item.info.get("dialect")
        return only is None or only == self.engine.dialect.name

    def _verify_schema(self, strict: bool = False):
        logger.debug("Verifying database schema...")
        from alembic.autogenerate import compare_metadata
        from alembic.runtime.migration import MigrationContext
        from sqlalchemy import Enum as SAEnum

        dialect = self.engine.dialect.name

        def _compare_type(*args):
            # SQLite has no native enum type — enums are stored as VARCHAR
            metadata_type = args[4]
            if dialect == "sqlite" and isinstance(metadata_type, SAEnum):
                return False
            return None

        with self.engine.connect() as conn:
            mc = MigrationContext.configure(
                conn,
                opts={
                    "compare_type": _compare_type,
                    "include_object": self.include_object,
                },
            )

            drift = list(compare_metadata(mc, SQLModel.metadata))
            if drift:
                logger.warning(f"Detected {len(drift)} schema drift(s) against models:")
                for op in drift:
                    logger.warning(f"  - {self._format_drift(op)}")
                # In production (startup), drift is non-fatal: the migration ran,
                # and benign SQLite reflection differences must not block the app.
                # Drift is caught in CI via `lncrawl dev migrate verify` (strict).
                if strict:
                    raise ValueError("Database schema is not valid.")
                logger.warning(
                    "Continuing despite schema drift. Run 'lncrawl dev migrate verify' to inspect."
                )
            else:
                logger.info("Database schema is valid.")

    @staticmethod
    def _format_drift(op: Any) -> str:
        # alembic groups index/fk diffs inside a single-element list
        if isinstance(op, list):
            return ", ".join(DB._format_drift(x) for x in op)
        if not isinstance(op, tuple) or len(op) < 2:
            return repr(op)

        name, payload = op[0], op[1]
        if name in ("add_table", "remove_table"):
            return f"{name}: {getattr(payload, 'name', payload)}"
        if name in ("add_column", "remove_column") and len(op) >= 4:
            col = op[3]
            return f"{name}: {op[2]}.{col.name} ({col.type})"
        if name.startswith("modify_") and len(op) >= 7:
            _, _schema, table, column, _kwargs, old, new = op[:7]
            return f"{name}: {table}.{column}: {old!r} -> {new!r}"
        if name in ("add_index", "remove_index", "add_fk", "remove_fk"):
            return f"{name}: {getattr(payload, 'name', payload)}"
        return repr(op)
