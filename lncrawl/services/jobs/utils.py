"""The jobs above and under a job, as queries.

Each keeps its `WITH` inside (`nesting`), so that an update with it starts with `UPDATE`. Python
opens a transaction on SQLite only for that, and what starts with `WITH` is committed by itself.
"""

from sqlmodel import col, select

from ...dao import Job


def select_ancestors(job_id: str, inclusive: bool = False):
    """
    WITH RECURSIVE ancestors(id) AS (
        SELECT jobs.id AS id FROM jobs
            WHERE jobs.id = %(job_id)s::VARCHAR
        UNION ALL
        SELECT jobs.parent_job_id AS id FROM jobs
            JOIN ancestors ON jobs.id = ancestors.id
    ) SELECT ancestors.id FROM ancestors
    """
    anchor = Job.id if inclusive else Job.parent_job_id
    par = select(col(anchor).label("id")).where(Job.id == job_id)
    par = par.cte("ancestors", recursive=True, nesting=True)
    par = par.union_all(
        select(col(Job.parent_job_id).label("id"))
        .join(par, col(Job.id) == par.c.id)
        .where(col(Job.parent_job_id).is_not(None))
    )
    return select(par.c.id)


def select_descendants(job_id: str, inclusive: bool = False):
    """
    WITH RECURSIVE descendants(id) AS (
        SELECT jobs.id AS id FROM jobs
            WHERE jobs.id = %(job_id)s::VARCHAR
        UNION ALL
            SELECT jobs.id AS id FROM jobs
            JOIN descendants ON jobs.parent_job_id = descendants.id
    ) SELECT descendants.id FROM descendants
    """
    des = select(col(Job.id).label("id")).where(Job.id == job_id)
    des = des.cte("descendants", recursive=True, nesting=True)
    des = des.union_all(
        select(col(Job.id).label("id")).join(des, col(Job.parent_job_id) == des.c.id)
    )
    stmt = select(des.c.id)
    if not inclusive:
        stmt = stmt.where(des.c.id != job_id)
    return stmt
