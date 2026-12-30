from typing import Self

from pydantic import BaseModel, Field, HttpUrl, model_validator

from ...dao import JobPriority, JobStatus, JobType, LanguageCode, OutputFormat


class JobBulkRequest(BaseModel):
    """Which requests an action is for. A field left out matches any."""

    user_id: str | None = Field(default=None, description="Only the requests of this user")
    domain: str | None = Field(default=None, description="Only the requests for this source")
    type: JobType | None = Field(default=None, description="Only the requests of this type")
    status: JobStatus | None = Field(default=None, description="Only the requests in this status")


class JobPriorityRequest(BaseModel):
    priority: JobPriority = Field(description="The priority to give the request")


class QueueGroup(BaseModel):
    """The requests of one user, one source or one type."""

    key: str = Field(description="User id, source domain, or number of the job type")
    label: str = Field(description="Name to show for it")
    detail: str | None = Field(default=None, description="More to tell it by, such as an email")
    open: int = Field(default=0, description="Requests that are not finished")
    failed: int = Field(default=0, description="Requests that failed lately and were not retried")


class QueueStatus(BaseModel):
    running: bool = Field(description="True if the scheduler is started")
    paused: bool = Field(description="True if the runners take no new job")
    held: int = Field(description="Jobs the runners hold right now")
    pending: int = Field(default=0, description="Requests waiting for a runner")
    active: int = Field(default=0, description="Requests that have started")
    failed: int = Field(default=0, description="Requests that failed lately and were not retried")
    hours: int = Field(description="How far back a failure counts as lately")
    by_user: list[QueueGroup] = Field(default=[])
    by_domain: list[QueueGroup] = Field(default=[])
    by_type: list[QueueGroup] = Field(default=[])


class FetchNovelsRequest(BaseModel):
    urls: list[HttpUrl] = Field(description="List of urls to fetch")
    full: bool = Field(default=False, description="To fetch all contents")


class FetchLibraryRequest(BaseModel):
    library_id: str = Field(description="The library id")
    full: bool = Field(default=False, description="To fetch all contents")


class FetchVolumesRequest(BaseModel):
    volumes: list[str] = Field(description="List of volume ids to fetch")


class FetchChaptersRequest(BaseModel):
    chapters: list[str] = Field(description="List of chapter ids to fetch")


class FetchImagesRequest(BaseModel):
    images: list[str] = Field(description="List of image ids to fetch")


class MakeArtifactsRequest(BaseModel):
    novel_id: str = Field(description="The novel id")
    formats: list[OutputFormat] = Field(description="List of formats")
    language: LanguageCode | None = Field(default=None, description="Target language code")
    volume: int | None = Field(
        default=None,
        description="Volume serial number to build a single-volume artifact; "
        "omit to build the whole novel",
    )
    volumes: list[int] | None = Field(
        default=None,
        min_length=1,
        description="Build a separate artifact for each selected volume serial number",
    )
    all_volumes: bool = Field(
        default=False,
        description="Build a separate artifact for each volume with downloaded chapters",
    )

    @model_validator(mode="after")
    def validate_volume_scope(self) -> Self:
        if sum((self.volume is not None, self.volumes is not None, self.all_volumes)) > 1:
            raise ValueError("Choose only one of volume, volumes, or all_volumes")
        return self


class TranslateNovelsRequest(BaseModel):
    novel_ids: list[str] = Field(description="List of novel ids to translate")
    language: LanguageCode = Field(description="Target language code")
    full: bool = Field(default=False, description="Also translate all volumes and chapters")


class TranslateVolumesRequest(BaseModel):
    volumes: list[str] = Field(description="List of volume ids to translate")
    language: LanguageCode = Field(description="Target language code")


class TranslateChaptersRequest(BaseModel):
    chapters: list[str] = Field(description="List of chapter ids to translate")
    language: LanguageCode = Field(description="Target language code")


class FetchMissingChaptersRequest(BaseModel):
    novel_id: str = Field(description="The novel id")


class FetchLatestRequest(BaseModel):
    novel_id: str = Field(description="The novel id")


class SearchSourceRequest(BaseModel):
    query: str = Field(description="Search query", min_length=2, max_length=50)
    domain: str | None = Field(default=None, description="Search in a specific source only")
