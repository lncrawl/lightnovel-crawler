from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from functools import cached_property
import math
from threading import Event
from typing import Any

from scraper import extract_host, failure_kind
from sqlmodel import Session

from ....context import ctx
from ....core.diagnosis import describe, diagnosis_extra, explain, over_limit
from ....dao import Job, JobStatus
from ....exceptions import AbortedException, LNException, ScraperErrorGroup, ServerError
from ....utils.error_tools import full_traceback, unexpected_message
from ....utils.time_utils import current_timestamp


# ------------------------------------------------------------------ #
#                           Request Handler                          #
# ------------------------------------------------------------------ #
class HandlerException(Exception):
    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


class BaseHandler(ABC):
    def __init__(
        self,
        job: Job,
        signal: Event | None = None,
    ) -> None:
        self.job = job
        self.signal = signal or Event()

    @staticmethod
    @abstractmethod
    def can_activate(job: Job) -> bool:
        raise NotImplementedError()

    @abstractmethod
    def run(self) -> None:
        raise NotImplementedError()

    def process(self) -> bool:
        self._log_entry()
        return self._guarded(self._set_success)

    # ------------------------------------------------------------------ #
    #                               Helpers                              #
    # ------------------------------------------------------------------ #

    @cached_property
    def user(self):
        return ctx.users.get(self.job.user_id)

    def _log_entry(self):
        message = f"[cyan]{self.job.status.name}[/cyan] [b]{self.job.id}[/b] | {self.job.job_title}"
        if not self.job.parent_job_id:
            ctx.logger.info(message)
        else:
            ctx.logger.debug(message)

    def _set_extra(self, **values: Any) -> None:
        ctx.jobs.update_extra(self.job, values)

    def _reload(self, sess: Session) -> None:
        job = sess.get(Job, self.job.id)
        if not job:
            raise AbortedException()  # deleted while it ran
        self.job = job

    def _set_running(self) -> None:
        with ctx.db.session() as sess:
            now = current_timestamp()
            if not ctx.jobs._start(sess, self.job.id, now):
                raise AbortedException()
            sess.commit()
            self.job.started_at = now
            self.job.status = JobStatus.RUNNING

        ctx.job_notifier.notify(self.user, self.job)

    def _increment(self) -> bool:
        with ctx.db.session() as sess:
            ctx.jobs._increment_up(sess, self.job.id)
            sess.commit()
            self._reload(sess)

        ctx.job_notifier.notify(self.user, self.job)
        return True

    def _set_success(self) -> bool:
        with ctx.db.session() as sess:
            ctx.jobs._success(sess, self.job.id)
            sess.commit()
            self._reload(sess)

        ctx.job_notifier.notify(self.user, self.job)
        return True

    def _set_failure(
        self,
        error: str = "",
        err_source: BaseException | None = None,
        **extra: Any,
    ) -> bool:
        if err_source is not None:
            extra["traceback"] = full_traceback(err_source)

        with ctx.db.session() as sess:
            ctx.jobs._fail(sess, self.job.id, error.strip(), extra)
            sess.commit()
            self._reload(sess)

        ctx.job_notifier.notify(self.user, self.job)
        return False

    def _guarded(self, on_success: Callable[[], bool]) -> bool:
        if ctx.pauses.left(self.job.domain):
            return self._hold_off()
        try:
            self.run()
            result = on_success()
            if self.job.domain:
                ctx.pauses.worked(self.job.domain)
            return result
        except AbortedException:
            return False  # ignore error
        except HandlerException as e:
            return self._set_failure(e.message, e)
        except ScraperErrorGroup as e:
            if limit := self._limit_behind(e):
                return self._hold_off(limit)
            return self._set_diagnosed(e)
        except LNException as e:
            # Raised on purpose and worded for a reader, such as a chapter that needs a
            # membership, so the message is the explanation.
            return self._set_failure(explain(e) or unexpected_message(e), e)
        except Exception as e:
            if limit := self._limit_behind(e):
                return self._hold_off(limit)
            action = self.job.type.name.lower().replace("_", " ")
            return self._set_failure(unexpected_message(e, action), e)

    def _limit_behind(self, error: Exception) -> BaseException | None:
        """The refusal of the source of this job for asking too much, not of a host of its images."""
        domain = self.job.domain
        limit = over_limit(error) if domain else None
        host = extract_host(getattr(limit, "url", "") or "")
        return limit if not host or host == domain or host.endswith(f".{domain}") else None

    def _hold_off(self, error: BaseException | None = None) -> bool:
        """Leave the job until its source may be asked again, or fail it where that is no use.

        A job that is left is picked up again like one that a restart interrupted.
        """
        domain = self.job.domain or ""
        if error is not None:
            ctx.health.record(domain, "over_limit", str(error))
            ctx.pauses.start(domain)
        if ctx.jobs.can_wait(self.job) and domain in ctx.pauses.worth_waiting():
            ctx.logger.debug(f"Left for later: [b]{self.job.id}[/b] | {self.job.job_title}")
            return False
        minutes = max(1, math.ceil(ctx.pauses.left(domain) / 60))
        message = f"{domain} gives no more pages for now. Try again in {minutes} min."
        if error is None:
            return self._set_failure(message)
        return self._set_failure(
            describe(error, opening=message, advise=ctx.scraper.advice),
            error,
            **diagnosis_extra(error),
        )

    def _set_diagnosed(self, error: Exception) -> bool:
        """Fail the job with what the retrieval concluded, not with a stack.

        Every member of the group is the site's answer being unusable rather than our
        code breaking, so what the reader needs is the conclusion rather than the frames
        that reached it. The stack is still kept, in `extra` like every other failure —
        it is only the message it is no longer part of.
        """
        reason = failure_kind(error)
        ctx.logger.warn(
            f"[yellow]{reason}[/yellow] [b]{self.job.id}[/b] | {self.job.job_title}",
            exc_info=ctx.logger.is_debug,
        )
        if self.job.domain:
            ctx.health.record(self.job.domain, reason, str(error))
        return self._set_failure(
            describe(error, advise=ctx.scraper.advice),
            error,
            **diagnosis_extra(error),
        )


# ------------------------------------------------------------------ #
#                           Batch Requests                           #
# ------------------------------------------------------------------ #
class BatchHandler(BaseHandler):
    def __init__(
        self,
        job: Job,
        signal: Event | None = None,
    ) -> None:
        self.children: list[Job] = []
        super().__init__(job, signal)

    def process(self) -> bool:
        self._log_entry()

        # A job that is running already was interrupted. It runs again whatever its children
        # say, because they do not tell whether it got around to creating all of them.
        if self.job.is_running:
            self.children = ctx.jobs.get_children(self.job.id)

        return self._guarded(self._increment)


class ItemBatchHandler(BatchHandler):
    """A batch that makes one job for each of its items, which are ids most of the time."""

    batch_key: str
    """Where the `extra` of the batch lists the items."""

    child_key: str
    """Where the `extra` of a child names its item."""

    @abstractmethod
    def create(self, item: str) -> Job:
        raise NotImplementedError()

    def items(self) -> Iterable[str]:
        return self.job.extra.get(self.batch_key) or []

    def require(self, key: str, name: str | None = None) -> Any:
        """What `extra` has for *key*, without which the job fails."""
        value = self.job.extra.get(key)
        if not value:
            raise HandlerException(f"No {name or key}")
        return value

    def run(self) -> None:
        if not self.job.is_running:
            self._set_running()

        added = {job.extra.get(self.child_key) for job in self.children}
        gone: ServerError | None = None
        for item in self.items():
            if item in added:
                continue
            if self.signal.is_set():
                raise AbortedException()
            try:
                self.children.append(self.create(item))
            except ServerError as e:
                if e.status_code != 404:
                    raise
                # Deleted since the request was made, which is no reason to stop the others
                ctx.logger.warn(f"Left out of [b]{self.job.id}[/b]: {e.plain()} ({item})")
                gone = e
        if gone and not self.children:
            raise gone


# ------------------------------------------------------------------ #
#                               Fallback                             #
# ------------------------------------------------------------------ #
class FallbackHandler(BaseHandler):
    @staticmethod
    def can_activate(job) -> bool:
        return True

    def run(self) -> None:
        raise HandlerException(f"Job type is not supported: {self.job.type!r}")
