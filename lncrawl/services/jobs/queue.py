from collections.abc import Iterable
from typing import Any

from sqlalchemy.orm import aliased
import sqlmodel as sq

from ...context import ctx
from ...dao import Job, JobStatus, JobType
from .progress import JobProgress
from .queries import select_full_users, select_orphans, select_unnamed

# What the reader asks for when a chapter is opened that is not there yet. These do not wait for others
# of their user, and do not count for them, as somebody looks at the page until they end.
READING_JOB_TYPES = frozenset({JobType.CHAPTER, JobType.CHAPTER_TRANSLATION})

# Those that wait in the queue while their source is paused. The others have somebody waiting for
# the answer, or are one of hundreds in a search, so they fail with the reason instead.
_PATIENT_JOB_TYPES = frozenset({JobType.FULL_NOVEL, JobType.FETCH_MISSING, JobType.FETCH_LATEST})

# These too, but only as a part of another job.
_PATIENT_PART_TYPES = frozenset({JobType.CHAPTER, JobType.IMAGE})


class JobQueue(JobProgress):
    """Which job runs next. A job is in the queue as long as it is pending."""

    def claim(
        self,
        artifact: bool,
        *,
        busy_users: Iterable[str] = (),
        blocked_domains: Iterable[str] = (),
    ) -> Job | None:
        """Take the next job out of the queue and mark it running, or return None.

        First the request is chosen: the highest priority, then a user who is not one of
        *busy_users*, then the fewest steps left. So a new one starts at once, and many long ones do
        not all finish late. A request waits while its user has as many running as its priority
        allows. Then its oldest step is next, or the request itself when it has not started.

        The job is returned as it was in the queue. If it has a `started_at`, it was interrupted.
        """
        request, dependency = aliased(Job), aliased(Job)
        can_start = [
            sq.col(Job.is_done).is_(False),
            Job.status == JobStatus.PENDING,
            (Job.type == JobType.ARTIFACT) if artifact else (Job.type != JobType.ARTIFACT),
            sq.or_(
                sq.col(Job.domain).is_(None),
                sq.col(Job.domain).not_in(list(blocked_domains)),
            ),
            sq.or_(
                sq.col(Job.depends_on).is_(None),
                sq.exists(1)
                .where(sq.col(dependency.id) == Job.depends_on)
                .where(sq.col(dependency.is_done).is_(True)),
            ),
        ]
        # Not EXISTS, which PostgreSQL answers by reading every job that waits
        first_step = (
            sq.select(Job.id)
            .where(Job.request_id == request.id, *can_start)
            .limit(1)
            .correlate(request)
            .scalar_subquery()
        )
        next_request = (
            sq.select(request.id)
            .where(
                sq.col(request.parent_job_id).is_(None),
                sq.col(request.is_done).is_(False),
                sq.or_(
                    request.status == JobStatus.RUNNING,
                    sq.col(request.type).in_(READING_JOB_TYPES),
                    sq.and_(*self._users_have_room(request)),
                ),
                first_step.is_not(None),
            )
            .order_by(
                sq.desc(request.priority),
                sq.col(request.user_id).in_(list(busy_users)),
                sq.col(request.total) - request.done,
                sq.asc(request.created_at),
            )
            .limit(1)
        )
        with ctx.db.session() as sess:
            while request_id := sess.exec(next_request).first():
                job = sess.exec(
                    sq.select(Job)
                    .where(Job.request_id == request_id, *can_start)
                    .order_by(sq.asc(Job.updated_at))
                    .limit(1)
                ).first()
                if job:
                    sess.expunge(job)
                    if self._start(sess, job.id):
                        sess.commit()
                        return job
                sess.rollback()
        return None

    @staticmethod
    def _users_have_room(request: Any) -> list[Any]:
        """Conditions for a *request* whose user may have one more of them running."""
        return [
            sq.or_(
                request.priority != priority,
                sq.col(request.user_id).not_in(
                    select_full_users(limit, READING_JOB_TYPES),
                ),
            )
            for priority, limit in ctx.tier.max_running_jobs.items()
        ]

    def put_back(self, job_ids: Iterable[str]) -> None:
        """Let jobs wait again whose own step was interrupted. One that ended stays as it is."""
        with ctx.db.session() as sess:
            sess.exec(
                sq.update(Job)
                .where(
                    sq.col(Job.id).in_(list(job_ids)),
                    sq.col(Job.status) == JobStatus.RUNNING,
                )
                .values(status=JobStatus.PENDING)
            )
            sess.commit()

    def recover(self, held_ids: Iterable[str]) -> None:
        """Take up what a restart left behind, but for the jobs that a worker still holds.

        A step under a request that ended is canceled. A job that was interrupted waits again. Open
        jobs from an older version get their `request_id`, as `claim` does not find them without.
        One that it counted wrong has nothing left to do but never ended, and ends now: as long as
        it is open, it takes the place of a request of its user.
        """
        child, step = aliased(Job), aliased(Job)
        done_counter = sq.func.sum(
            sq.case(
                (sq.col(child.is_done).is_(True), child.total),
                else_=child.done,
            )
        )
        counted_by_children = (
            sq.select(sq.func.coalesce(done_counter, 0))
            .where(child.parent_job_id == Job.id)
            .correlate(Job)
            .scalar_subquery()
        )
        going_on = [
            Job.status == JobStatus.RUNNING,
            sq.col(Job.is_done).is_(False),
            sq.col(Job.id).not_in(list(held_ids)),
        ]
        never_ended = sq.select(Job.id).where(
            *going_on,
            sq.col(Job.done) > counted_by_children,
            ~sq.exists(1)
            .where(sq.col(step.parent_job_id) == Job.id)
            .where(sq.col(step.is_done).is_(False)),
        )
        with ctx.db.session() as sess:
            unnamed = [
                {
                    "id": id,
                    "request_id": above,
                }
                for id, above in sess.exec(select_unnamed())
            ]
            if unnamed:
                sess.exec(sq.update(Job), params=unnamed)
                sess.commit()
            self._cancel_steps(sess, select_orphans())
            sess.commit()
            while job_ids := sess.exec(never_ended).all():  # the one above may be next
                for job_id in job_ids:
                    self._end(sess, job_id)
                    sess.commit()
            interrupted = sess.exec(
                sq.select(Job.id).where(
                    *going_on,
                    sq.col(Job.done) <= counted_by_children,  # its own step is not counted
                )
            ).all()
        if interrupted:
            self.put_back(interrupted)

    # -------------------------------------------------------------------------
    #                              Paused sources
    # -------------------------------------------------------------------------
    @staticmethod
    def can_wait(job: Job) -> bool:
        """Whether a job stays in the queue while its source is paused."""
        return job.type in _PATIENT_JOB_TYPES or (
            job.type in _PATIENT_PART_TYPES and job.parent_job_id is not None
        )

    def refuse_waiting(self, domain: str) -> None:
        """Fail the jobs in the queue that cannot wait, as their source was just paused."""
        can_wait = sq.or_(
            sq.col(Job.type).in_(_PATIENT_JOB_TYPES),
            sq.and_(
                sq.col(Job.type).in_(_PATIENT_PART_TYPES),
                sq.col(Job.parent_job_id).is_not(None),
            ),
        )
        with ctx.db.session() as sess:
            job_ids = sess.exec(
                sq.select(Job.id).where(
                    Job.status == JobStatus.PENDING,
                    Job.domain == domain,
                    sq.not_(can_wait),
                )
            ).all()
            for job_id in job_ids:
                self._fail(sess, job_id, ctx.pauses.reason(domain))
                sess.commit()
        for job_id in job_ids:
            ctx.job_notifier.notify(job_id)
