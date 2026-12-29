from pydantic import BaseModel, Field, computed_field

from ...core.tiers import LEGACY
from ...utils.github import GithubClient


class AppInfo(BaseModel):
    windows: str = Field(..., description="Windows app download URL")
    linux: str = Field(..., description="Linux app download URL")
    version: str = Field(..., description="Application version")
    home: str | None = Field(None, description="Homepage URL or None")
    pypi: str = Field(..., description="PyPI release URL")


class _CommonSourceInfo(BaseModel):
    version: int = Field(..., description="Version number")
    md5: str = Field(..., description="MD5 hash of the crawler file")
    file_path: str = Field(..., description="File path of the crawler module")

    language: str = Field("en", description="2 letter language code")
    has_manga: bool = Field(default=False, description="True if source has manga")
    can_login: bool = Field(default=False, description="True if crawler supports login")
    can_search: bool = Field(default=False, description="True if crawler supports search")
    has_mtl: bool = Field(default=False, description="True if source has machine translation")

    request_rate_limit: float = Field(
        default=3, description="Max requests per second to this source"
    )

    total_commits: int = Field(default=1, description="Total number of commits")
    contributors: list[str] = Field(default=[], description="List of contributors")

    @computed_field  # type: ignore[misc]
    @property
    def github_url(self) -> str:
        if self.file_path.endswith(".yaml"):
            return GithubClient.get_spec_view_link(self.file_path)
        return GithubClient.get_remote_view_link(self.file_path)


class CrawlerInfo(_CommonSourceInfo):
    id: str = Field(..., description="Crawler ID")
    base_urls: list[str] = Field(..., description="List of base URLs")

    def __hash__(self) -> int:
        return hash(self.id)


class CrawlerIndex(BaseModel):
    v: int = Field(..., description="Version or build number")
    app: AppInfo = Field(..., description="Application information")
    supported: dict[str, str] = Field(
        default_factory=dict, description="Dictionary of supported sources"
    )
    crawlers: dict[str, CrawlerInfo] = Field(
        default_factory=dict, description="Dictionary of crawlers"
    )


class SourceItem(_CommonSourceInfo):
    url: str = Field(..., description="Source base url")
    domain: str = Field(..., description="Domain name")
    crawler_id: str = Field(..., description="Crawler ID")
    total_novels: int = Field(default=0, description="Total number of novels")
    is_disabled: bool = Field(default=False, description="True if the source is disabled")
    disable_reason: str | None = Field(default=None, description="Reason for disabling")
    # Apart from `version`, which stored chapters are compared with and which every new copy of
    # the definitions changes.
    updated_at: int | None = Field(
        default=None, description="When it last changed, in UNIX seconds, if that is known"
    )
    tier: str = Field(
        default=LEGACY,
        description="Which tier serves this host: 'spec' for a declarative definition, "
        "'legacy' for a Python crawler. Decides precedence when both exist.",
    )

    is_local: bool = Field(
        default=False,
        description="True if an administrator added or edited this source on this server",
    )

    def __hash__(self) -> int:
        return hash(self.domain)


class SourceRelease(BaseModel):
    """The release of `lncrawl/sources` that a server uses."""

    version: str | None = Field(
        default=None, description="Tag of the release, such as `v0.2.0`, if it is one"
    )
    updated_at: int | None = Field(
        default=None, description="When it was last updated here, in UNIX seconds"
    )
    is_checkout: bool = Field(
        default=False,
        description="True if the sources are read from a folder that updates leave alone",
    )


class SourceBase(BaseModel):
    """A definition that others extend. It serves no site itself."""

    name: str = Field(..., description="Name of the base, which is its file name without .yaml")
    file_path: str = Field(..., description="Where it lives in the definitions repository")
    extends: str | None = Field(default=None, description="The document it extends, if any")
    version: int = Field(default=0, description="When it was last written, in UNIX seconds")
    hosts: list[str] = Field(default=[], description="Sites whose definition extends it")
    is_local: bool = Field(
        default=False,
        description="True if an administrator added or edited this base on this server",
    )
    is_published: bool = Field(default=True, description="True if the repository has this base")

    @computed_field  # type: ignore[misc]
    @property
    def github_url(self) -> str:
        return GithubClient.get_spec_view_link(self.file_path) if self.is_published else ""


class CrawlerTestRequest(BaseModel):
    url: str = Field(..., description="Novel URL to fetch with the crawler")
    content: str = Field(..., description="Crawler source code to test")


class SourceContent(BaseModel):
    content: str = Field(..., description="Source code or definition")


class SourceProblem(BaseModel):
    line: int | None = Field(
        default=None, description="Line it is on, or None if the document has none for it"
    )
    field: str = Field(default="", description="Dotted path of the field")
    message: str = Field(..., description="What is wrong")

    def describe(self) -> str:
        where = f"line {self.line}: " if self.line else ""
        return where + (f"{self.field}: {self.message}" if self.field else self.message)


class SourceDraftRequest(BaseModel):
    url: str = Field(..., description="Address of a novel on the site")


class DraftAttempt(BaseModel):
    base: str = Field(..., description="Name of the base that was tried")
    chapters: int = Field(default=0, description="Chapters it found")
    readable: int = Field(default=0, description="Sampled chapters it could read")
    sampled: int = Field(default=0, description="Chapters it was asked to read")


class SourceDraft(BaseModel):
    """The first version of a definition, made from a link."""

    host: str = Field(..., description="Domain the definition is for")
    url: str = Field(..., description="Novel it was tried on")
    text: str = Field(default="", description="The definition. A blank one if nothing matched")
    base: str | None = Field(default=None, description="Base that reads the site, if one does")
    known: bool = Field(default=False, description="True if the site already has a source")
    error: str | None = Field(default=None, description="Why the site could not be read")
    attempts: list[DraftAttempt] = Field(default=[], description="How each base did")


class PRCreateRequest(BaseModel):
    title: str = Field(default="", description="Commit message and PR title", max_length=200)
    body: str = Field(default="", description="PR description body", max_length=60000)
    content: str = Field(..., description="Updated file content", max_length=500000)


class PRResponse(BaseModel):
    url: str = Field(description="PR URL")
    number: int = Field(description="PR number")
    branch: str = Field(description="PR branch name")


class SourceDiagnosis(BaseModel):
    """Why a source is or is not working, as far as anything here knows.

    Two independent halves, because the two failures they describe are told apart
    nowhere else: what the scraper concluded about the site's defences, and what the
    crawl itself observed. A source can be perfectly reachable and still return
    nothing, which is what `health` is for.
    """

    domain: str = Field(..., description="Source domain")
    url: str = Field(default="", description="Source base URL")
    rejected: str | None = Field(default=None, description="Why the domain is rejected, if it is")
    is_disabled: bool = Field(default=False, description="True if the source is disabled")
    disable_reason: str | None = Field(default=None, description="Reason for disabling")

    known: bool = Field(
        default=False, description="False when nothing has been learned about this origin yet"
    )
    binding_layer: int | None = Field(
        default=None, description="Detection layer last found to be binding"
    )
    binding_layer_name: str | None = Field(default=None, description="Name of that layer")
    reads: str | None = Field(
        default=None,
        description="What the binding layer reads: emit, possess, hybrid or outside",
    )
    stance: str | None = Field(default=None, description="What the scraper does about that layer")
    summary: str | None = Field(default=None, description="What the binding layer is")
    tier: str = Field(default="", description="Capability set that last succeeded")
    interval: float = Field(default=0.0, description="Learned seconds between requests")
    successes: int = Field(default=0, description="Successful requests recorded")
    failures: int = Field(default=0, description="Failed requests recorded")
    consecutive_failures: int = Field(default=0, description="Failures since the last success")
    has_clearance: bool = Field(default=False, description="True if a browser clearance is held")

    health: dict[str, int] = Field(
        default_factory=dict,
        description="Count per reason a crawl needed more than a plain fetch, this run",
    )
    samples: dict[str, list[str]] = Field(
        default_factory=dict, description="A few examples per health reason"
    )
    explain: str = Field(default="", description="The scraper's own account of this origin")
