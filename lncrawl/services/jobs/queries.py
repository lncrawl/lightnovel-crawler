"""The queries that pick jobs: by what they are, and by where they stand under a request.

The recursive ones keep their `WITH` inside (`nesting`), so that an update with one starts with
`UPDATE`. Python opens a transaction on SQLite only for that, and what starts with `WITH` is
committed by itself.
"""

from typing import Any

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


def failed_lately(hours: int) -> list[Any]:
    """Conditions for what failed in the last *hours* and was not tried again since."""
    return [
        Job.status == JobStatus.FAILED,
        sq.col(Job.finished_at) > current_timestamp() - hours * 3600 * 1000,
        Job.extra["retried_as"].as_string().is_(None),
    ]


def select_ancestors(job_id: str, inclusive: bool = False):
    """The ids of the jobs above a job, up to its request. *inclusive* adds the job itself."""
    first = Job.id if inclusive else Job.parent_job_id
    above = (
        sq.select(sq.col(first).label("id"))
        .where(Job.id == job_id)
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
