"""The cleanup of old records and stray folders. It runs only when an administrator starts it (`ctx.storage.scrub`)."""

from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any

from sqlalchemy.orm import aliased
import sqlmodel as sq

from ...context import ctx
from ...dao import Job, JobStatus, SQLModel, User, UserActivity, UserToken
from ...utils.time_utils import current_timestamp
from ..jobs.queries import ids_to_write

logger = logging.getLogger(__name__)
_hour = 3600 * 1000
_day = 24 * _hour


@dataclass(frozen=True)
class CleanupTask:
    """One thing the cleanup does. What it matches is told by `count` and taken by `run`."""

    key: str
    title: str
    description: str
    count: Callable[[], int]
    run: Callable[[], int]


def _count(table: type[sq.SQLModel], conditions: list[Any]) -> int:
    with ctx.db.session() as sess:
        return sess.exec(sq.select(sq.func.count()).select_from(table).where(*conditions)).one()


def _delete(table: type[sq.SQLModel], conditions: list[Any]) -> int:
    with ctx.db.session() as sess:
        result = sess.exec(sq.delete(table).where(*conditions))
        sess.commit()
        return result.rowcount


def _ids(table: type[Job] | type[User], conditions: list[Any]) -> list[str]:
    with ctx.db.session() as sess:
        return list(sess.exec(sq.select(table.id).where(*conditions)).all())


# ------------------------------------------------------------
# What each task matches
# ------------------------------------------------------------


def _finished_before(days: int) -> list[Any]:
    # Not `updated_at`, which stays at the time when the job was made
    finished_at = sq.func.coalesce(Job.finished_at, Job.updated_at)
    return [sq.col(Job.is_done).is_(True), finished_at < current_timestamp() - days * _day]


def _old_requests() -> list[Any]:
    return [sq.col(Job.parent_job_id).is_(None), *_finished_before(90)]


def _old_steps() -> list[Any]:
    parent = aliased(Job)
    finished = sq.select(parent.id).where(sq.col(parent.is_done).is_(True))
    return [sq.col(Job.parent_job_id).in_(finished), *_finished_before(15)]


def _stuck_requests() -> list[Any]:
    since = current_timestamp() - 16 * _hour
    job = aliased(Job)
    going_on = sq.select(job.request_id).where(
        sq.col(job.request_id).is_not(None),
        sq.or_(
            sq.col(job.started_at) >= since,
            sq.col(job.finished_at) >= since,
            sq.col(job.status) == JobStatus.PENDING,  # it only waits for its turn
        ),
    )
    return [
        sq.col(Job.parent_job_id).is_(None),
        sq.col(Job.status) == JobStatus.RUNNING,
        sq.col(Job.updated_at) < since,
        sq.col(Job.id).not_in(going_on),
    ]


def _old_visits() -> list[Any]:
    return [sq.col(UserActivity.updated_at) < current_timestamp() - 90 * _day]


def _expired_invitations() -> list[Any]:
    return [sq.col(UserToken.expires_at) < current_timestamp()]


def _deactivated_accounts() -> list[Any]:
    return [
        sq.col(User.is_active).is_not(True),
        sq.col(User.updated_at) < current_timestamp() - 30 * _day,
    ]


def _broken_links(table: Any) -> tuple[list[Any], dict[str, Any]]:
    """What matches the rows of *table* that point at a row that is gone.

    First of the links that take their row along, then by column of those that are only cleared.
    """
    delete: list[Any] = []
    clear: dict[str, Any] = {}
    for link in table.foreign_keys:
        column = link.parent
        there = sq.select(link.column.table.alias().c[link.column.name])
        broken = sq.and_(column.is_not(None), column.not_in(there))
        if link.ondelete == "CASCADE":
            delete.append(broken)
        else:
            clear[column.name] = broken
    return delete, clear


# ------------------------------------------------------------
# The tasks that take more than one statement
# ------------------------------------------------------------


def _count_leftovers() -> int:
    total = 0
    with ctx.db.session() as sess:
        for table in SQLModel.metadata.sorted_tables:
            delete, clear = _broken_links(table)
            broken = sq.or_(sq.false(), *delete, *clear.values())
            total += sess.exec(sq.select(sq.func.count()).select_from(table).where(broken)).one()
    return total


def _delete_leftovers() -> int:
    # Counted before, as a row that is deleted takes along what belongs to it
    total = _count_leftovers()
    with ctx.db.session() as sess:
        for table in SQLModel.metadata.sorted_tables:
            delete, clear = _broken_links(table)
            if delete:
                sess.exec(sq.delete(table).where(sq.or_(*delete)))
            for column, broken in clear.items():
                sess.exec(sq.update(table).where(broken).values({column: None}))
        sess.commit()
    return total


def _delete_requests() -> int:
    job_ids = _ids(Job, _old_requests())
    for job_id in job_ids:
        ctx.jobs.delete(job_id)
    return len(job_ids)


def _delete_steps() -> int:
    steps = sq.select(Job.id).where(*_old_steps())
    ctx.jobs.let_go(steps)
    with ctx.db.session() as sess:
        result = sess.exec(sq.delete(Job).where(sq.col(Job.id).in_(ids_to_write(sess, steps))))
        sess.commit()
        return result.rowcount


def _cancel_requests() -> int:
    job_ids = _ids(Job, _stuck_requests())
    for job_id in job_ids:
        ctx.jobs.cancel(job_id)
        ctx.scheduler.stop_job(job_id)
    return len(job_ids)


def _delete_accounts() -> int:
    deleted = 0
    for user_id in _ids(User, _deactivated_accounts()):
        try:
            ctx.users.remove(user_id)
            deleted += 1
        except Exception:
            # The next ones can still be deleted
            logger.warning(f"Could not delete the account {user_id}", exc_info=True)
    return deleted


TASKS = [
    CleanupTask(
        key="folders",
        title="Folders with no novel",
        description="Folders that no novel uses, such as those of deleted novels, with all files.",
        count=lambda: len(ctx.storage.stray_folders()),
        run=lambda: ctx.storage.delete_stray_folders(),
    ),
    CleanupTask(
        key="requests",
        title="Old requests",
        description="Requests that ended over 90 days ago. Their e-books are kept.",
        count=lambda: _count(Job, _old_requests()),
        run=_delete_requests,
    ),
    CleanupTask(
        key="steps",
        title="Old steps of requests",
        description="Jobs inside requests that ended over 15 days ago. The requests stay.",
        count=lambda: _count(Job, _old_steps()),
        run=_delete_steps,
    ),
    CleanupTask(
        key="stuck",
        title="Stuck requests",
        description="Requests with no progress for 16 hours. They are canceled, not deleted.",
        count=lambda: _count(Job, _stuck_requests()),
        run=_cancel_requests,
    ),
    CleanupTask(
        key="activity",
        title="Old activity",
        description="Visits older than 90 days. The activity pages no longer count them.",
        count=lambda: _count(UserActivity, _old_visits()),
        run=lambda: _delete(UserActivity, _old_visits()),
    ),
    CleanupTask(
        key="history",
        title="Oldest reading history",
        description="The novels read longest ago, beyond 2.5 million for all users.",
        count=lambda: ctx.history.over_total(),
        run=lambda: ctx.history.prune_total(),
    ),
    CleanupTask(
        key="invitations",
        title="Expired invitations",
        description="Invitation links that no longer work.",
        count=lambda: _count(UserToken, _expired_invitations()),
        run=lambda: _delete(UserToken, _expired_invitations()),
    ),
    CleanupTask(
        key="accounts",
        title="Deactivated accounts",
        description="Accounts deleted or deactivated over 30 days ago. This cannot be undone.",
        count=lambda: _count(User, _deactivated_accounts()),
        run=_delete_accounts,
    ),
]

_LEFTOVERS = CleanupTask(
    key="leftovers",
    title="Leftover records",
    description="Records that an older version kept after their novel or user was deleted.",
    count=_count_leftovers,
    run=_delete_leftovers,
)


def cleanup_tasks() -> list[CleanupTask]:
    """What can be cleaned up here. Only SQLite ever left records behind."""
    return [*TASKS, _LEFTOVERS] if ctx.db.engine.dialect.name == "sqlite" else TASKS
