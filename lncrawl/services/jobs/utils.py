from collections.abc import Mapping

from sqlmodel import case, col, select

from ...dao import Job


def select_load(running: Mapping[str, int]):
    """Each unfinished job under the given root jobs, with the number its root was given.

    WITH RECURSIVE request_load(id, load) AS (
        SELECT jobs.id, CASE WHEN jobs.id = %(root)s THEN %(count)s END FROM jobs
            WHERE jobs.id IN (%(roots)s)
        UNION ALL
        SELECT jobs.id, request_load.load FROM jobs
            JOIN request_load ON jobs.parent_job_id = request_load.id
            WHERE jobs.is_done IS false
    )
    """
    load = case(*((col(Job.id) == root, count) for root, count in running.items()), else_=0)
    cte = (
        select(col(Job.id).label("id"), load.label("load"))
        .where(col(Job.id).in_(list(running)))
        .cte("request_load", recursive=True)
    )
    return cte.union_all(
        select(col(Job.id).label("id"), cte.c.load)
        .join(cte, col(Job.parent_job_id) == cte.c.id)
        .where(col(Job.is_done).is_(False))
    )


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
    par = select(col(anchor).label("id")).where(Job.id == job_id).cte("ancestors", recursive=True)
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
    des = select(col(Job.id).label("id")).where(Job.id == job_id).cte("descendants", recursive=True)
    des = des.union_all(
        select(col(Job.id).label("id")).join(des, col(Job.parent_job_id) == des.c.id)
    )
    stmt = select(des.c.id)
    if not inclusive:
        stmt = stmt.where(des.c.id != job_id)
    return stmt
