import base64

import httpx

from ..context import ctx
from ..exceptions import ServerErrors

_GITHUB_API = "https://api.github.com"
_GITHUB_REPO = "lncrawl/lightnovel-crawler"
_SPECS_REPO = "lncrawl/sources"
_DEFAULT_BRANCH = "dev"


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

    @staticmethod
    def get_remote_raw_link(file_path: str, branch: str = _DEFAULT_BRANCH) -> str:
        return f"https://raw.githubusercontent.com/{_GITHUB_REPO}/{branch}/{file_path.strip('/')}"

    def get_sha(self, branch: str):
        resp = self._gh.get(f"/repos/{self._repo}/git/ref/heads/{branch}")
        resp.raise_for_status()
        data = resp.json()
        return data["object"]["sha"]

    def ensure_branch(self, branch: str) -> None:
        head_sha = self.get_sha(self._base)
        resp = self._gh.post(
            f"/repos/{self._repo}/git/refs",
            json={"ref": f"refs/heads/{branch}", "sha": head_sha},
        )
        if resp.status_code == 422:  # branch exists (stale closed PR)
            self._gh.patch(
                f"/repos/{self._repo}/git/refs/heads/{branch}",
                json={"sha": head_sha, "force": True},  # force push
            ).raise_for_status()
        else:
            resp.raise_for_status()

    def get_remote_file(self, file_path: str, branch: str) -> tuple[str | None, str]:
        """The digest and encoded content of a file, or None and nothing when there is none."""
        resp = self._gh.get(f"/repos/{self._repo}/contents/{file_path}", params={"ref": branch})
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
            "branch": branch,
            "message": message,
            "content": encoded_content,
        }
        if file_sha:
            payload["sha"] = file_sha
        self._gh.put(f"/repos/{self._repo}/contents/{file_path}", json=payload).raise_for_status()
        return True

    def delete_file(self, *, message: str, file_path: str, branch: str) -> bool:
        """Remove a file from *branch*. False if it is not there."""
        file_sha, _ = self.get_remote_file(file_path, branch)
        if not file_sha:
            return False
        self._gh.request(
            "DELETE",
            f"/repos/{self._repo}/contents/{file_path}",
            json={"sha": file_sha, "branch": branch, "message": message},
        ).raise_for_status()
        return True

    def find_open_pr(self, branch: str) -> dict | None:
        prs = (
            self._gh.get(
                f"/repos/{self._repo}/pulls",
                params={
                    "head": f"{self._repo.split('/')[0]}:{branch}",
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
                "head": branch,
                "base": self._base,
            },
        )
        resp.raise_for_status()
        return resp.json()

    def add_labels(self, issue_number: str, labels: list[str]) -> list:
        # This endpoint auto-creates labels that do not exist yet.
        resp = self._gh.post(
            f"/repos/{self._repo}/issues/{issue_number}/labels",
            json={"labels": labels},
        )
        resp.raise_for_status()
        return resp.json()

    def search_issues(
        self,
        query: str,
        *,
        page: int = 1,
        per_page: int = 20,
        sort: str = "created",
        order: str = "desc",
    ) -> dict:
        full_query = f"repo:{self._repo} is:issue {query}".strip()
        resp = self._gh.get(
            "/search/issues",
            params={
                "q": full_query,
                "page": page,
                "per_page": per_page,
                "sort": sort,
                "order": order,
                "advanced_search": "true",
            },
        )
        resp.raise_for_status()
        return resp.json()

    def get_issue(self, number: int) -> dict:
        resp = self._gh.get(f"/repos/{self._repo}/issues/{number}")
        resp.raise_for_status()
        return resp.json()

    def create_issue(self, *, title: str, body: str, labels: list[str]) -> dict:
        resp = self._gh.post(
            f"/repos/{self._repo}/issues",
            json={"title": title, "body": body, "labels": labels},
        )
        resp.raise_for_status()
        return resp.json()

    def update_issue(
        self,
        number: int,
        *,
        title: str | None = None,
        body: str | None = None,
        state: str | None = None,
        labels: list[str] | None = None,
    ) -> dict:
        payload: dict = {}
        if title is not None:
            payload["title"] = title
        if body is not None:
            payload["body"] = body
        if state is not None:
            payload["state"] = state
        if labels is not None:
            payload["labels"] = labels
        resp = self._gh.patch(f"/repos/{self._repo}/issues/{number}", json=payload)
        resp.raise_for_status()
        return resp.json()

    def delete_issue(self, node_id: str) -> None:
        # The REST API cannot delete issues; the GraphQL mutation is the only way.
        mutation = "mutation($id: ID!) { deleteIssue(input: {issueId: $id}) { clientMutationId } }"
        resp = self._gh.post(
            "/graphql",
            json={"query": mutation, "variables": {"id": node_id}},
        )
        resp.raise_for_status()
        errors = resp.json().get("errors")
        if errors:
            raise ServerErrors.server_error.with_extra(str(errors))
