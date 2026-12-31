"""The cleanup of old records and stray folders. It runs only when an administrator starts it (`ctx.storage.scrub`)."""

from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any

import sqlmodel as sq

from ..context import ctx
from ..dao import Job, JobStatus, User, UserActivity, UserToken
from ..utils.time_utils import current_timestamp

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


def _old_requests() -> list[Any]:
    return [
        sq.col(Job.parent_job_id).is_(None),
        sq.col(Job.status) != JobStatus.PENDING,
        sq.col(Job.updated_at) < current_timestamp() - 90 * _day,
    ]


def _old_steps() -> list[Any]:
    return [
        sq.col(Job.parent_job_id).is_not(None),
        sq.col(Job.updated_at) < current_timestamp() - 15 * _day,
    ]


def _stuck_requests() -> list[Any]:
    return [
        sq.col(Job.parent_job_id).is_(None),
        sq.col(Job.status) == JobStatus.RUNNING,
        sq.col(Job.updated_at) < current_timestamp() - 16 * _hour,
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


# ------------------------------------------------------------
# The tasks that take more than one statement
# ------------------------------------------------------------


def _delete_requests() -> int:
    job_ids = _ids(Job, _old_requests())
    for job_id in job_ids:
        ctx.jobs.delete(job_id)
    return len(job_ids)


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
            # Such as one who wrote an announcement, which the database does not let go
            logger.warning(f"Could not delete the account {user_id}", exc_info=True)
    return deleted


TASKS = [
    CleanupTask(
        key="folders",
        title="Folders with no novel",
        description="Folders on the disk that no novel uses, such as those left behind by "
        "deleted novels, with all files in them.",
        count=lambda: len(ctx.storage.stray_folders()),
        run=lambda: ctx.storage.delete_stray_folders(),
    ),
    CleanupTask(
        key="requests",
        title="Old requests",
        description="Requests with no change for 90 days, unless they still wait to start. "
        "The e-book files they made are kept.",
        count=lambda: _count(Job, _old_requests()),
        run=_delete_requests,
    ),
    CleanupTask(
        key="steps",
        title="Old steps of requests",
        description="The jobs inside a request, with no change for 15 days. "
        "The request itself stays.",
        count=lambda: _count(Job, _old_steps()),
        run=lambda: _delete(Job, _old_steps()),
    ),
    CleanupTask(
        key="stuck",
        title="Stuck requests",
        description="Requests that run with no progress for 16 hours. "
        "They are canceled, not deleted.",
        count=lambda: _count(Job, _stuck_requests()),
        run=_cancel_requests,
    ),
    CleanupTask(
        key="activity",
        title="Old activity",
        description="Visits of users older than 90 days. The activity pages no longer count them.",
        count=lambda: _count(UserActivity, _old_visits()),
        run=lambda: _delete(UserActivity, _old_visits()),
    ),
    CleanupTask(
        key="history",
        title="Oldest reading history",
        description="The novels read longest ago, where the server keeps more than "
        "2.5 million of them for all users.",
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
        description="Accounts that their user deleted or an administrator deactivated, "
        "with no change for 30 days. They cannot be recovered after this.",
        count=lambda: _count(User, _deactivated_accounts()),
        run=_delete_accounts,
    ),
]
