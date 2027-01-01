"""How to reach the database: its address, its engine, and a new one on a server."""

import logging
import sys
import time
from typing import Any, NamedTuple

from sqlalchemy import event
from sqlalchemy.engine import URL, Engine, make_url
import sqlmodel as sa

from ...context import ctx
from ...exceptions import DatabaseUnreachable
from ...utils.error_tools import first_line
from ...utils.sockets import localhost_address

logger = logging.getLogger(__name__)


class _Server(NamedTuple):
    port: int
    database: str
    """One that is always there, to connect to while that of the app is missing."""
    find: str
    create: str


_SERVERS = {
    "postgresql": _Server(
        port=5432,
        database="postgres",
        find="SELECT 1 FROM pg_database WHERE datname = :name",
        create='CREATE DATABASE "{}"',
    ),
    "mysql": _Server(
        port=3306,
        # Not `None`, which `URL.set` reads as "leave it"
        database="",
        find="SELECT 1 FROM information_schema.schemata WHERE schema_name = :name",
        create="CREATE DATABASE `{}`",
    ),
}


def read_url(address: str) -> URL:
    """The address of a database. MariaDB is a MySQL here, with the driver of the app."""
    url = make_url(address)
    if url.get_backend_name() in ("mysql", "mariadb"):
        return url.set(drivername="mysql+pymysql")
    return url


def open_engine(url: URL) -> Engine:
    backend = url.get_backend_name()
    options: dict[str, Any] = {
        "echo": ctx.logger.is_debug,
        "pool_size": ctx.config.db.pool_size,
        "max_overflow": ctx.config.db.pool_size * 3,
        "pool_timeout": ctx.config.db.pool_timeout,
        "pool_recycle": ctx.config.db.pool_recycle,
        "pool_pre_ping": True,
    }
    if backend in _SERVERS:
        options["connect_args"] = {"connect_timeout": ctx.config.db.connect_timeout}
    if backend == "mysql":
        # As PostgreSQL does. The default also locks what a subquery reads and the gaps between
        # rows, so jobs that end at the same time would stop each other with a deadlock.
        options["isolation_level"] = "READ COMMITTED"

    engine = sa.create_engine(_reachable(url), **options)
    if ctx.logger.is_debug:
        engine.logger = logger
    if backend == "sqlite":
        event.listen(engine, "connect", _keep_links)
    return engine


def create_database(url: URL, wait: float = 10.0) -> None:
    """Create the database on its server if it is missing. SQLite makes its file by itself.

    A server that is still starting has *wait* seconds to answer. They are not counted in tries,
    as a try takes anything from no time to the whole `connect_timeout`.
    """
    if url.get_backend_name() == "sqlite":
        return
    server = _SERVERS.get(url.get_backend_name())
    if not server:
        raise ValueError(f"Unsupported database scheme: {url.drivername}")
    if not url.database:
        raise ValueError("No database name found in the URL")

    engine = open_engine(url.set(database=server.database))
    deadline = time.monotonic() + wait
    try:
        while True:
            try:
                return _create_missing(engine, server, url.database)
            except Exception as e:
                if time.monotonic() >= deadline:
                    logger.error(f"Could not connect to database: {first_line(e)}")
                    raise DatabaseUnreachable(
                        f"The database at {url.host or 'localhost'}:{url.port or server.port}"
                        " cannot be opened. Check that it is running, and that the user name and"
                        " the password in its address are right."
                    ) from None
                logger.critical(
                    "Could not connect to database. Retrying...",
                    exc_info=ctx.logger.is_debug,
                )
                time.sleep(1)
    finally:
        engine.dispose()


def _create_missing(engine: Engine, server: _Server, name: str) -> None:
    # PostgreSQL creates no database inside a transaction
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        if conn.execute(sa.text(server.find), {"name": name}).first() is None:
            logger.info(f"Creating database '{name}'.")
            conn.execute(sa.text(server.create.format(name)))
            logger.info(f"Database '{name}' created.")


def _reachable(url: URL) -> URL:
    """The address of a database on `localhost` with the name already resolved."""
    server = _SERVERS.get(url.get_backend_name())
    if sys.platform != "win32" or url.host != "localhost" or not server:
        return url
    address = localhost_address(url.port or server.port)
    return url.set(host=address) if address else url


def _keep_links(connection: Any, _record: Any) -> None:
    """Make SQLite follow the links between the tables, which it does not on a new connection.

    Without it a deleted novel leaves its chapters behind, and a deleted user their libraries.
    """
    connection.execute("PRAGMA foreign_keys=ON")
