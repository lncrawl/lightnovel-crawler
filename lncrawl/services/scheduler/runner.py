from dataclasses import dataclass
import logging
from threading import Event
import time

from ...context import ctx
from ...dao import Job
from ...exceptions import AbortedException
from ...utils.event_lock import EventLock
from ...utils.time_utils import current_timestamp
from .handlers import run_job

logger = logging.getLogger(__name__)


@dataclass
class _Claim:
    signal: Event
    user_id: str
    domain: str | None
    started_at: int


_lock = EventLock()
_queue: dict[str, _Claim] = {}

# Until when there is nothing to run, for artifacts and for the rest. One runner found that
# out, and the others need not ask the database again.
_idle_until: dict[bool, float] = {}

# Set while no runner may take a job. What a runner holds already runs to its end.
_paused = Event()


def _release(job_id: str, signal: Event | None = None) -> None:
    """Release a claimed job from the queue, or only the claim with *signal*, as another worker
    may have the job by now. Caller must hold _lock."""
    claim = _queue.get(job_id)
    if claim and signal in (None, claim.signal):
        del _queue[job_id]
        claim.signal.set()
        _idle_until.clear()  # its user, its domain or what waited for it may be free now


class JobRunner:
    @staticmethod
    def run(signal: Event, artifact: bool):
        while not signal.is_set():
            claimed = JobRunner._claim_next(signal, artifact)
            if not claimed:
                return  # no pending job

            job, job_signal = claimed
            try:
                run_job(job, job_signal)
            except AbortedException:
                logger.debug(f"Deleted while it ran: [b]{job.id}[/b]")
            except Exception:
                # handlers normally mark their own failures; this is a safety
                # net for errors escaping run_job
                logger.error(f"Unhandled error running job {job.id}", exc_info=True)
                JobRunner._fail_safe(job.id)
            finally:
                # release from queue
                with _lock:
                    _release(job.id, job_signal)

            # take a rest before continuing
            signal.wait(ctx.config.scheduler.runner_cooldown)

    @staticmethod
    def _claim_next(signal: Event, artifact: bool) -> tuple[Job, Event] | None:
        with _lock.using(signal):
            while not signal.is_set():
                if _paused.is_set():
                    return None
                if time.monotonic() < _idle_until.get(artifact, 0):
                    return None

                # The domain cap stays hard at the source's derived concurrency:
                # one more same-domain job would only block on that source's
                # shared request limiter, wasting a worker.
                job = ctx.jobs._pending(
                    artifact,
                    held_ids=_queue.keys(),
                    busy_users={c.user_id for c in _queue.values()},
                    busy_domains=JobRunner._saturated_domains(),
                    paused_domains=ctx.pauses.worth_waiting(),
                )
                if not job:
                    _idle_until[artifact] = time.monotonic() + ctx.config.scheduler.runner_cooldown
                    return None

                # if it is an internal job, cancel it if it is part of a finished job
                if job.parent_job_id and ctx.jobs.cancel_if_dangling(job):
                    logger.debug(f"Dangling job [b]{job.id}[/b] | {job.job_title}")
                    continue  # dangling job is cancelled; try the next one

                # add the job to queue
                job_signal = Event()
                _queue[job.id] = _Claim(job_signal, job.user_id, job.domain, current_timestamp())
                return job, job_signal
        return None

    @staticmethod
    def _saturated_domains() -> set:
        """Domains already running as many jobs as their source allows.
        Caller must hold _lock."""
        counts: dict[str, int] = {}
        for claim in _queue.values():
            if claim.domain:
                counts[claim.domain] = counts.get(claim.domain, 0) + 1
        saturated = set()
        for domain, count in counts.items():
            try:
                limit = ctx.sources.get_crawler(domain).max_jobs()
            except Exception:
                limit = 1
            if count >= max(1, limit):
                saturated.add(domain)
        return saturated

    @staticmethod
    def _fail_safe(job_id: str) -> None:
        """Best-effort mark a job failed when run_job raised unexpectedly."""
        try:
            with ctx.db.session() as sess:
                ctx.jobs._fail(sess, job_id, "Unexpected runner error")
                sess.commit()
        except Exception:
            logger.error(f"Failed to mark job {job_id} as failed", exc_info=True)

    @staticmethod
    def pause(paused: bool) -> None:
        """Stop the runners from taking jobs, or let them again."""
        with _lock:
            if paused:
                _paused.set()
            else:
                _paused.clear()
                _idle_until.clear()

    @staticmethod
    def is_paused() -> bool:
        return _paused.is_set()

    @staticmethod
    def held() -> int:
        """How many jobs the runners hold right now."""
        with _lock:
            return len(_queue)

    @staticmethod
    def cancel(job_id: str, cancel_children: bool = True):
        # release from queue and set the signal
        with _lock:
            _release(job_id)

        # recursively cancel all children as well
        if cancel_children:
            for child_id in ctx.jobs.get_children_ids(job_id):
                JobRunner.cancel(child_id)

    @staticmethod
    def cancel_all():
        # Set all signals. A claim stays until its worker lets go of the job, which can take
        # minutes, or the job would start a second time after a restart.
        with _lock:
            for claim in _queue.values():
                claim.signal.set()

    @staticmethod
    def reset_stale(max_age: int) -> None:
        """Cancel only jobs whose claim has been held longer than max_age seconds.

        Recovers genuinely stuck jobs without aborting healthy in-flight ones.
        """
        cutoff = current_timestamp() - max_age * 1000
        with _lock:
            stale = [job_id for job_id, c in _queue.items() if c.started_at < cutoff]
        for job_id in stale:
            logger.warning(f"Resetting stale job [b]{job_id}[/b]")
            JobRunner.cancel(job_id)
