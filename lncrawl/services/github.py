import hashlib
import logging
from pathlib import Path

import httpx

from ..context import ctx
from ..core.tiers import SPEC
from ..dao import User
from ..exceptions import ServerErrors
from ..server.models import PRCreateRequest, PRResponse
from ..utils.attempts import Attempts
from ..utils.github import GithubClient
from .sources.bases import base_file, check_base
from .sources.local import check_spec, spec_file
from .sources.spec_tier import is_spec

logger = logging.getLogger(__name__)


# Reserved for names that never lead anywhere (RFC 2606)
_NO_MAIL_DOMAIN = "users.lncrawl.invalid"

# Every one of them is a commit and a pull request in a public repository, made with the
# token of this server.
_PROPOSALS_PER_HOUR = 10


class GitHubService:
    def __init__(self) -> None:
        self._proposals = Attempts(_PROPOSALS_PER_HOUR, 3600)

    def get_source_code(self, domain: str) -> str:
        ctx.sources.ensure_load()
        # One that is turned off here can still be read, to repair it.
        source = ctx.sources.known_source(domain)
        crawler = (
            ctx.sources.crawlers[source.crawler_id] if source else ctx.sources.get_crawler(domain)
        )
        crawler_file = getattr(crawler, "__file__", None)
        if not crawler_file:
            raise ServerErrors.no_such_file.with_extra("crawler.__file__")
        file = Path(crawler_file)
        if not file.exists():
            raise ServerErrors.no_such_file.with_extra(crawler_file)
        return file.read_text(encoding="utf-8")

    def fetch_source_pr(self, domain: str) -> PRResponse:
        ctx.sources.ensure_load()
        source = ctx.sources.known_source(domain)
        in_specs = source is None or source.tier == SPEC
        branch = _source_branch(domain)
        with GithubClient.for_specs() if in_specs else GithubClient() as gh:
            return _open_pr(gh, branch)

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

        # The branch is named like the file, not like the address the request came by:
        # the two have to be about the same site.
        branch = _source_branch(domain)
        return self._submit(client, user, branch.removeprefix("fix/"), branch, file_path, req)

    def _submit(
        self,
        client: GithubClient,
        user: User,
        subject: str,
        branch: str,
        file_path: str,
        req: PRCreateRequest,
    ) -> PRResponse:
        if not user.is_admin and not self._proposals.take(user.id):
            raise ServerErrors.rate_limit.with_extra(
                f"You can propose {_PROPOSALS_PER_HOUR} changes an hour. Try again later."
            )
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
        user_label = f"user:{user_hash}"

        pr = gh.find_open_pr(branch)
        if not pr:
            gh.ensure_branch(branch)

        committed = gh.commit_file(
            message=title,
            branch=branch,
            content=req.content,
            file_path=file_path,
            user_name=user.name or "Server User",
            # A commit is public and stays. It gets the name the user goes by here, and
            # in place of the address one that tells users apart and reaches nobody.
            user_email=f"user-{user_hash}@{_NO_MAIL_DOMAIN}",
        )
        if file_path.startswith("specs/"):
            # A site there is either served or turned off, never both.
            gh.delete_file(
                message=f"Turn {subject} back on",
                branch=branch,
                file_path=file_path.replace("specs/", "disabled/", 1),
            )

        identical = ServerErrors.invalid_input.with_extra(
            "Source content is identical to the current version"
        )
        labels = ["source-update"]
        if not pr:
            if not committed:
                raise identical
            pr = gh.create_pr(title, body, branch)
            labels.append(user_label)
        elif user.is_admin or user_label in {label["name"] for label in pr.get("labels", [])}:
            gh.update_pr(pr["number"], title, body)
        elif committed:
            # Somebody else opened it. The change is one more commit there, and what they
            # wrote about theirs stays: this one is told about below it. The label is not
            # added, or the next change by this user would pass for the opener's.
            gh.add_comment(pr["number"], f"**{title}**\n\n{body}".strip())
        else:
            raise identical

        gh.add_labels(pr["number"], labels)
        return _as_response(pr)


def _source_branch(domain: str) -> str:
    """The branch for changes to the source of *domain*, named by the host as files are."""
    return f"fix/{Path(spec_file(domain)).stem}"


def _base_branch(name: str) -> str:
    return f"fix/base-{Path(base_file(name)).stem}"


def _open_pr(gh: GithubClient, branch: str) -> PRResponse:
    pr = gh.find_open_pr(branch)
    if not pr:
        raise ServerErrors.not_found.with_extra("No PR found")
    return _as_response(pr)


def _as_response(pr: dict) -> PRResponse:
    return PRResponse(url=pr["html_url"], number=pr["number"], branch=pr["head"]["ref"])
