import hashlib
import logging
from pathlib import Path

import httpx

from ..context import ctx
from ..core.tiers import SPEC
from ..dao import User
from ..exceptions import ServerErrors
from ..server.models import PRCreateRequest, PRResponse
from ..utils.github import GithubClient
from .sources.bases import base_file, check_base
from .sources.local import check_spec, spec_file
from .sources.spec_tier import is_spec

logger = logging.getLogger(__name__)


class GitHubService:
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
        with GithubClient.for_specs() if in_specs else GithubClient() as gh:
            return _open_pr(gh, f"fix/{domain}")

    def fetch_base_pr(self, name: str) -> PRResponse:
        with GithubClient.for_specs() as gh:
            return _open_pr(gh, _base_branch(name))

    def create_base_pr(self, user: User, name: str, req: PRCreateRequest) -> PRResponse:
        """Propose *req* as the base called *name*."""
        file_path = base_file(name)
        problems = check_base(name, req.content)
        if problems:
            raise ServerErrors.invalid_input.with_extra(problems[0].describe())
        return self._submit(
            GithubClient.for_specs(), user, file_path, _base_branch(name), file_path, req
        )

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

        return self._submit(client, user, domain, f"fix/{domain}", file_path, req)

    def _submit(
        self,
        client: GithubClient,
        user: User,
        subject: str,
        branch: str,
        file_path: str,
        req: PRCreateRequest,
    ) -> PRResponse:
        with client as gh:
            try:
                return self._propose(gh, user, subject, branch, file_path, req)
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
        subject: str,
        branch: str,
        file_path: str,
        req: PRCreateRequest,
    ) -> PRResponse:
        title = req.title.strip().capitalize() or f"Update {subject}"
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
                message=f"Turn {subject} back on",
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


def _base_branch(name: str) -> str:
    return f"fix/base-{Path(base_file(name)).stem}"


def _open_pr(gh: GithubClient, branch: str) -> PRResponse:
    pr = gh.find_open_pr(branch)
    if not pr:
        raise ServerErrors.not_found.with_extra("No PR found")
    return _as_response(pr)


def _as_response(pr: dict) -> PRResponse:
    return PRResponse(url=pr["html_url"], number=pr["number"], branch=pr["head"]["ref"])
