from collections.abc import Callable
import logging
from threading import Event, Lock, Thread, current_thread
import time

from ...context import ctx
from ...dao import Job
from ...exceptions import AbortedException
from .runner import JobRunner

logger = logging.getLogger(__name__)

# how long stop() waits for all worker threads to exit, in seconds
_STOP_TIMEOUT = 30

# how long a worker waits after an unexpected error, such as a database that is down
_ERROR_PAUSE = 5


def run_jobs(signal: Event):
    JobRunner.run(signal, False)


def run_artifact_maker(signal: Event):
    JobRunner.run(signal, True)


def reset_runner(signal: Event):
    JobRunner.reset_stale(ctx.config.scheduler.runner_reset_interval)
    JobRunner.recover()


def update_sources(signal: Event):
    if not signal.wait(ctx.config.scheduler.source_update_interval):
        ctx.sources.try_update()


class JobScheduler:
    def __init__(self) -> None:
        self._threads: list[Thread] = []
        self._state_lock = Lock()
        self._signal = Event()
        self._signal.set()

    def close(self):
        self.stop()

    @property
    def running(self) -> bool:
        return not self._signal.is_set()

    def start(self):
        with self._state_lock:
            if self.running:
                return
            JobRunner.pause(False)  # a pause is for one run, so that a restart ends it
            self._signal = Event()
            cfg = ctx.config.scheduler
            for i in range(cfg.runner_concurrency):
                self._thread(run_jobs, cfg.runner_cooldown, f"JobRunner-{i}")
            self._thread(run_artifact_maker, cfg.runner_cooldown, "ArtifactMaker")
            self._thread(reset_runner, cfg.runner_reset_interval, "RunnerReset")
            self._thread(update_sources, 1, "SourceUpdate")
            logger.info("Scheduler started")

    def stop(self):
        with self._state_lock:
            if not self.running:
                return
            self._signal.set()
            JobRunner.cancel_all()
            deadline = time.monotonic() + _STOP_TIMEOUT
            for t in self._threads:
                t.join(timeout=max(0, deadline - time.monotonic()))
                if t.is_alive():
                    logger.warning(f"Worker {t.name!r} did not stop within {_STOP_TIMEOUT}s")
            self._threads.clear()
            logger.info("Scheduler stopped")

    @property
    def paused(self) -> bool:
        """Whether the runners finish what they hold and take nothing new."""
        return JobRunner.is_paused()

    @property
    def held(self) -> int:
        """How many jobs the runners hold right now."""
        return JobRunner.held()

    def wait_reason(self, job: Job) -> str | None:
        """What keeps *job* from going on, when that is its site."""
        return JobRunner.wait_reason(job)

    def pause(self) -> None:
        JobRunner.pause(True)
        logger.info("Scheduler paused")

    def resume(self) -> None:
        JobRunner.pause(False)
        logger.info("Scheduler resumed")

    def stop_job(self, job_id: str):
        JobRunner.cancel(job_id)

    def wake(self) -> None:
        JobRunner.wake()

    def _thread(self, run: Callable[[Event], None], interval: int, name: str) -> None:
        t = Thread(
            target=self._loop,
            args=[run, interval, self._signal],
            name=name,
            daemon=True,  # does not block exit
        )
        t.start()
        self._threads.append(t)

    @staticmethod
    def _loop(run: Callable[[Event], None], interval: int, signal: Event) -> None:
        # With a signal of its own, or a worker that is late to stop goes on after a restart
        while not signal.is_set():
            try:
                run(signal)
                signal.wait(interval)
            except AbortedException:
                break
            except Exception:
                logger.error("Unexpected error in scheduler", exc_info=True)
                signal.wait(_ERROR_PAUSE)
        if not signal.is_set():
            logger.warning(f"Worker {current_thread().name!r} exited while scheduler is running")
