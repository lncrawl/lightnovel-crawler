import base64
import re

from ..context import ctx
from ..exceptions import ServerErrors

_GITHUB_API = "https://api.github.com"
_GITHUB_REPO = "lncrawl/lightnovel-crawler"
_SPECS_REPO = "lncrawl/sources"
_DEFAULT_BRANCH = "dev"

# A name goes into the address of a request as it is. A `?` or a `#` in it would cut the
# address short, and the request would then be about another branch or file.
_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*")
_FILE_PATH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*(/[A-Za-z0-9_][A-Za-z0-9._-]*)*")


def _branch(name: str) -> str:
    if not _BRANCH.fullmatch(name) or ".." in name:
        raise ServerErrors.invalid_input.with_extra(f"{name!r} is not the name of a branch")
    return name


def _file(path: str) -> str:
    if not _FILE_PATH.fullmatch(path) or ".." in path:
        raise ServerErrors.invalid_input.with_extra(f"{path!r} is not the path of a file")
    return path


class GithubClient:
    """The GitHub API for one repository, the crawler's own unless told otherwise."""

    def __init__(self, repo: str = _GITHUB_REPO, base: str = _DEFAULT_BRANCH) -> None:
        self._repo = repo
        self._base = base
        token = ctx.config.app.github_token
        if not token:
            raise ServerErrors.server_error.with_extra("No GitHub Token available")
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        import httpx  # here, as the models of every start import this module for its addresses

        self._gh = httpx.Client(
            headers=headers,
            base_url=_GITHUB_API,
            follow_redirects=True,
        )

    def __enter__(self):
        self._gh.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        self._gh.__exit__()

    @classmethod
    def for_specs(cls) -> "GithubClient":
        """The repository of declarative sources."""
        return cls(_SPECS_REPO, "main")

    @property
    def repo(self) -> str:
        return self._repo

    @property
    def internal(self):
        return self._gh

    @staticmethod
    def get_remote_view_link(file_path: str, branch: str = _DEFAULT_BRANCH):
        return f"https://github.com/{_GITHUB_REPO}/blob/{branch}/{file_path.strip('/')}"

    @staticmethod
    def get_spec_view_link(file_path: str) -> str:
        return f"https://github.com/{_SPECS_REPO}/blob/main/{file_path.strip('/')}"

    @staticmethod
    def get_remote_edit_link(file_path: str, branch: str = _DEFAULT_BRANCH):
        return f"https://github.com/{_GITHUB_REPO}/edit/{branch}/{file_path.strip('/')}"

    def get_sha(self, branch: str):
        resp = self._gh.get(f"/repos/{self._repo}/git/ref/heads/{_branch(branch)}")
        resp.raise_for_status()
        data = resp.json()
        return data["object"]["sha"]

    def ensure_branch(self, branch: str) -> None:
        """Start *branch* at the tip of the base. One left by a closed PR is moved there.

        Only for a branch without an open PR: what was on it is gone.
        """
        _branch(branch)
        head_sha = self.get_sha(self._base)
        resp = self._gh.post(
            f"/repos/{self._repo}/git/refs",
            json={"ref": f"refs/heads/{branch}", "sha": head_sha},
        )
        # A 422 is also what a name that GitHub does not take gets. Only "it exists"
        # may end in moving a branch.
        if resp.status_code == 422 and "already exists" in resp.text:
            self._gh.patch(
                f"/repos/{self._repo}/git/refs/heads/{branch}",
                json={"sha": head_sha, "force": True},  # force push
            ).raise_for_status()
        else:
            resp.raise_for_status()

    def get_remote_file(self, file_path: str, branch: str) -> tuple[str | None, str]:
        """The digest and encoded content of a file, or None and nothing when there is none."""
        resp = self._gh.get(
            f"/repos/{self._repo}/contents/{_file(file_path)}",
            params={"ref": _branch(branch)},
        )
        if resp.status_code == 404:
            return None, ""
        resp.raise_for_status()
        data = resp.json()
        return data["sha"], data.get("content", "").replace("\n", "")

    def commit_file(
        self,
        *,
        message: str,
        content: str,
        file_path: str,
        branch: str,
        user_email: str | None = None,
        user_name: str | None = None,
    ) -> bool:
        encoded_content = base64.b64encode(content.encode()).decode()
        file_sha, remote_content = self.get_remote_file(file_path, branch)
        if remote_content == encoded_content:
            return False

        author = {}
        if user_name:
            author["name"] = user_name
        if user_email:
            author["email"] = user_email

        payload = {
            "author": author,
            "branch": _branch(branch),
            "message": message,
            "content": encoded_content,
        }
        if file_sha:
            payload["sha"] = file_sha
        self._gh.put(
            f"/repos/{self._repo}/contents/{_file(file_path)}",
            json=payload,
        ).raise_for_status()
        return True

    def delete_file(self, *, message: str, file_path: str, branch: str) -> bool:
        """Remove a file from *branch*. False if it is not there."""
        file_sha, _ = self.get_remote_file(file_path, branch)
        if not file_sha:
            return False
        self._gh.request(
            "DELETE",
            f"/repos/{self._repo}/contents/{_file(file_path)}",
            json={"sha": file_sha, "branch": _branch(branch), "message": message},
        ).raise_for_status()
        return True

    def find_open_pr(self, branch: str) -> dict | None:
        prs = (
            self._gh.get(
                f"/repos/{self._repo}/pulls",
                params={
                    "head": f"{self._repo.split('/')[0]}:{_branch(branch)}",
                    "base": self._base,
                    "state": "open",
                    "per_page": 1,
                },
            )
            .raise_for_status()
            .json()
        )
        return prs[0] if prs else None

    def update_pr(self, pr_number: str, title: str, body: str):
        self._gh.patch(
            f"/repos/{self._repo}/pulls/{pr_number}",
            json={"title": title, "body": body},
        ).raise_for_status()

    def create_pr(self, title: str, body: str, branch: str) -> dict:
        resp = self._gh.post(
            f"/repos/{self._repo}/pulls",
            json={
                "title": title,
                "body": body,
                "head": _branch(branch),
                "base": self._base,
            },
        )
        resp.raise_for_status()
        return resp.json()

    def add_comment(self, issue_number: str, body: str) -> None:
        self._gh.post(
            f"/repos/{self._repo}/issues/{issue_number}/comments",
            json={"body": body},
        ).raise_for_status()

    def add_labels(self, issue_number: str, labels: list[str]) -> list:
        # This endpoint auto-creates labels that do not exist yet.
        resp = self._gh.post(
            f"/repos/{self._repo}/issues/{issue_number}/labels",
            json={"labels": labels},
        )
        resp.raise_for_status()
        return resp.json()
