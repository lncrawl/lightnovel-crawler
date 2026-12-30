from pydantic import BaseModel, Field, computed_field, field_validator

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
    disabled_here: bool = Field(
        default=False, description="True if an administrator turned it off on this server only"
    )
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


class SourceDisableRequest(BaseModel):
    reason: str = Field(
        ...,
        description="Why, in words for the users who ask for a novel from it",
        min_length=1,
        max_length=300,
    )

    @field_validator("reason", mode="before")
    @classmethod
    def _one_line(cls, value: object) -> object:
        return " ".join(value.split()) if isinstance(value, str) else value


class SourceHealthItem(BaseModel):
    """How the jobs of one source ended lately, without searches of all sources."""

    domain: str = Field(..., description="Domain name")
    success: int = Field(default=0, description="Jobs that succeeded")
    failed: int = Field(default=0, description="Jobs that failed")
    last_failed_at: int | None = Field(default=None, description="UNIX timestamp (ms)")
    reasons: dict[str, int] = Field(
        default={}, description="What crawls ran into since the server started, by reason"
    )
    is_known: bool = Field(default=False, description="False if no source reads the site")
    is_local: bool = Field(default=False, description="True if the source is kept on this server")
    is_disabled: bool = Field(default=False, description="True if the source is disabled")
    disabled_here: bool = Field(
        default=False, description="True if an administrator turned it off on this server only"
    )
    disable_reason: str | None = Field(default=None, description="Reason for disabling")
    paused_until: int | None = Field(
        default=None,
        description="Until when the source is left alone after it was asked too much, UNIX timestamp (ms)",
    )


class SourceFailure(BaseModel):
    message: str = Field(..., description="The error, with addresses left out")
    count: int = Field(..., description="How many jobs failed with it")
    last_at: int = Field(..., description="When it last happened, UNIX timestamp (ms)")
    job_id: str = Field(..., description="One of those jobs")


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
        default=None,
        description="Line it is on, or None if the document has none for it",
    )
    field: str = Field(default="", description="Dotted path of the field")
    message: str = Field(..., description="What is wrong")

    def describe(self) -> str:
        where = f"line {self.line}: " if self.line else ""
        return where + (f"{self.field}: {self.message}" if self.field else self.message)


class SourceDraftRequest(BaseModel):
    url: str = Field(..., description="Address of a novel on the site")
    again: bool = Field(default=False, description="Try a site that already has a source too")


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


class PageRequest(BaseModel):
    url: str = Field(..., description="Address of any page of a site")
    render: bool = Field(default=False, description="Run the scripts of the page first")


class PageSelectRequest(PageRequest):
    selector: str = Field(..., description="CSS selector to try", min_length=1, max_length=1000)
    attr: str = Field(default="", description="Attribute to read in place of the text")


class PageMatch(BaseModel):
    tag: str = Field(..., description="Name of the element")
    text: str = Field(default="", description="Its text, or the attribute asked for")


class PageMatches(BaseModel):
    total: int = Field(default=0, description="Elements that the selector matches")
    matches: list[PageMatch] = Field(default=[], description="The first of them")
    error: str | None = Field(default=None, description="Why it could not be tried")


class PageGroup(BaseModel):
    selector: str = Field(..., description="Selects every row")
    rows: int = Field(default=0, description="How many there are")
    link_selector: str = Field(default="", description="The link in a row. Empty if it is the row")
    sample_text: str = Field(default="", description="Text of the first link")
    sample_href: str = Field(default="", description="Address of the first link")
    attributes: list[str] = Field(default=[], description="Other attributes of the link")


class PageScript(BaseModel):
    selector: str
    bytes: int = 0
    keys: list[str] = Field(default=[], description="Keys at the top of its JSON")
    row_keys: list[str] = Field(default=[], description="Keys of a row, if it is a list")
    note: str = ""


class PageHeading(BaseModel):
    selector: str
    text: str


class PageCover(BaseModel):
    selector: str
    attr: str = Field(default="", description="Attributes that hold an address")
    value: str = ""


class PagePager(BaseModel):
    selector: str
    numeric: int = Field(default=0, description="Links that are a number")
    highest: int | None = Field(default=None, description="The largest of those numbers")
    next_text: str = Field(default="", description="Text of a link to the next page")
    hint: str = Field(default="", description="How a definition could use it")


class PageDigest(BaseModel):
    """What a page offers to somebody who writes a definition for it."""

    url: str = Field(..., description="Where the page answered")
    bytes: int = 0
    lang: str = ""
    title: str = ""
    meta: dict[str, str] = Field(default={}, description="Metadata, which is read by default")
    json_ld: list[str] = Field(default=[], description="Keys of its linked data")
    data_scripts: list[PageScript] = []
    headings: list[PageHeading] = []
    covers: list[PageCover] = []
    groups: list[PageGroup] = Field(default=[], description="What repeats, the longest first")
    pagination: list[PagePager] = []
    error: str | None = Field(default=None, description="Why the page could not be read")


class SourceTrialRequest(SourceContent):
    url: str = Field(..., description="Novel to read")
    sample: int = Field(default=3, ge=1, le=10, description="Chapters to download")
    toc_pages: int | None = Field(
        default=None, ge=1, description="Pages of the chapter list to read. All if left out"
    )


class SourceSearchRequest(SourceContent):
    query: str = Field(..., description="What to search for", min_length=1, max_length=200)
    url: str = Field(default="", description="For a base, a novel of the site to search")


class TrialFinding(BaseModel):
    """What one field of a definition found."""

    field: str = Field(..., description="Dotted path of the field")
    ok: bool = Field(..., description="Whether it found anything")
    required: bool = Field(default=True, description="Whether a novel can do without it")
    detail: str = ""
    preview: str = Field(default="", description="The start of what it found")
    line: int | None = Field(default=None, description="Line of the edited document, if it has one")


class TrialChapter(BaseModel):
    id: int
    ok: bool = False
    title: str = ""
    url: str = ""
    characters: int = 0
    preview: str = ""
    error: str = ""


class SourceTrial(BaseModel):
    """What a definition made of one novel or one search, field by field."""

    ok: bool = False
    url: str = ""
    query: str | None = None
    findings: list[TrialFinding] = []
    warnings: list[str] = []
    skipped: dict[str, int] = Field(default={}, description="Rows that were left out, by stage")
    truncated: list[str] = Field(default=[], description="Stages that stopped at a limit")
    chapters: int = 0
    volumes: int = 0
    sampled: list[TrialChapter] = []
    error: str | None = None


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
