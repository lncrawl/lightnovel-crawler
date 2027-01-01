from __future__ import annotations

from collections.abc import Callable, Generator, Iterable
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
import re
from threading import Event, Lock, Semaphore, Thread
from typing import Any, TypeVar

from tqdm import tqdm

from ...context import ctx

T = TypeVar("T")

_resolver = Semaphore(1)


def _in_a_line(error: Exception) -> str:
    """What to say of *error* while others still run, without the address that it is about."""
    from ..network.diagnosis import explain

    said = explain(error).partition("\n")[0]
    return re.sub(r":? https?://\S+$", "", said) or repr(error)


class TaskManager:
    def __init__(
        self,
        workers: int | None = None,
        signal: Event | None = None,
    ) -> None:
        """A helper class for task queueing and parallel task execution.
        It is being used as a superclass of the Crawler.

        Args:
        - workers (int, optional): Number of concurrent workers to expect. Default: 5.
        """
        self.signal = signal or Event()
        self._bars: set[tqdm] = set()
        self._futures: set[Future] = set()
        self.init_executor(workers)

    @property
    def futures(self) -> list[Future]:
        return list(self._futures)

    def close(self) -> None:
        self.shutdown()
        # Closing a bar takes it out of the set
        for bar in list(self._bars):
            bar.close()

    def shutdown(self, wait=False):
        ctx.logger.debug("Shutting down taskmanager")
        self.cancel_futures(self._futures)
        if hasattr(self, "_executor"):
            self._submit = None
            self._executor.shutdown(wait)

    def finish(self) -> None:
        """Take nothing new, but let what is queued run to its end. `close` cancels it."""
        self._submit = None
        self._executor.shutdown(wait=False)

    def init_executor(self, workers: int | None = None, *args: Any, **kwargs: Any):
        """Initializes a new executor.

        If the number of workers are not the same as the current executor,
        it will shutdown the current executor, and cancel all pending tasks.

        Args:
        - workers (int, optional): Number of concurrent workers to expect. Default: 5.

        Extra arguments are accepted and ignored: a downloaded user source may still
        pass the rate limit this used to take, and a TypeError here makes that source
        vanish from the index rather than fail loudly.
        """
        if not self._futures:
            self._futures = set()

        self.close()  # cleanup previous initialization

        self._executor = ThreadPoolExecutor(
            max_workers=workers or 1,
            thread_name_prefix="lncrawl_scraper",
        )

        self._submit = self._executor.submit
        setattr(self._executor, "submit", self.submit_task)

    def submit_task(self, fn: Callable[..., T], *args, **kwargs) -> Future[T]:
        """Submits a callable to be executed with the given arguments.

        Schedules the callable to be executed as fn(*args, **kwargs) and returns
        a Future instance representing the execution of the callable.

        Returns:
            A Future representing the given call.
        """
        if not self._submit:
            raise Exception("No executor is available")

        f = self._submit(fn, *args, **kwargs)
        self._futures.add(f)
        f.add_done_callback(self._futures.remove)

        return f

    def progress_bar(
        self,
        iterable: Iterable[T] | None = None,
        unit: str | None = None,
        desc: str | None = None,
        total: float | None = None,
        disable: bool | None = None,
    ):
        if not ctx.logger.progress_bar:
            disable = True
        elif disable is None:
            disable = False

        # Two visible bars overwrite each other, so a second one waits a while for its turn, and
        # is then shown regardless.
        has_turn = not disable and _resolver.acquire(timeout=30)

        bar = (
            tqdm(
                iterable=iterable,
                disable=disable,
                desc=desc or "",
                unit=unit or "item",
            )
            if iterable
            else tqdm(
                total=total or 0,
                disable=disable,
                desc=desc or "",
                unit=unit or "item",
            )
        )

        original_close = bar.close
        self._bars.add(bar)

        def extended_close() -> None:
            self._bars.discard(bar)
            nonlocal has_turn
            if has_turn:
                has_turn = False
                _resolver.release()
            original_close()

        bar.close = extended_close  # type: ignore
        return bar

    def cancel_futures(self, futures: Iterable[Future[T]]) -> None:
        """Cancels all the future that are not yet done.

        Args:
            futures: A iterable list of futures to cancel.
        """
        if not futures:
            return
        for future in list(futures):
            if not future.done():
                future.cancel()

    def resolve(
        self,
        futures: Iterable[Future[T]],
        disable_bar: bool | None = None,
        desc: str | None = None,
        unit: str | None = None,
        fail_fast: bool = False,
        signal: Event | None = None,
        timeout: float | None = None,
    ) -> Generator[T | None, None, None]:
        """Yield each result as it completes, which is not the order of *futures*.

        Use `resolve_futures` where the order matters, such as the pages of a chapter list.

        Args:
            futures: A iterable list of futures to resolve.
            disable_bar: Hides the progress bar if True.
            desc: The progress bar description
            unit: The progress unit name
            fail_fast: Fail on first error
            signal: The abort signal
        """
        futures = list(futures)
        if not futures:
            return

        if not signal:
            signal = self.signal
        assert signal

        bar = self.progress_bar(
            total=len(futures),
            desc=desc,
            unit=unit,
            disable=disable_bar,
        )
        reported: set[str] = set()
        try:
            for future in as_completed(futures, timeout):
                if signal.is_set():
                    return  # canceled
                if fail_fast:
                    yield future.result(timeout)
                    bar.update()
                    continue
                try:
                    yield future.result(timeout)
                except KeyboardInterrupt:
                    signal.set()
                    raise
                except Exception as e:
                    # Once each, or a book with hundreds of locked chapters buries the rest.
                    reason = _in_a_line(e)
                    if reason not in reported:
                        reported.add(reason)
                        bar.write(reason)
                    yield None
                finally:
                    bar.update()
        except KeyboardInterrupt:
            signal.set()
            raise
        finally:
            Thread(
                target=self.cancel_futures,
                kwargs={"futures": futures},
            ).start()
            bar.close()

    def resolve_futures(
        self,
        futures: Iterable[Future[T]],
        disable_bar: bool | None = None,
        desc: str | None = None,
        unit: str | None = None,
        fail_fast: bool = False,
        signal: Event | None = None,
        timeout: float | None = None,
    ):
        """Wait for the futures to be done and return the results in the order of *futures*.

        A failed future gives None unless *fail_fast* is set, so set it for a chapter list:
        a missing page would otherwise be a gap in the book that nothing reports.

        Args:
            futures: A iterable list of futures to resolve.
            disable_bar: Hides the progress bar if True.
            desc: The progress bar description
            unit: The progress unit name
            fail_fast: Fail on first error
            signal: The abort signal
        """

        futures = list(futures)
        for _ in self.resolve(
            futures=futures,
            disable_bar=disable_bar,
            desc=desc,
            unit=unit,
            fail_fast=fail_fast,
            signal=signal,
            timeout=timeout,
        ):
            pass
        return [
            None if future.exception() else future.result()
            for future in futures
            if future.done() and not future.cancelled()
        ]


class TaskService:
    """Where the threads come from that run many small tasks."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._background: dict[str, TaskManager] = {}

    def open(self, workers: int | None = None, signal: Event | None = None) -> TaskManager:
        """Threads for one crawl or one search. Whoever opens them closes them."""
        return TaskManager(workers, signal)

    def background(
        self,
        name: str,
        workers: int,
        task: Callable[..., Any],
        *args: Any,
    ) -> None:
        """Run a task that nobody waits for, on the threads that all tasks of *name* share.

        The threads are not handed out, as a service that kept them would be left with closed ones
        after a Soft Restart.
        """
        with self._lock:
            if name not in self._background:
                self._background[name] = TaskManager(workers)
            self._background[name].submit_task(task, *args)

    def close(self) -> None:
        """End the background threads once they did what is queued. The next task gets new ones."""
        with self._lock:
            for manager in self._background.values():
                manager.finish()
            self._background.clear()
