from alembic import context

from lncrawl.context import ctx
from lncrawl.dao import SQLModel

if context.is_offline_mode():
    raise Exception("Offline mode is not supported")

with ctx.db.engine.connect() as connection:
    if connection.dialect.name == "sqlite":
        # Batch mode drops a table to rebuild it, and with the links on that deletes the rows of
        # every table that points at it. This connection does not go back to the others.
        connection.detach()
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        # Or Alembic takes it for a transaction of someone else, and saves nothing
        connection.commit()

    context.configure(
        connection=connection,
        target_metadata=SQLModel.metadata,
        compare_type=True,
        include_object=ctx.db.revisions.include_object,
        # SQLite cannot ALTER/DROP columns in place on older versions.
        # Batch mode rebuilds the table, making migrations portable across
        # every bundled SQLite version that desktop self-hosters may have.
        render_as_batch=connection.dialect.name == "sqlite",
    )

    with context.begin_transaction():
        context.run_migrations()
