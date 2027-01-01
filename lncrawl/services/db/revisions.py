"""The Alembic scripts, which bring the database of a server up to date.

Alembic is loaded only when it is needed, as every command waits for the start of the database.
"""

from functools import cached_property
import logging
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

from ...context import ctx
from ...exceptions import DatabaseProblem, DatabaseTooNew

if TYPE_CHECKING:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

logger = logging.getLogger(__name__)

_FOLDER = Path(__file__).parents[2] / "migrations"

_ID_LINE = re.compile(
    r'^(revision|down_revision)\b[^=\n]*=[ \t]*(?:"(\w+)"|None)[ \t]*$',
    re.MULTILINE,
)


class Revisions:
    @cached_property
    def config(self) -> "Config":
        from alembic.config import Config

        config = Config()
        config.set_main_option("script_location", _FOLDER.as_posix())
        config.set_main_option(
            "file_template",
            r"%%(year)d_%%(month).2d_%%(day).2d_%%(hour).2d_%%(minute).2d_%%(second).2d_%%(slug)s",
        )
        config.set_section_option("post_write_hooks", "hooks", "black")
        config.set_section_option("post_write_hooks", "black.type", "console_scripts")
        config.set_section_option("post_write_hooks", "black.entrypoint", "black")
        config.set_section_option("post_write_hooks", "black.options", "REVISION_SCRIPT_FILENAME")
        return config

    @cached_property
    def scripts(self) -> "ScriptDirectory":
        from alembic.script import ScriptDirectory

        return ScriptDirectory.from_config(self.config)

    @property
    def latest(self) -> str | None:
        """The newest revision that the app has."""
        return self.scripts.get_current_head()

    @property
    def current(self) -> str | None:
        """The revision that the database is at."""
        from alembic.runtime.migration import MigrationContext

        with ctx.db.engine.connect() as conn:
            return MigrationContext.configure(conn).get_current_revision()

    def is_current(self) -> bool:
        """Whether the database is at the newest revision already, in one query.

        The usual start of a server. It loads neither Alembic nor the scripts, and opens no second
        connection to see that the database is there. Anything but a plain yes goes the long way.
        """
        newest = self.latest_in_text()
        if not newest:
            return False
        try:
            with ctx.db.engine.connect() as conn:
                found = conn.exec_driver_sql("SELECT version_num FROM alembic_version").all()
        except Exception:
            return False
        return [row[0] for row in found] == [newest]

    def latest_in_text(self) -> str | None:
        """The newest revision as the scripts name it, read from their text.

        None when that is not plain to read: a script without an id, one that joins two others, or
        more than one end. Alembic then finds it, as `latest` does.
        """
        revisions: set[str] = set()
        parents: set[str] = set()
        for script in (_FOLDER / "versions").glob("2*.py"):
            named = dict(_ID_LINE.findall(script.read_text(encoding="utf-8")))
            if not named.get("revision") or "down_revision" not in named:
                return None
            revisions.add(named["revision"])
            parents.add(named["down_revision"])
        ends = revisions - parents
        return ends.pop() if len(ends) == 1 else None

    def stamp_latest(self) -> None:
        """Note that the database is at the newest revision, as one made from the models is."""
        from alembic import command

        command.stamp(self.config, "head")

    def upgrade(self) -> None:
        """Run the scripts that the database has not seen."""
        from alembic import command

        base = self.scripts.get_base()
        if base and not self.current:
            command.stamp(self.config, base)

        current, latest = self.current, self.latest
        if current == latest:
            return
        if current not in {script.revision for script in self.scripts.walk_revisions()}:
            # The way back is in a script that this version does not have
            logger.error(f"The database is at revision {current}, and the app at {latest}.")
            raise DatabaseTooNew(
                "The database was last used by a newer version of Lightnovel Crawler."
                " Update the app to open it."
            )
        try:
            command.upgrade(self.config, "head")
        except Exception as e:
            raise DatabaseProblem(
                "The database could not be updated for this version. Your library is still in it."
            ) from e
        logger.info("Database migrations applied.")

    def verify(self) -> None:
        """Run all scripts, and raise when the database then differs from the models."""
        from alembic import command

        command.upgrade(self.config, "head")
        command.check(self.config)
        if self.latest_in_text() != self.latest:
            raise ValueError("A start reads another newest revision from the scripts than Alembic.")

    @staticmethod
    def include_object(
        item: Any,
        name: str | None,
        kind: str,
        reflected: bool,
        compare_to: Any,
    ) -> bool:
        """Whether Alembic compares *item* of the models with the database.

        An index for one dialect names it in its `info`. Alembic does not read `ddl_if`, and would
        miss the index in every other database.
        """
        only = None if reflected or kind != "index" else item.info.get("dialect")
        return only is None or only == ctx.db.engine.dialect.name
