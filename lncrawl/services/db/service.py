"""The database, and what makes it ready at a start.

A new one is made from the models. One that exists is brought up to date: an SQLite file by
`sqlite.py`, which runs no script, and that of a server by the scripts of Alembic (`revisions.py`).
The `db-migration` skill has the rules that follow from this.
"""

from contextlib import suppress
from functools import cached_property
import logging
from pathlib import Path
import sys
import time

from sqlalchemy.engine import URL, Engine
import sqlmodel as sa

from ...context import ctx
from ...dao import SQLModel
from ...exceptions import DatabaseProblem
from ...utils.error_tools import first_line
from .connection import create_database, open_engine, read_url
from .revisions import Revisions
from .sqlite import mark_updated, update_sqlite

logger = logging.getLogger(__name__)


class DB:
    def __init__(self) -> None:
        self.revisions = Revisions()

    @property
    def url(self) -> URL:
        return read_url(ctx.config.db.url)

    @cached_property
    def engine(self) -> Engine:
        return open_engine(self.url)

    def close(self) -> None:
        if "engine" in self.__dict__:
            self.engine.dispose()
            del self.engine

    def ping(self) -> None:
        """Raises when the database does not answer."""
        with self.engine.connect() as conn:
            conn.execute(sa.text("SELECT 1"))

    def session(self) -> sa.Session:
        return sa.Session(self.engine, expire_on_commit=False)

    def bootstrap(self) -> None:
        """Make the database ready for the models.

        Raises `DatabaseProblem` with the reason when that cannot be done. The database is not
        deleted or started anew then.
        """
        try:
            self._prepare()
        except DatabaseProblem as e:
            if e.__cause__:
                _log_failure(e.__cause__)
            raise
        except Exception as e:
            _log_failure(e)
            raise DatabaseProblem(self._reason(e)) from e

    def create_missing(self) -> None:
        """Create the database on its server if it is not there."""
        create_database(self.url)

    def _prepare(self) -> None:
        began = time.monotonic()
        logger.info(f"Database: '{self.url}'")
        is_sqlite = self.engine.dialect.name == "sqlite"
        if is_sqlite or not self.revisions.is_current():
            self.create_missing()
            if not self._has_tables():
                self._create_tables()
            elif is_sqlite:
                update_sqlite(self.engine)
            else:
                self.revisions.upgrade()
        logger.info(f"Bootstrap complete in {time.monotonic() - began:0.3} seconds")

    def _has_tables(self) -> bool:
        with self.engine.connect() as conn:
            return bool(sa.inspect(conn).get_table_names())

    def _create_tables(self) -> None:
        """Build the current schema directly from the models, without the scripts."""
        dialect = self.engine.dialect.name
        if dialect == "mysql":
            # Whoever made the database may have left it at one that has no Chinese, for example
            with self.engine.begin() as conn:
                conn.exec_driver_sql(
                    "ALTER DATABASE CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
        SQLModel.metadata.create_all(self.engine)
        self.revisions.stamp_latest()
        if dialect == "sqlite":
            mark_updated(self.engine)
        logger.info("Database initialized from models.")

    def _reason(self, error: Exception) -> str:
        """What to tell of an error that has no words of its own, such as a damaged file."""
        what = "The database"
        with suppress(Exception):  # its address may be what is wrong
            if self.url.get_backend_name() == "sqlite":
                what = f"The database file '{Path(str(self.url.database))}'"
        return f"{what} cannot be used: {first_line(error).rstrip('.')}."


def _log_failure(error: BaseException) -> None:
    """Log all of *error*. In a terminal that takes `-l`, or its reason would be lost in it."""
    what = "Could not prepare the database"
    if ctx.logger.is_warn or not sys.stderr.isatty():
        logger.error(f"{what}.", exc_info=error)
    else:
        logger.error(f"{what}: {first_line(error)} (-l shows more)")
