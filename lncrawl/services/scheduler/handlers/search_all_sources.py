from collections.abc import Iterable

from ....context import ctx
from ....dao import Job
from ....enums import JobType
from ._base import HandlerException, ItemBatchHandler


class SearchAllSourcesHandler(ItemBatchHandler):
    child_key = "domain"

    @staticmethod
    def can_activate(job) -> bool:
        return job.type == JobType.SEARCH_ALL_SOURCES

    def items(self) -> Iterable[str]:
        """The sources with a search, those with the most novels first."""
        query = self.job.extra.get("query") or ""
        if len(query) < 2:
            raise HandlerException("Search query must be at least 2 characters long")

        novels = ctx.novels.list_domains()
        sources = ctx.sources.list(
            include_rejected=False,
            can_search=True,
        )
        return sorted(
            (source.domain for source in sources),
            key=lambda domain: novels.get(domain) or 0,
            reverse=True,
        )

    def create_many(self, items: list[str]) -> list[Job]:
        return ctx.jobs.add_searches(self.job, self.job.extra["query"], items)
