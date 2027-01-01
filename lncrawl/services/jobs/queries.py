"""The queries that pick jobs: by what they are, and by where they stand under a request.

The recursive ones keep their `WITH` inside (`nesting`), so that an update with one starts with
`UPDATE`. Python opens a transaction on SQLite only for that, and what starts with `WITH` is
committed by itself.
"""

from collections.abc import Iterable
from typing import Any

from sqlalchemy.orm import aliased
import sqlmodel as sq

from ...dao import Job, JobPriority, JobStatus, JobType
from ...utils.time_utils import current_timestamp


def matching(
    *,
    parent_id: str | None = None,
    user_id: str | None = None,
    domain: str | None = None,
    job_type: JobType | None = None,
    priority: JobPriority | None = None,
    status: JobStatus | None = None,
    is_done: bool | None = None,
) -> list[Any]:
    """Conditions for the steps of *parent_id*, or for the requests when it is None.

    Any other None matches everything.
    """
    wanted = [
        (Job.user_id, user_id),
        (Job.domain, domain),
        (Job.type, job_type),
        (Job.priority, priority),
        (Job.status, status),
        (Job.is_done, is_done),
    ]
    return [
        sq.col(Job.parent_job_id) == parent_id,
        *(column == value for column, value in wanted if value is not None),
    ]


def select_full_users(limit: int, uncounted: Iterable[JobType]):
    """The users with *limit* or more requests running, those of the types *uncounted* aside."""
    running = aliased(Job)
    return (
        sq.select(running.user_id)
        .where(
            running.status == JobStatus.RUNNING,
            sq.col(running.parent_job_id).is_(None),
            sq.col(running.is_done).is_(False),
            sq.col(running.type).not_in(uncounted),
        )
        .group_by(sq.col(running.user_id))
        .having(sq.func.count() >= limit)
    )


def failed_lately(hours: int) -> list[Any]:
    """Conditions for what failed in the last *hours* and was not tried again since."""
    return [
        Job.status == JobStatus.FAILED,
        sq.col(Job.finished_at) > current_timestamp() - hours * 3600 * 1000,
        Job.extra["retried_as"].as_string().is_(None),
    ]


def select_ancestors(job_id: str, inclusive: bool = False, only_open: bool = False):
    """The ids of the jobs above a job, up to its request. *inclusive* adds the job itself.

    With *only_open* there are none when the job is settled.
    """
    first = Job.id if inclusive else Job.parent_job_id
    conditions: list[Any] = [Job.id == job_id]
    if only_open:
        conditions.append(sq.col(Job.is_done).is_(False))
    above = (
        sq.select(sq.col(first).label("id"))
        .where(*conditions)
        .cte("ancestors", recursive=True, nesting=True)
    )
    above = above.union_all(
        sq.select(sq.col(Job.parent_job_id))
        .join(above, sq.col(Job.id) == above.c.id)
        .where(sq.col(Job.parent_job_id).is_not(None))
    )
    return sq.select(above.c.id)


def select_descendants(job_id: str, inclusive: bool = False):
    """The ids of all jobs under a job. *inclusive* adds the job itself."""
    first = Job.id if inclusive else Job.parent_job_id
    under = (
        sq.select(sq.col(Job.id).label("id"))
        .where(first == job_id)
        .cte("descendants", recursive=True, nesting=True)
    )
    under = under.union_all(
        sq.select(sq.col(Job.id)).join(under, sq.col(Job.parent_job_id) == under.c.id)
    )
    return sq.select(under.c.id)


def ids_to_write(sess: sq.Session, query: Any) -> Any:
    """The ids that *query* finds, to name the jobs in an update or a delete.

    They stay a subquery, but for MySQL, where they are read first. It refuses one on the table
    that it writes to, and MariaDB locks each row of the table for it.
    """
    if sess.get_bind().dialect.name == "mysql":
        return sess.exec(query).all()
    return query.correlate(None)


def select_unnamed():
    """The id of every open job that has no `request_id` from an older version, and what it is."""
    above = (
        sq.select(
            sq.col(Job.id).label("id"),
            sq.col(Job.id).label("request_id"),
            sq.col(Job.parent_job_id).label("parent_id"),
        )
        .where(
            sq.col(Job.is_done).is_(False),
            sq.col(Job.request_id).is_(None),
        )
        .cte("above", recursive=True)
    )
    above = above.union_all(
        sq.select(above.c.id, Job.id, Job.parent_job_id).join(
            above, sq.col(Job.id) == above.c.parent_id
        )
    )
    return sq.select(above.c.id, above.c.request_id).where(above.c.parent_id.is_(None))


def select_orphans():
    """The ids of the steps that are still open under a request that ended."""
    step, request = aliased(Job), aliased(Job)
    return (
        sq.select(step.id)
        .join(request, sq.col(request.id) == step.request_id)
        .where(
            sq.col(step.is_done).is_(False),
            sq.col(request.is_done).is_(True),
        )
    )
