from ..context import ctx
from ..dao import User
from ..enums import JobPriority, OutputFormat, UserTier

_BASIC_FORMATS = frozenset(
    [
        OutputFormat.json,
        OutputFormat.epub,
    ]
)
_COMMON_FORMATS = frozenset(
    [
        OutputFormat.json,
        OutputFormat.epub,
        OutputFormat.text,
        OutputFormat.mobi,
        OutputFormat.docx,
        OutputFormat.fb2,
        OutputFormat.azw3,
        OutputFormat.lit,
        OutputFormat.pdb,
        OutputFormat.tcr,
    ]
)
_ALL_FORMATS = frozenset(OutputFormat)


class AccessManager:
    _JOB_PRIORITY = {
        UserTier.READER: JobPriority.LOW,
        UserTier.BOOKWORM: JobPriority.NORMAL,
        UserTier.COLLECTOR: JobPriority.NORMAL,
        UserTier.SCHOLAR: JobPriority.HIGH,
        UserTier.SAGE: JobPriority.HIGH,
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
    # None = unlimited
    _MAX_ACTIVE_JOBS = {
        UserTier.READER: 10,
        UserTier.BOOKWORM: 100,
        UserTier.COLLECTOR: 250,
        UserTier.SCHOLAR: 1000,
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
        UserTier.READER: 25,
        UserTier.BOOKWORM: 250,
        UserTier.COLLECTOR: 500,
        UserTier.SCHOLAR: 2500,
        UserTier.SAGE: None,
    }
    _MAX_NOVELS_PER_LIBRARY = {
        UserTier.READER: 100,
        UserTier.BOOKWORM: 500,
        UserTier.COLLECTOR: 1000,
        UserTier.SCHOLAR: 5000,
        UserTier.SAGE: None,
    }
    _ENABLED_FORMATS = {
        UserTier.READER: _BASIC_FORMATS,
        UserTier.BOOKWORM: _COMMON_FORMATS,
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

    def max_active_jobs(self, user: User) -> int | None:
        return self._MAX_ACTIVE_JOBS[self.tier_of(user)]

    def max_active_search_jobs(self, user: User) -> int | None:
        return self._MAX_ACTIVE_SEARCH_JOBS[self.tier_of(user)]

    def max_libraries(self, user: User) -> int | None:
        return self._MAX_LIBRARIES[self.tier_of(user)]

    def max_novels_per_library(self, user: User) -> int | None:
        return self._MAX_NOVELS_PER_LIBRARY[self.tier_of(user)]

    def search_can_fetch_novel_metadata(self, user: User) -> bool:
        return ctx.config.crawler.fetch_search_results
