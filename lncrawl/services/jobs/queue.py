from collections.abc import Iterable

from sqlalchemy.orm import aliased
import sqlmodel as sq

from ...context import ctx
from ...dao import Job, JobPriority, JobStatus, JobType

# Those that wait in the queue while their source is paused. The others have somebody waiting for
# the answer, or are one of hundreds in a search, so they fail with the reason instead.
_PATIENT_JOB_TYPES = frozenset({JobType.FULL_NOVEL, JobType.FETCH_MISSING, JobType.FETCH_LATEST})

# These too, but only as a part of another job.
_PATIENT_PART_TYPES = frozenset({JobType.CHAPTER, JobType.IMAGE})


class JobQueue:
    """Which job runs next."""

    def _pending(
        self,
        artifact: bool,
        *,
        held_ids: Iterable[str] = (),
        busy_users: Iterable[str] = (),
        busy_domains: Iterable[str] = (),
        paused_domains: Iterable[str] = (),
    ) -> Job | None:
        """The job to run next, or None.

        The highest priority goes first. Of the low one, a user with nothing running goes before
        *busy_users*. Then the oldest, so that long requests finish one after the other and not
        all late. Of *paused_domains* only a job that cannot wait is taken, to be refused.

        Every runner waits for this query, so it has to stay fast with thousands of open jobs
        among many more that are finished.
        """
        dependency = aliased(Job)
        dependency_is_done = (
            sq.exists(1)
            .where(sq.col(dependency.id) == Job.depends_on)
            .where(sq.col(dependency.is_done).is_(True))
        )

        # A running job that nobody holds was interrupted by a restart. Its own step is still
        # to do as long as everything counted so far came from its children.
        child = aliased(Job)
        done_job_counter = sq.func.sum(
            sq.case(
                (sq.col(child.is_done).is_(True), child.total),
                else_=child.done,
            )
        )
        settled_by_children = (
            sq.select(sq.func.coalesce(done_job_counter, 0))
            .where(child.parent_job_id == Job.id)
            .correlate(Job)
            .scalar_subquery()
        )
        is_interrupted = sq.and_(
            Job.status == JobStatus.RUNNING,
            sq.col(Job.done) <= settled_by_children,
        )
        must_wait = sq.and_(
            Job.priority == JobPriority.LOW,
            sq.col(Job.user_id).in_(list(busy_users)),
        )

        stmt = (
            sq.select(Job)
            .where(
                sq.col(Job.is_done).is_(False),
                (Job.type == JobType.ARTIFACT) if artifact else (Job.type != JobType.ARTIFACT),
                sq.col(Job.id).not_in(list(held_ids)),
                sq.or_(
                    sq.col(Job.domain).is_(None),
                    sq.col(Job.domain).not_in(list(busy_domains)),
                ),
                sq.or_(Job.status == JobStatus.PENDING, is_interrupted),
                sq.or_(sq.col(Job.depends_on).is_(None), dependency_is_done),
            )
            .order_by(
                sq.desc(Job.priority),
                sq.case((must_wait, 1), else_=0),
                sq.asc(Job.updated_at),
            )
            .limit(1)
        )
        paused = list(paused_domains)
        if paused:
            is_patient = sq.or_(
                sq.col(Job.type).in_(_PATIENT_JOB_TYPES),
                sq.and_(
                    sq.col(Job.type).in_(_PATIENT_PART_TYPES),
                    sq.col(Job.parent_job_id).is_not(None),
                ),
            )
            stmt = stmt.where(
                sq.or_(
                    sq.col(Job.domain).is_(None),
                    sq.col(Job.domain).not_in(paused),
                    sq.not_(is_patient),
                )
            )
        with ctx.db.session() as sess:
            return sess.exec(stmt).first()

    @staticmethod
    def can_wait(job: Job) -> bool:
        """Whether the job stays in the queue while its source is paused, as `_pending` sees it."""
        return job.type in _PATIENT_JOB_TYPES or (
            job.type in _PATIENT_PART_TYPES and job.parent_job_id is not None
        )
