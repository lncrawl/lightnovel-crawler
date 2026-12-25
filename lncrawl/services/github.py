import gzip
import hashlib
import io
import logging
from pathlib import Path
import time

import httpx

from ..context import ctx
from ..core.tiers import SPEC
from ..dao import User
from ..exceptions import ServerErrors
from ..server.models import CrawlerIndex, PRCreateRequest, PRResponse
from ..utils.event_lock import EventLock
from ..utils.github import GithubClient
from .sources.local import check_spec, spec_file
from .sources.spec_tier import is_spec

logger = logging.getLogger(__name__)


class GitHubService:
    def __init__(self) -> None:
        self._lock = EventLock()
        self._index: CrawlerIndex
        self._last_index_fetch = float("-inf")

    def close(self):
        self._lock.abort()

    def fetch_online_source(self, ignore_cache=False) -> CrawlerIndex:
        with self._lock:
            if ignore_cache or time.monotonic() - self._last_index_fetch > 60:
                index_url = GithubClient.get_remote_raw_link("sources/_index.zip")
                compressed = ctx.http.get(index_url)
                with gzip.GzipFile(fileobj=io.BytesIO(compressed), mode="rb") as fp:
                    json_str = fp.read().decode()
                    self._last_index_fetch = time.monotonic()
                    self._index = CrawlerIndex.model_validate_json(json_str)
            return self._index

    def download_online_source(self, file_path: str) -> None:
        with self._lock:
            user_sources = ctx.config.crawler.user_sources.parent
            dst_file = user_sources / file_path
            raw_url = GithubClient.get_remote_raw_link(file_path)
            ctx.http.download(raw_url, dst_file)

    def get_source_code(self, domain: str) -> str:
        crawler = ctx.sources.get_crawler(domain)
        crawler_file = getattr(crawler, "__file__", None)
        if not crawler_file:
            raise ServerErrors.no_such_file.with_extra("crawler.__file__")
        file = Path(crawler_file)
        if not file.exists():
            raise ServerErrors.no_such_file.with_extra(crawler_file)
        return file.read_text(encoding="utf-8")

    def fetch_source_pr(self, domain: str) -> PRResponse:
        ctx.sources.ensure_load()
        source = ctx.sources.sources.get(domain)
        in_specs = source is None or source.tier == SPEC
        branch = f"fix/{domain}"
        with GithubClient.for_specs() if in_specs else GithubClient() as gh:
            pr = gh.find_open_pr(branch)
            if not pr:
                raise ServerErrors.not_found.with_extra("No PR found for the domain")
            return _as_response(pr)

    def create_source_pr(
        self,
        user: User,
        domain: str,
        req: PRCreateRequest,
    ) -> PRResponse:
        """Propose *req* to the repository its kind of source lives in.

        A definition may be for a site nobody has yet, or one that has a Python crawler.
        """
        if is_spec(req.content):
            problems = check_spec(domain, req.content)
            if problems:
                raise ServerErrors.invalid_input.with_extra(problems[0].describe())
            file_path = spec_file(domain)
            client = GithubClient.for_specs()
        else:
            source = ctx.sources.get_source(domain)
            if source.tier == SPEC:
                raise ServerErrors.invalid_input.with_extra(
                    "This source is a definition, which starts with `spec: 1`"
                )
            file_path = source.file_path
            client = GithubClient()

        with client as gh:
            try:
                return self._propose(gh, user, domain, file_path, req)
            except httpx.HTTPStatusError as err:
                if err.response.status_code in (401, 403, 404):
                    raise ServerErrors.server_error.with_extra(
                        f"The GitHub token of this server cannot write to {gh.repo}"
                    ) from err
                raise

    def _propose(
        self,
        gh: GithubClient,
        user: User,
        domain: str,
        file_path: str,
        req: PRCreateRequest,
    ) -> PRResponse:
        branch = f"fix/{domain}"
        title = req.title.strip().capitalize() or f"Update {domain}"
        body = req.body

        user_hash = hashlib.shake_256(user.email.encode()).hexdigest(6)
        labels = ["source-update", f"user:{user_hash}"]

        pr = gh.find_open_pr(branch)
        if not pr:
            gh.ensure_branch(branch)

        committed = gh.commit_file(
            message=title,
            branch=branch,
            content=req.content,
            file_path=file_path,
            user_name=user.name or "Server User",
            user_email=user.email,
        )
        if file_path.startswith("specs/"):
            # A site there is either served or turned off, never both.
            gh.delete_file(
                message=f"Turn {domain} back on",
                branch=branch,
                file_path=file_path.replace("specs/", "disabled/", 1),
            )

        if pr:
            gh.update_pr(pr["number"], title, body)
        elif not committed:
            raise ServerErrors.invalid_input.with_extra(
                "Source content is identical to the current version"
            )
        else:
            pr = gh.create_pr(title, body, branch)

        gh.add_labels(pr["number"], labels)
        return _as_response(pr)


def _as_response(pr: dict) -> PRResponse:
    return PRResponse(url=pr["html_url"], number=pr["number"], branch=pr["head"]["ref"])
