from collections.abc import Callable
import gc
import logging
from threading import Event, Lock, Thread, current_thread
import time

from ...context import ctx
from ...exceptions import AbortedException
from .runner import JobRunner
from .scrubber import Scrubber

logger = logging.getLogger(__name__)

# how long stop() waits for all worker threads to exit, in seconds
_STOP_TIMEOUT = 30

# how long a worker waits after an unexpected error, such as a database that is down
_ERROR_PAUSE = 5


def run_scrubber(signal: Event) -> None:
    Scrubber.run(signal)


def run_jobs(signal: Event):
    JobRunner.run(signal, False)


def run_artifact_maker(signal: Event):
    JobRunner.run(signal, True)


def reset_runner(signal: Event):
    JobRunner.reset_stale(ctx.config.scheduler.runner_reset_interval)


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
            for i in range(ctx.config.scheduler.runner_concurrency):
                self._thread(run_jobs, ctx.config.scheduler.runner_cooldown, f"JobRunner-{i}")
            self._thread(run_scrubber, ctx.config.scheduler.scrubber_cooldown, "Scrubber")
            self._thread(run_artifact_maker, ctx.config.scheduler.runner_cooldown, "ArtifactMaker")
            self._thread(reset_runner, ctx.config.scheduler.runner_reset_interval, "RunnerReset")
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
            n_report = gc.collect()
            logger.info(f"GC report: {n_report}")

    @property
    def paused(self) -> bool:
        """Whether the runners finish what they hold and take nothing new."""
        return JobRunner.is_paused()

    @property
    def held(self) -> int:
        """How many jobs the runners hold right now."""
        return JobRunner.held()

    def pause(self) -> None:
        JobRunner.pause(True)
        logger.info("Scheduler paused")

    def resume(self) -> None:
        JobRunner.pause(False)
        logger.info("Scheduler resumed")

    def stop_job(self, job_id: str):
        JobRunner.cancel(job_id)

    def _thread(self, run: Callable[[Event], None], interval: int, name: str) -> None:
        t = Thread(
            target=self._loop,
            args=[run, interval],
            name=name,
            daemon=True,  # does not block exit
        )
        t.start()
        self._threads.append(t)

    def _loop(self, run: Callable[[Event], None], interval: int) -> None:
        while self.running:
            try:
                run(self._signal)
                self._signal.wait(interval)
            except AbortedException:
                break
            except Exception:
                logger.error("Unexpected error in scheduler", exc_info=True)
                self._signal.wait(_ERROR_PAUSE)
        if self.running:
            logger.warning(f"Worker {current_thread().name!r} exited while scheduler is running")
