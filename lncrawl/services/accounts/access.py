from collections.abc import Callable, Iterable
from typing import Any

from ...context import ctx
from ...dao import User
from ...enums import JobPriority, OutputFormat, UserTier
from ...exceptions import ServerError, ServerErrors

# What Calibre converts starts at BOOKWORM, so nothing here may need it.
_BASIC_FORMATS = frozenset(
    [
        OutputFormat.json,
        OutputFormat.epub,
    ]
)
# Only what is light to convert. PDF takes about six times the CPU and four times the memory
# of these, and DOCX is next: on a long novel it needs up to twice their memory.
_LIGHT_FORMATS = frozenset(
    [
        OutputFormat.json,
        OutputFormat.epub,
        OutputFormat.text,
        OutputFormat.azw3,
        OutputFormat.kepub,
        OutputFormat.tcr,
        OutputFormat.pdb,
        OutputFormat.lit,
        OutputFormat.lrf,
        OutputFormat.pmlz,
        OutputFormat.snb,
        OutputFormat.htmlz,
    ]
)
_ALL_FORMATS = frozenset(OutputFormat)


class AccessManager:
    _JOB_PRIORITY = {
        UserTier.READER: JobPriority.LOW,
        UserTier.BOOKWORM: JobPriority.NORMAL,
        UserTier.COLLECTOR: JobPriority.HIGH,
        UserTier.SCHOLAR: JobPriority.VERY_HIGH,
        UserTier.SAGE: JobPriority.HIGHEST,
    }
    _FULL_NOVEL_BATCH_ALLOWED = {
        UserTier.READER: True,
        UserTier.BOOKWORM: True,
        UserTier.COLLECTOR: True,
        UserTier.SCHOLAR: True,
        UserTier.SAGE: True,
    }
    _AUTO_FETCH_ENABLED = {
        UserTier.READER: False,
        UserTier.BOOKWORM: False,
        UserTier.COLLECTOR: True,
        UserTier.SCHOLAR: True,
        UserTier.SAGE: True,
    }
    _TRANSLATION_ENABLED = {
        UserTier.READER: True,
        UserTier.BOOKWORM: True,
        UserTier.COLLECTOR: True,
        UserTier.SCHOLAR: True,
        UserTier.SAGE: True,
    }
    _BATCH_TRANSLATION_ENABLED = {
        UserTier.READER: False,
        UserTier.BOOKWORM: True,
        UserTier.COLLECTOR: True,
        UserTier.SCHOLAR: True,
        UserTier.SAGE: True,
    }
    _VOLUME_BATCH_ENABLED = {
        UserTier.READER: False,
        UserTier.BOOKWORM: False,
        UserTier.COLLECTOR: False,
        UserTier.SCHOLAR: True,
        UserTier.SAGE: True,
    }
    # None = unlimited
    _MAX_ACTIVE_JOBS = {
        UserTier.READER: 3,
        UserTier.BOOKWORM: 10,
        UserTier.COLLECTOR: 25,
        UserTier.SCHOLAR: 100,
        UserTier.SAGE: None,
    }
    _MAX_RUNNING_JOBS = {
        UserTier.READER: 1,
        UserTier.BOOKWORM: 2,
        UserTier.COLLECTOR: 3,
        UserTier.SCHOLAR: 5,
        UserTier.SAGE: None,
    }
    _MAX_ACTIVE_SEARCH_JOBS = {
        UserTier.READER: 1,
        UserTier.BOOKWORM: 10,
        UserTier.COLLECTOR: 25,
        UserTier.SCHOLAR: 100,
        UserTier.SAGE: None,
    }
    _MAX_LIBRARIES = {
        UserTier.READER: 15,
        UserTier.BOOKWORM: 100,
        UserTier.COLLECTOR: 500,
        UserTier.SCHOLAR: 2500,
        UserTier.SAGE: None,
    }
    _MAX_NOVELS_PER_LIBRARY = {
        UserTier.READER: 50,
        UserTier.BOOKWORM: 250,
        UserTier.COLLECTOR: 1000,
        UserTier.SCHOLAR: 5000,
        UserTier.SAGE: None,
    }
    _ENABLED_FORMATS = {
        UserTier.READER: _BASIC_FORMATS,
        UserTier.BOOKWORM: _LIGHT_FORMATS,
        UserTier.COLLECTOR: _ALL_FORMATS,
        UserTier.SCHOLAR: _ALL_FORMATS,
        UserTier.SAGE: _ALL_FORMATS,
    }

    def tier_of(self, user: User) -> UserTier:
        """The tier *user* has: the higher of what an administrator gave and what a
        sponsorship gives.

        The two are stored apart, so that a sponsorship that ends takes away only what
        it gave. Everything here asks this, and nothing reads `user.tier` for a limit.
        """
        return UserTier.higher(user.tier, user.sponsor_tier)

    def job_priority(self, user: User) -> JobPriority:
        return self._JOB_PRIORITY[self.tier_of(user)]

    def enabled_formats(self, user: User) -> frozenset[OutputFormat]:
        return self._ENABLED_FORMATS[self.tier_of(user)]

    def format_needs(self, user: User, format: OutputFormat) -> UserTier | None:
        """The lowest tier that has *format*, or nothing when the tier of *user* has it."""
        if format in self.enabled_formats(user):
            return None
        return self._lowest_tier(user, lambda t: format in self._ENABLED_FORMATS[t])

    def full_novel_batch_allowed(self, user: User) -> bool:
        return self._FULL_NOVEL_BATCH_ALLOWED[self.tier_of(user)]

    def auto_fetch_enabled(self, user: User) -> bool:
        return self._AUTO_FETCH_ENABLED[self.tier_of(user)]

    def translation_enabled(self, user: User) -> bool:
        return ctx.config.translator.enabled and self._TRANSLATION_ENABLED[self.tier_of(user)]

    def batch_translation_enabled(self, user: User) -> bool:
        return (
            self.translation_enabled(user) and self._BATCH_TRANSLATION_ENABLED[self.tier_of(user)]
        )

    def volume_batch_enabled(self, user: User) -> bool:
        """Whether one request may make the e-books of many volumes."""
        return self._VOLUME_BATCH_ENABLED[self.tier_of(user)]

    def max_active_jobs(self, user: User) -> int | None:
        return self._MAX_ACTIVE_JOBS[self.tier_of(user)]

    @property
    def max_running_jobs(self) -> dict[JobPriority, int]:
        """Requests of a user that run side by side. One without a limit is left out.

        By priority, so that the queue has no tier to look up.
        """
        return {
            self._JOB_PRIORITY[tier]: limit
            for tier, limit in self._MAX_RUNNING_JOBS.items()
            if limit is not None
        }

    def max_active_search_jobs(self, user: User) -> int | None:
        return self._MAX_ACTIVE_SEARCH_JOBS[self.tier_of(user)]

    def max_libraries(self, user: User) -> int | None:
        return self._MAX_LIBRARIES[self.tier_of(user)]

    def max_novels_per_library(self, user: User) -> int | None:
        return self._MAX_NOVELS_PER_LIBRARY[self.tier_of(user)]

    def search_can_fetch_novel_metadata(self, user: User) -> bool:
        return ctx.config.crawler.fetch_search_results

    # ------------------------------------------------------------------ #
    # What to raise when a check above says no. Each names the lowest tier that would
    # have been enough, if there is one, so that the web app can offer it.
    # ------------------------------------------------------------------ #

    def job_limit_reached(self, user: User, active: int) -> ServerError:
        error = ServerErrors.job_limit_reached.with_extra(active)
        return self._with_upgrade(user, error, lambda t: _fits(self._MAX_ACTIVE_JOBS[t], active))

    def search_job_limit_reached(self, user: User, active: int) -> ServerError:
        error = ServerErrors.search_job_limit_reached.with_extra(active)
        return self._with_upgrade(
            user, error, lambda t: _fits(self._MAX_ACTIVE_SEARCH_JOBS[t], active)
        )

    def library_limit_reached(self, user: User, count: int) -> ServerError:
        error = ServerErrors.library_limit_reached.with_extra(count)
        return self._with_upgrade(user, error, lambda t: _fits(self._MAX_LIBRARIES[t], count))

    def novel_limit_reached(self, user: User, count: int) -> ServerError:
        error = ServerErrors.novel_limit_reached.with_extra(count)
        return self._with_upgrade(
            user, error, lambda t: _fits(self._MAX_NOVELS_PER_LIBRARY[t], count)
        )

    def batch_translation_refused(self, user: User) -> ServerError:
        error = ServerErrors.tier_not_allowed.with_extra("Translating many chapters at once")
        return self._with_upgrade(user, error, lambda t: self._BATCH_TRANSLATION_ENABLED[t])

    def volume_batch_refused(self, user: User) -> ServerError:
        error = ServerErrors.tier_not_allowed.with_extra("Making e-books of many volumes at once")
        return self._with_upgrade(user, error, lambda t: self._VOLUME_BATCH_ENABLED[t])

    def formats_refused(self, user: User, formats: Iterable[Any]) -> ServerError:
        wanted = set(formats)
        error = ServerErrors.tier_not_allowed.with_extra("This e-book format")
        return self._with_upgrade(user, error, lambda t: self._ENABLED_FORMATS[t] >= wanted)

    def _with_upgrade(
        self,
        user: User,
        error: ServerError,
        enough: Callable[[UserTier], bool],
    ) -> ServerError:
        needs = self._lowest_tier(user, enough)
        if needs is None:
            return error
        return error.with_upgrade(self.tier_of(user), needs)

    def _lowest_tier(self, user: User, enough: Callable[[UserTier], bool]) -> UserTier | None:
        """The lowest tier above the one of *user* that is *enough*, if there is one."""
        have = self.tier_of(user)
        for tier in sorted(UserTier, key=lambda t: t.rank):
            if tier.rank > have.rank and enough(tier):
                return tier
        return None


def _fits(limit: int | None, count: int) -> bool:
    """Whether one more is allowed where there are *count* and at most *limit*."""
    return limit is None or count < limit
