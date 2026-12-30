from typing import Self

from pydantic import BaseModel, Field, HttpUrl, model_validator

from ...dao import LanguageCode, OutputFormat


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

    reuse_completed: bool = Field(
        default=True,
        description="For all_volumes, reuse a completed request when its saved inputs and files are unchanged",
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
