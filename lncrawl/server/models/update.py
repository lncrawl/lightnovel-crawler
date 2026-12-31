from typing import Literal

from pydantic import BaseModel, Field


class AppUpdate(BaseModel):
    current: str = Field(description="The version that is running")
    latest: str = Field(description="The newer version")
    notes: str = Field(description="What is new in it, in Markdown")
    published_at: str | None = Field(default=None, description="When it was released")
    url: str = Field(description="The file for this system, or else the page of the release")
    size: int = Field(default=0, description="The size of that file in bytes, 0 if unknown")
    action: Literal["install", "download", "command"] = Field(
        default="download",
        description="Whether the app can install it, only link to it, or was installed with pip",
    )
    state: Literal["idle", "downloading", "ready", "starting", "failed"] = Field(
        default="idle",
        description="How far the installation is. It is `ready` while requests are running",
    )
    progress: int = Field(default=0, description="How much is downloaded, in percent")
    running: int = Field(default=0, description="How many jobs closing the app would stop")
    error: str | None = Field(default=None, description="Why the download failed")
