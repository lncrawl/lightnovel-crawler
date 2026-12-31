from __future__ import annotations

import builtins
from typing import Any

import sqlmodel as sq

from ...context import ctx
from ...dao import (
    Job,
    JobPriority,
    JobStatus,
    JobType,
    LanguageCode,
    User,
    UserRole,
)
from ...exceptions import ServerErrors
from ...server.models import Paginated
from ...utils.time_utils import current_timestamp
from .create import JobCreator
from .overview import JobOverview
from .queries import failed_lately, matching, select_ancestors, select_descendants
from .queue import JobQueue

# How long after a job for one chapter ended the reader gets that job rather than a new one.
_RETRY_AFTER = 5 * 60 * 1000

# Requests that one action of an administrator on many of them takes at a time.
_BULK_LIMIT = 500

# What a job notes in `extra` about how it went, and not about what to do. All after `traceback`
# is from `diagnosis_extra`.
_OUTCOME_KEYS = frozenset(
    {
        "artifact_id",
        "email_sent",
        "retried_as",
        "traceback",
        "failure_kind",
        "failure_detail",
        "failure_url",
        "status_code",
        "is_permanent",
        "remedies",
        "blocking_layer",
        "blocking_layer_name",
        "reads",
        "stance",
    }
)


class JobService(JobCreator, JobQueue, JobOverview):
    # -------------------------------------------------------------------------
    #                               GET Jobs
    # -------------------------------------------------------------------------
    def list(
        self,
        offset: int = 0,
        limit: int = 20,
        *,
        user_id: str | None = None,
        job_type: JobType | None = None,
        priority: JobPriority | None = None,
        status: JobStatus | None = None,
        is_done: bool | None = None,
        parent_job_id: str | None = None,
    ) -> Paginated[Job]:
        """The latest requests, or the steps of *parent_job_id* in the order they were made."""
        conditions = matching(
            parent_id=parent_job_id,
            user_id=user_id,
            job_type=job_type,
            priority=priority,
            status=status,
            is_done=is_done,
        )
        order = sq.desc(Job.created_at) if parent_job_id is None else sq.asc(Job.created_at)
        with ctx.db.session() as sess:
            total = sess.exec(
                sq.select(sq.func.count()).select_from(Job).where(*conditions),
            ).one()
            jobs = sess.exec(
                sq.select(Job).where(*conditions).order_by(order).offset(offset).limit(limit)
            ).all()
        return Paginated(
            total=total,
            offset=offset,
            limit=limit,
            items=list(jobs),
        )

    def get(self, job_id: str) -> Job:
        with ctx.db.session() as sess:
            job = sess.get(Job, job_id)
            if not job:
                raise ServerErrors.no_such_job
            return job

    def verify_access(self, user: User, job_id: str) -> str:
        """The id of the user who made the job, if *user* may see and change it."""
        with ctx.db.session() as sess:
            user_id = sess.exec(sq.select(Job.user_id).where(Job.id == job_id)).first()
        if not user_id:
            raise ServerErrors.no_such_job
        if user_id != user.id and user.role != UserRole.ADMIN:
            raise ServerErrors.forbidden
        return user_id

    def get_children_ids(self, parent_job_id: str) -> builtins.list[str]:
        with ctx.db.session() as sess:
            stmt = sq.select(Job.id).where(Job.parent_job_id == parent_job_id)
            return list(sess.exec(stmt).all())

    def get_children(self, parent_job_id: str) -> builtins.list[Job]:
        with ctx.db.session() as sess:
            stmt = sq.select(Job).where(Job.parent_job_id == parent_job_id)
            return list(sess.exec(stmt).all())

    def get_chapter_job(
        self,
        user_id: str,
        chapter_id: str,
        language: LanguageCode | None = None,
    ) -> Job | None:
        """The request of a user for one chapter, or for its translation to *language*.

        It is unfinished, or finished moments ago. The reader asks again until it has the text, so
        a job that just failed has to be found, or every question would start another one. An old
        one must not stand in for a new try.
        """
        conditions = matching(
            user_id=user_id,
            job_type=JobType.CHAPTER_TRANSLATION if language else JobType.CHAPTER,
        )
        conditions.append(Job.extra["chapter_id"].as_string() == chapter_id)
        if language:
            conditions.append(Job.extra["language"].as_string() == language)
        is_current = sq.or_(
            sq.col(Job.is_done).is_(False),
            sq.col(Job.finished_at) > current_timestamp() - _RETRY_AFTER,
        )
        with ctx.db.session() as sess:
            return sess.exec(
                sq.select(Job)
                .where(*conditions, is_current)
                .order_by(sq.desc(Job.created_at))
                .limit(1)
            ).first()

    def get_ancestor_ids(self, job_id: str) -> builtins.list[str]:
        """The job itself, and every job above it."""
        with ctx.db.session() as sess:
            return list(sess.exec(select_ancestors(job_id, inclusive=True)).all())

    def get_root(self, job_id: str) -> Job | None:
        """The request that the job is a step of, or None when it is a request itself."""
        with ctx.db.session() as sess:
            return sess.exec(
                sq.select(Job).where(
                    sq.col(Job.parent_job_id).is_(None),
                    sq.col(Job.id).in_(select_ancestors(job_id)),
                )
            ).first()

    def _oldest_ids(self, **wanted: Any) -> builtins.list[str]:
        """The oldest requests that match, at most `_BULK_LIMIT`. Takes what `_matching` does."""
        with ctx.db.session() as sess:
            return list(
                sess.exec(
                    sq.select(Job.id)
                    .where(*matching(**wanted))
                    .order_by(sq.asc(Job.created_at))
                    .limit(_BULK_LIMIT)
                ).all()
            )

    # -------------------------------------------------------------------------
    #                              DELETE Jobs
    # -------------------------------------------------------------------------
    def delete(self, job_id: str) -> None:
        """Delete a job and everything under it."""
        self.let_go(select_descendants(job_id, True))
        with ctx.db.session() as sess:
            self._lock_parents(sess, job_id)
            counts = sess.exec(
                sq.select(Job.is_done, Job.done, Job.total, Job.failed).where(Job.id == job_id)
            ).first()
            if not counts:
                return
            is_done, done, total, failed = counts
            if is_done:
                done = total
            self._update_up(sess, job_id, done=-done, total=-total, failed=-failed)
            sess.exec(sq.delete(Job).where(sq.col(Job.id).in_(select_descendants(job_id, True))))
            sess.commit()

    def let_go(self, job_ids: Any) -> None:
        """Keep the jobs that depend on one of *job_ids*, a query, from being deleted with it.

        One that is not finished cannot go on without it, and is canceled.
        """
        outside = [
            sq.col(Job.depends_on).in_(job_ids),
            sq.col(Job.id).not_in(job_ids),
        ]
        with ctx.db.session() as sess:
            found = sess.exec(sq.select(Job.id, Job.is_done).where(*outside)).all()
        if not found:
            return

        for id, is_done in found:
            if not is_done:
                self.cancel(id, "the deletion of the job that it depends on")
                ctx.scheduler.stop_job(id)

        with ctx.db.session() as sess:
            sess.exec(
                sq.update(Job).where(*outside).values(depends_on=None),
            )
            sess.commit()

    def delete_many(
        self,
        *,
        user_id: str | None = None,
        domain: str | None = None,
        job_type: JobType | None = None,
        status: JobStatus | None = None,
    ) -> int:
        """Delete the finished requests that match, with everything under them.

        At most `_BULK_LIMIT` at a time, the oldest first. Returns how many were deleted.
        """
        job_ids = self._oldest_ids(
            user_id=user_id,
            domain=domain,
            job_type=job_type,
            status=status,
            is_done=True,
        )
        for job_id in job_ids:
            self.delete(job_id)
        return len(job_ids)

    # -------------------------------------------------------------------------
    #                              CANCEL Jobs
    # -------------------------------------------------------------------------
    def cancel(self, job_id: str, who: str = "admin") -> None:
        """Stop a job and everything under it. It keeps the counts it had until then.

        The jobs above it count what is left as done, or they would never end. It is not counted
        as failed anywhere: nothing went wrong with it. A job that ended already stays as it is.
        """
        with ctx.db.session() as sess:
            pending = self._count_pending(sess, job_id)
            if pending is None:
                return
            self._update_up(sess, job_id, done=pending)
            self._cancel_down(sess, job_id, inclusive=True)
            self._update(sess, job_id, error=f"Canceled by {who}")
            sess.commit()
            job = sess.get_one(Job, job_id)

        ctx.job_notifier.notify(ctx.users.get(job.user_id), job)

    def cancel_many(
        self,
        *,
        user_id: str | None = None,
        domain: str | None = None,
        job_type: JobType | None = None,
    ) -> int:
        """Cancel the unfinished requests that match, at most `_BULK_LIMIT` at a time."""
        job_ids = self._oldest_ids(
            user_id=user_id,
            domain=domain,
            job_type=job_type,
            is_done=False,
        )
        for job_id in job_ids:
            # In this order, or a worker that picks the job up in between is never told to stop
            self.cancel(job_id)
            ctx.scheduler.stop_job(job_id)
        return len(job_ids)

    def cancel_if_dangling(self, job: Job) -> bool:
        """Cancel a step that is still open under a request that ended, with all others there."""
        with ctx.db.session() as sess:
            root = sess.exec(
                sq.select(Job.id, Job.is_done).where(
                    sq.col(Job.parent_job_id).is_(None),
                    sq.col(Job.id).in_(select_ancestors(job.id)),
                )
            ).first()
        root_id, is_done = root or (None, True)
        if not is_done:
            return False

        self.cancel(job.id)
        if root_id:
            # Only what is under it: the root is settled, and keeps who canceled it
            with ctx.db.session() as sess:
                self._lock(sess, root_id)
                self._cancel_down(sess, root_id)
                sess.commit()
        return True

    # -------------------------------------------------------------------------
    #                           Retry and reorder
    # -------------------------------------------------------------------------
    def retry_failed(
        self,
        *,
        user_id: str | None = None,
        domain: str | None = None,
        job_type: JobType | None = None,
        hours: int = 24,
    ) -> int:
        """Make the failed requests that match again, each for the user who made it.

        The limit of a tier on open requests does not hold them back, as an administrator
        asked for them. A request notes the one that replaced it, and is not taken twice.
        """
        conditions = matching(user_id=user_id, domain=domain, job_type=job_type)
        with ctx.db.session() as sess:
            rows = sess.exec(
                sq.select(Job, User)
                .join(User, sq.col(User.id) == sq.col(Job.user_id))
                .where(*conditions, *failed_lately(hours))
                .order_by(sq.asc(Job.created_at))
                .limit(_BULK_LIMIT)
            ).all()

        for job, user in rows:
            created = self.replay(user, job, unlimited=True)
            self.update_extra(job.id, {"retried_as": created.id})
        return len(rows)

    def replay(self, user: User, job: Job, *, unlimited: bool = False) -> Job:
        """Make a request again for *user*, without what the old one noted about how it went."""
        data = {key: value for key, value in job.extra.items() if key not in _OUTCOME_KEYS}
        if "search_results" in data:
            data["search_results"] = []
        return self._create(user, job.type, data, depends_on=job.depends_on, unlimited=unlimited)

    def set_priority(self, job_id: str, priority: JobPriority) -> Job:
        """Give a request and everything under it another priority."""
        with ctx.db.session() as sess:
            self._lock_parents(sess, job_id)
            sess.exec(
                sq.update(Job)
                .where(sq.col(Job.id).in_(select_descendants(job_id, True)))
                .where(sq.col(Job.is_done).is_(False))
                .values(priority=priority)
            )
            sess.commit()
        return self.get(job_id)
