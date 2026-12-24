from pydantic import BaseModel, Field

from ...dao import Chapter, Job, Novel


class ReadChapterResponse(BaseModel):
    novel: Novel = Field(description="Novel details")
    chapter: Chapter = Field(description="Chapter details")
    job: Job | None = Field(description="Job details")
    content: str | None = Field(description="Chapter content")
    next_id: str | None = Field(description="Next chapter id")
    previous_id: str | None = Field(description="Previous chapter id")
    language: str | None = Field(description="Current content language code (None if original)")
    word_count: int | None = Field(description="Word count of the current content")
    translation_engine: str | None = Field(
        default=None,
        description="Translator engine that produced the current translation (None if original)",
    )
