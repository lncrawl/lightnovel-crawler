from dataclasses import dataclass
import logging
from threading import Event
import time

from ...context import ctx
from ...dao import Job
from ...utils.event_lock import EventLock
from ...utils.time_utils import current_timestamp
from .handlers import run_job

logger = logging.getLogger(__name__)


@dataclass
class _Claim:
    signal: Event
    user_id: str
    request_id: str | None
    domain: str | None
    started_at: int


@dataclass(frozen=True)
class _Look:
    """How it was when a runner looked for a job last.

    A job that ended since then still counts, or what waits for its site would say so only every
    other moment.
    """

    full_sites: frozenset[str] = frozenset()
    served_requests: frozenset[str | None] = frozenset()


_lock = EventLock()
_queue: dict[str, _Claim] = {}

# Until when there is nothing to run, for artifacts and for the rest. One runner found that
# out, and the others need not ask the database again.
_idle_until: dict[bool, float] = {}

# How long that holds, in seconds, unless a job is added or let go here. So it is only for the
# end of a pause, and for the jobs of another process.
_IDLE_TIME = 10

# Jobs that ended while the database was down, so that it still has them as running.
_unsaved: set[str] = set()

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
    _last_look = _Look()

    @staticmethod
    def run(signal: Event, artifact: bool):
        while not signal.is_set():
            claimed = JobRunner._claim_next(signal, artifact)
            if not claimed:
                return  # no pending job

            job, job_signal = claimed
            try:
                run_job(job, job_signal)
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
            if _paused.is_set() or time.monotonic() < _idle_until.get(artifact, 0):
                return None
            if _unsaved:
                ctx.jobs.put_back(_unsaved)
                _unsaved.clear()

            # The domain cap stays hard at the source's derived concurrency:
            # one more same-domain job would only block on that source's
            # shared request limiter, wasting a worker.
            job = ctx.jobs.claim(
                artifact,
                busy_users={c.user_id for c in _queue.values()},
                blocked_domains=JobRunner._saturated_domains() | ctx.pauses.worth_waiting(),
            )
            if not job:
                JobRunner._note_look()
                _idle_until[artifact] = time.monotonic() + _IDLE_TIME
                return None

            job_signal = Event()
            _queue[job.id] = _Claim(
                signal=job_signal,
                user_id=job.user_id,
                request_id=job.request_id,
                domain=job.domain,
                started_at=current_timestamp(),
            )
            JobRunner._note_look()
            return job, job_signal

    @staticmethod
    def _saturated_domains() -> set[str]:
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
    def _note_look() -> None:
        """Caller must hold _lock."""
        JobRunner._last_look = _Look(
            full_sites=frozenset(JobRunner._saturated_domains()),
            served_requests=frozenset(claim.request_id for claim in _queue.values()),
        )

    @staticmethod
    def wait_reason(job: Job) -> str | None:
        """What keeps *job* from going on, when that is its site."""
        if job.is_done or not job.domain:
            return None
        if minutes := ctx.pauses.minutes_left(job.domain):
            return f"{job.domain} is paused, {minutes} min left"
        look = JobRunner._last_look
        if job.domain in look.full_sites and job.request_id not in look.served_requests:
            return f"Waiting for {job.domain}"
        return None

    @staticmethod
    def _fail_safe(job_id: str) -> None:
        """Best-effort mark a job failed when run_job raised unexpectedly."""
        try:
            with ctx.db.session() as sess:
                ctx.jobs._fail(sess, job_id, "Unexpected runner error")
                sess.commit()
        except Exception:
            logger.error(f"Failed to mark job {job_id} as failed", exc_info=True)
            _unsaved.add(job_id)

    @staticmethod
    def pause(paused: bool) -> None:
        """Stop the runners from taking jobs, or let them again."""
        with _lock:
            JobRunner._last_look = _Look()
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
    def wake() -> None:
        """Look for a job again, as there may be one now."""
        with _lock:
            _idle_until.clear()

    @staticmethod
    def cancel(job_id: str) -> None:
        """Stop the workers that hold the job or one under it."""
        with _lock:
            _idle_until.clear()  # what waited for it may be free now
            held = list(_queue)
        if not held:
            return
        stopped = {job_id, *ctx.jobs.find_under(job_id, held)}
        with _lock:
            for id in stopped:
                _release(id)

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

    @staticmethod
    def recover() -> None:
        """Take up the jobs that a restart interrupted."""
        with _lock:
            ctx.jobs.recover(_queue)
            _idle_until.clear()
