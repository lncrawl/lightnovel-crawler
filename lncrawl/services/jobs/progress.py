from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import aliased
import sqlmodel as sq
from sqlmodel import Session

from ...context import ctx
from ...dao import Job, JobStatus
from ...utils.time_utils import current_timestamp
from .queries import ids_to_write, select_ancestors, select_descendants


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
        """Lock the request that the job belongs to, before changing counts under it.

        A finished step updates the jobs above it, and a cancel the jobs below. Without one lock
        that both take first, each could hold a row that the other waits for.
        """
        job = aliased(Job)
        request = sq.select(job.request_id).where(job.id == job_id)
        sess.exec(
            sq.update(Job)
            .where(
                sq.col(Job.id).in_(ids_to_write(sess, request)),
            )
            .values(error=Job.error)
        )

    def _lock_open(self, sess: Session, job_id: str) -> Any:
        """Lock a job and its parents, and read it. None when it is settled or deleted."""
        self._lock_parents(sess, job_id)  # so that two that end the job do not both see it open
        return sess.exec(
            sq.select(  # type: ignore[call-overload]
                Job.total,
                Job.done,
                Job.priority,
                Job.request_id,
                Job.extra,
            ).where(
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
        only_open: bool = False,
    ) -> None:
        """Add to the counts of every open job above this one, and end those that are complete.

        With *only_open* nothing is counted when this one is settled already.
        """
        now = current_timestamp()
        is_done = Job.done + done == Job.total + total
        above = select_ancestors(job_id, inclusive, only_open)
        sess.exec(
            sq.update(Job)
            .where(
                sq.col(Job.id).in_(ids_to_write(sess, above)),
                sq.col(Job.is_done).is_(False),
            )
            .ordered_values(
                # MySQL sets one after the other, so the counts that `is_done` reads come last
                (sq.col(Job.is_done), is_done),
                (
                    sq.col(Job.status),
                    sq.case((is_done, JobStatus.SUCCESS), else_=Job.status),
                ),
                (
                    sq.col(Job.started_at),
                    sq.func.coalesce(Job.started_at, sq.case((is_done, now))),
                ),
                (
                    sq.col(Job.finished_at),
                    sq.func.coalesce(Job.finished_at, sq.case((is_done, now))),
                ),
                (sq.col(Job.done), Job.done + done),
                (sq.col(Job.total), Job.total + total),
                (sq.col(Job.failed), Job.failed + failed),
            )
        )

    def _cancel_down(self, sess: Session, job_id: str, inclusive: bool = False) -> None:
        self._cancel_steps(sess, select_descendants(job_id, inclusive))

    def _cancel_steps(self, sess: Session, job_ids: Any) -> None:
        now = current_timestamp()
        sess.exec(
            sq.update(Job)
            .where(
                sq.col(Job.id).in_(ids_to_write(sess, job_ids)),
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

    def _start(self, sess: Session, job_id: str) -> bool:
        """Mark a job running, unless it was canceled, deleted or started since it was read."""
        result = sess.exec(
            sq.update(Job)
            .where(
                sq.col(Job.id) == job_id,
                sq.col(Job.status) == JobStatus.PENDING,
            )
            .values(
                status=JobStatus.RUNNING,
                started_at=sq.func.coalesce(Job.started_at, current_timestamp()),
            )
        )
        return result.rowcount > 0

    def _count_step(self, sess: Session, job_id: str) -> None:
        """Count the own step of a job. It ends with that, unless a job under it is still open.

        One that was canceled can still be in a worker's hands, and is not counted again.
        """
        self._lock_parents(sess, job_id)
        self._update_up(
            sess,
            job_id,
            done=1,
            inclusive=True,
            only_open=True,
        )

    def _end(self, sess: Session, job_id: str) -> None:
        """End a job that has nothing left to do, whatever was counted, and correct those above."""
        job = self._lock_open(sess, job_id)
        if job:
            self._update_up(
                sess,
                job_id,
                done=job.total - job.done,
                inclusive=True,
            )

    def _fail(
        self,
        sess: Session,
        job_id: str,
        reason: str,
        extra: dict | None = None,
    ) -> None:
        job = self._lock_open(sess, job_id)
        if not job:
            return
        self._update_up(
            sess,
            job_id,
            done=job.total - job.done,
            failed=job.total - job.done,
            inclusive=True,
        )
        if job.total > 1:
            self._cancel_down(sess, job_id)
        self._update(
            sess,
            job_id,
            error=reason,
            status=JobStatus.FAILED,
            extra={**job.extra, **(extra or {})},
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
