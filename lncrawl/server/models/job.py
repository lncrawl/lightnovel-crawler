from pydantic import BaseModel, Field, HttpUrl

from ...dao import JobStatus, JobType, LanguageCode, OutputFormat


class JobBulkRequest(BaseModel):
    """Which requests an action is for. A field left out matches any."""

    user_id: str | None = Field(default=None, description="Only the requests of this user")
    domain: str | None = Field(default=None, description="Only the requests for this source")
    type: JobType | None = Field(default=None, description="Only the requests of this type")
    status: JobStatus | None = Field(default=None, description="Only the requests in this status")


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
