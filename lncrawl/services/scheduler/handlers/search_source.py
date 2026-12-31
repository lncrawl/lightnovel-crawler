from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any

from ....context import ctx
from ....enums import JobType
from ._base import AbortedException, BatchHandler, HandlerException


@lru_cache(maxsize=10_000)
def _likeness(title: str, query: str) -> float:
    """Kept, as each source that answers sorts what all of them have found."""
    return -SequenceMatcher(a=title, b=query).ratio()


class SearchSourceHandler(BatchHandler):
    @staticmethod
    def can_activate(job) -> bool:
        return job.type == JobType.SEARCH_SOURCE

    def run(self) -> None:
        domain = self.job.extra.get("domain")
        if not domain:
            raise HandlerException("Source domain is not specified")

        query = self.job.extra.get("query") or ""
        if not query or len(query) < 2:
            raise HandlerException("Search query must be at least 2 characters long")

        if not self.job.is_running:
            self._set_running()

        results = self._get_search_results(query, domain)
        if not results:
            return
        if not ctx.tier.search_can_fetch_novel_metadata(self.user):
            return

        for job in self.children:
            if job.type == JobType.NOVEL_BATCH:
                return
        else:
            if self.signal.is_set():
                raise AbortedException()
            ctx.jobs.fetch_many_novels(
                self.user,
                *(item["url"] for item in results),
                full=False,
                parent_id=self.job.id,
            )

    def _get_search_results(self, query: str, domain: str) -> list[dict[str, Any]]:
        existing = self.job.extra.get("search_results")
        if existing:
            return existing

        # get search results
        found = ctx.crawler.search_novel(
            user_id=self.user.id,
            query=query,
            domain=domain,
            signal=self.signal,
            # One of hundreds in a search of all sources. There is a single browser, and a
            # challenge can keep it for minutes, so a few challenged sites would hold every
            # runner while nothing else starts. A source searched by name is worth the wait.
            probe=self.job.parent_job_id is not None,
        )
        if not found:
            return []

        results = [
            {
                "title": r.title,
                "url": r.url,
                "info": r.info,
            }
            for r in found
        ]
        self._set_extra(search_results=results)
        if self.signal.is_set():
            raise AbortedException()

        # aggregate search results in the root job (atomic read-modify-write)
        self._aggregate_results(query, results)
        return results

    def _aggregate_results(self, query: str, results: list[dict[str, Any]]) -> None:
        root = ctx.jobs.get_root(self.job.id)
        if not root or root.id == self.job.id:
            return

        def inject_new_results(extra: dict):
            current = {item["url"]: item for item in extra.get("search_results") or []}
            for item in results:
                current[item["url"]] = item

            combined = list(current.values())
            combined.sort(key=lambda x: _likeness(x["title"], query))

            extra["search_results"] = combined

        ctx.jobs.update_extra(root.id, inject_new_results)
