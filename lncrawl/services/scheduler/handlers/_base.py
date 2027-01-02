from abc import ABC, abstractmethod
from collections.abc import Iterable
from functools import cached_property
from threading import Event
from typing import Any

from scraper import extract_host, failure_kind

from ....context import ctx
from ....dao import Job, JobStatus
from ....exceptions import AbortedException, LNException, ScraperErrorGroup, ServerError
from ....utils.error_tools import full_traceback, unexpected_message
from ....utils.time_utils import current_timestamp
from ...network.diagnosis import describe, diagnosis_extra, explain, over_limit

# Steps of a batch that are added in one transaction. The others under the same request wait for it.
_STEPS_AT_ONCE = 500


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
        self.children: list[Job] = []  # those from before it was interrupted

    @staticmethod
    @abstractmethod
    def can_activate(job: Job) -> bool:
        raise NotImplementedError()

    @abstractmethod
    def run(self) -> None:
        raise NotImplementedError()

    def process(self) -> None:
        self._log_entry()
        self.job.status = JobStatus.RUNNING
        if self.job.started_at:
            # It runs again whatever its children say, because they do not tell whether it got
            # around to creating all of them.
            self.children = ctx.jobs.get_children(self.job.id)
        else:
            self.job.started_at = current_timestamp()
            if not self.job.parent_job_id:
                ctx.job_notifier.notify(self.job.id)
        self._guarded()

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

    def _set_success(self) -> None:
        with ctx.db.session() as sess:
            ctx.jobs._count_step(sess, self.job.id)
            sess.commit()
        ctx.job_notifier.notify(self.job.id)

    def _set_failure(
        self,
        error: str = "",
        err_source: BaseException | None = None,
        **extra: Any,
    ) -> None:
        if err_source is not None:
            extra["traceback"] = full_traceback(err_source)

        with ctx.db.session() as sess:
            ctx.jobs._fail(sess, self.job.id, error.strip(), extra)
            sess.commit()
        ctx.job_notifier.notify(self.job.id)

    def _guarded(self) -> None:
        if ctx.pauses.left(self.job.domain):
            return self._hold_off()
        try:
            self.run()
            self._set_success()
            if self.job.domain:
                ctx.pauses.worked(self.job.domain)
        except AbortedException:
            ctx.jobs.put_back([self.job.id])  # unless it was canceled, it was only interrupted
        except HandlerException as e:
            self._set_failure(e.message, e)
        except ScraperErrorGroup as e:
            if limit := self._limit_behind(e):
                self._hold_off(limit)
            else:
                self._set_diagnosed(e)
        except LNException as e:
            # Raised on purpose and worded for a reader, such as a chapter that needs a
            # membership, so the message is the explanation.
            self._set_failure(explain(e) or unexpected_message(e), e)
        except Exception as e:
            if limit := self._limit_behind(e):
                self._hold_off(limit)
            else:
                action = self.job.type.name.lower().replace("_", " ")
                self._set_failure(unexpected_message(e, action), e)

    def _limit_behind(self, error: Exception) -> BaseException | None:
        """The refusal of the source of this job for asking too much, not of a host of its images."""
        domain = self.job.domain
        limit = over_limit(error) if domain else None
        host = extract_host(getattr(limit, "url", "") or "")
        return limit if not host or host == domain or host.endswith(f".{domain}") else None

    def _hold_off(self, error: BaseException | None = None) -> None:
        """Leave the job until its source may be asked again, or fail it where that is no use."""
        domain = self.job.domain or ""
        if error is not None:
            ctx.health.record(domain, "over_limit", str(error))
            ctx.pauses.start(domain)
            ctx.jobs.refuse_waiting(domain)
        if ctx.jobs.can_wait(self.job) and domain in ctx.pauses.worth_waiting():
            ctx.logger.debug(f"Left for later: [b]{self.job.id}[/b] | {self.job.job_title}")
            return ctx.jobs.put_back([self.job.id])
        message = ctx.pauses.reason(domain)
        if error is None:
            return self._set_failure(message)
        self._set_failure(
            describe(error, opening=message, advise=ctx.scraper.advice),
            error,
            **diagnosis_extra(error),
        )

    def _set_diagnosed(self, error: Exception) -> None:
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
        self._set_failure(
            describe(error, advise=ctx.scraper.advice),
            error,
            **diagnosis_extra(error),
        )


# ------------------------------------------------------------------ #
#                           Batch Requests                           #
# ------------------------------------------------------------------ #
class ItemBatchHandler(BaseHandler):
    """A batch that makes one job for each of its items, which are ids most of the time."""

    batch_key: str
    """Where the `extra` of the batch lists the items."""

    child_key: str
    """Where the `extra` of a child names its item."""

    gone: ServerError
    """The error when none of the items is there any more."""

    def create(self, item: Any) -> Job:
        """Add the job of one item, for a batch that does not add all of them at once."""
        raise NotImplementedError()

    def create_many(self, items: list[Any]) -> Iterable[Job]:
        """Add a job for each of *items*, without those that are gone."""
        for item in items:
            try:
                yield self.create(item)
            except ServerError as e:
                if e.status_code != 404:
                    raise

    def items(self) -> Iterable[Any]:
        return self.job.extra.get(self.batch_key) or []

    def item_of(self, child: Job) -> Any:
        """The item that *child* was made for."""
        return child.extra.get(self.child_key)

    def require(self, key: str, name: str | None = None) -> Any:
        """What `extra` has for *key*, without which the job fails."""
        value = self.job.extra.get(key)
        if not value:
            raise HandlerException(f"No {name or key}")
        return value

    def run(self) -> None:
        added = {self.item_of(job) for job in self.children}
        items = [item for item in self.items() if item not in added]
        for start in range(0, len(items), _STEPS_AT_ONCE):
            if self.signal.is_set():
                raise AbortedException()
            for job in self.create_many(items[start : start + _STEPS_AT_ONCE]):
                self.children.append(job)
                if self.signal.is_set():
                    raise AbortedException()

        # Deleted since the request was made, which is no reason to stop the others
        added = {self.item_of(job) for job in self.children}
        gone = [item for item in items if item not in added]
        if gone:
            ctx.logger.warn(f"Left out of [b]{self.job.id}[/b], as they are gone: {gone}")
            if not self.children:
                raise self.gone


# ------------------------------------------------------------------ #
#                               Fallback                             #
# ------------------------------------------------------------------ #
class FallbackHandler(BaseHandler):
    @staticmethod
    def can_activate(job) -> bool:
        return True

    def run(self) -> None:
        raise HandlerException(f"Job type is not supported: {self.job.type!r}")
