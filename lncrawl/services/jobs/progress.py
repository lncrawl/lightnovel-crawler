from collections.abc import Callable

import sqlmodel as sq
from sqlmodel import Session

from ...context import ctx
from ...dao import Job, JobStatus
from ...utils.time_utils import current_timestamp
from .queries import select_ancestors, select_descendants


class JobProgress:
    """How a job goes on and ends, counted on every job above it."""

    def _update(self, sess: Session, job_id: str, **values) -> None:
        sess.exec(
            sq.update(Job)
            .where(
                sq.col(Job.id) == job_id,
            )
            .values(**values)
        )

    def _lock(self, sess: Session, job_id: str) -> None:
        """Let no other thread write to the job until the transaction of *sess* ends.

        It sets a column to the value that it has. SQLite has no `SELECT ... FOR UPDATE`, but an
        update holds the row, or there the whole file, in every database.
        """
        self._update(sess, job_id, error=Job.error)

    def _lock_parents(self, sess: Session, job_id: str) -> None:
        """Lock the topmost parent, or the job if it has none, before changing counts under it.

        A finished step updates the jobs above it, and a cancel the jobs below. Without one lock
        that both take first, each could hold a row that the other waits for.
        """
        sess.exec(
            sq.update(Job)
            .where(
                sq.col(Job.parent_job_id).is_(None),
                sq.col(Job.id).in_(select_ancestors(job_id, inclusive=True)),
            )
            .values(error=Job.error)
        )

    def _count_pending(self, sess: Session, job_id: str) -> int | None:
        """How much of the job is not counted yet, or None when it is settled or deleted.

        A job that was canceled or closed by a failed parent can still be in a worker's hands.
        What it reports when it ends has been counted, so it must not be counted again.
        """
        self._lock_parents(sess, job_id)  # so that two that end the job do not both see it open
        return sess.exec(
            sq.select(Job.total - Job.done).where(
                Job.id == job_id,
                sq.col(Job.is_done).is_(False),
            )
        ).first()

    def _update_up(
        self,
        sess: Session,
        job_id: str,
        *,
        done: int = 0,
        total: int = 0,
        failed: int = 0,
        inclusive: bool = False,
    ) -> None:
        """Add to the counts of every open job above this one, and end those that are complete."""
        now = current_timestamp()
        is_done = Job.done + done == Job.total + total
        sess.exec(
            sq.update(Job)
            .where(
                sq.col(Job.id).in_(select_ancestors(job_id, inclusive)),
                sq.col(Job.is_done).is_(False),
            )
            .values(
                done=Job.done + done,
                total=Job.total + total,
                failed=Job.failed + failed,
                is_done=is_done,
                status=sq.case((is_done, JobStatus.SUCCESS), else_=Job.status),
                started_at=sq.func.coalesce(Job.started_at, sq.case((is_done, now))),
                finished_at=sq.func.coalesce(Job.finished_at, sq.case((is_done, now))),
            )
        )

    def _cancel_down(self, sess: Session, job_id: str, inclusive: bool = False) -> None:
        now = current_timestamp()
        sess.exec(
            sq.update(Job)
            .where(
                sq.col(Job.id).in_(select_descendants(job_id, inclusive)),
                sq.col(Job.is_done).is_(False),
            )
            .values(
                is_done=True,
                status=JobStatus.CANCELED,
                error="Canceled by one of the parent",
                started_at=sq.func.coalesce(Job.started_at, now),
                finished_at=sq.func.coalesce(Job.finished_at, now),
            )
        )

    def _start(self, sess: Session, job_id: str, now: int) -> bool:
        """Mark the job running, unless it is settled or deleted already.

        It can be canceled after a worker picked it up and before it gets here. The check is part
        of the update, so a cancel cannot come between the two and be written over.
        """
        result = sess.exec(
            sq.update(Job)
            .where(
                sq.col(Job.id) == job_id,
                sq.col(Job.is_done).is_(False),
            )
            .values(started_at=now, status=JobStatus.RUNNING)
        )
        return result.rowcount > 0

    def _increment_up(self, sess: Session, job_id: str) -> None:
        """Count the own step of a job that has others under it."""
        if self._count_pending(sess, job_id) is not None:
            self._update_up(sess, job_id, done=1, inclusive=True)

    def _success(self, sess: Session, job_id: str) -> None:
        pending = self._count_pending(sess, job_id)
        if pending is not None:
            self._update_up(sess, job_id, done=pending, inclusive=True)

    def _fail(
        self,
        sess: Session,
        job_id: str,
        reason: str,
        extra: dict | None = None,
    ) -> None:
        pending = self._count_pending(sess, job_id)
        if pending is None:
            return
        self._update_up(
            sess,
            job_id,
            done=pending,
            failed=pending,
            inclusive=True,
        )
        self._cancel_down(sess, job_id)
        self._update(
            sess,
            job_id,
            error=reason,
            status=JobStatus.FAILED,
            extra=self._get_extra(sess, job_id, extra),
        )

    def _get_extra(
        self,
        sess: Session,
        job_id: str,
        updates: dict | Callable[[dict], None] | None,
    ) -> dict:
        """The `extra` of a job with *updates* in it. Whoever writes it back locks the job first."""
        extra = dict(sess.scalar(sq.select(Job.extra).where(Job.id == job_id)) or {})
        if callable(updates):
            updates(extra)
        elif updates:
            extra.update(updates)
        return extra

    def update_extra(
        self,
        job: Job | str,
        updates: dict | Callable[[dict], None],
    ) -> None:
        job_id = job.id if isinstance(job, Job) else job
        with ctx.db.session() as sess:
            self._lock(sess, job_id)
            extra = self._get_extra(sess, job_id, updates)
            self._update(sess, job_id, extra=extra)
            sess.commit()
        if isinstance(job, Job):
            job.extra = extra
