from typing import Literal

from pydantic import BaseModel, Field


class StorageNovel(BaseModel):
    id: str = Field(description="Novel ID, which is also the name of its folder")
    title: str | None = Field(default=None, description="None for a folder that has no novel")
    chapters: int = Field(default=0, description="Bytes of chapter bodies")
    images: int = Field(default=0, description="Bytes of chapter images")
    artifacts: int = Field(default=0, description="Bytes of e-book files")
    other: int = Field(default=0, description="Bytes of everything else, such as the cover")
    total: int = Field(default=0, description="Bytes of the whole folder")


class StorageUser(BaseModel):
    id: str = Field(description="User ID")
    name: str | None = Field(default=None, description="Full name")
    email: str = Field(description="User Email")
    artifacts: int = Field(description="How many e-book files the user made")
    size: int = Field(description="Bytes of those files")


class StorageMeasure(BaseModel):
    measured_at: int = Field(description="UNIX timestamp (ms)")
    novels: int = Field(description="How many novel folders there are")
    chapters: int = Field(description="Bytes of chapter bodies")
    images: int = Field(description="Bytes of chapter images")
    artifacts: int = Field(description="Bytes of e-book files")
    other: int = Field(description="Bytes of everything else in the novel folders")
    total: int = Field(description="Bytes of all novel folders")
    largest: list[StorageNovel] = Field(description="The novels that take the most space")


class StorageProgress(BaseModel):
    done: int = Field(description="How many novel folders are measured")
    total: int = Field(description="How many there are")
    measure: StorageMeasure = Field(description="What the measured ones add up to")


CleanupKey = Literal[
    "folders",
    "requests",
    "steps",
    "stuck",
    "activity",
    "history",
    "invitations",
    "accounts",
]


class StorageCleanupRun(BaseModel):
    at: int = Field(description="UNIX timestamp (ms) of its end")
    count: int = Field(description="How many records it took")
    failed: bool = Field(default=False, description="Whether it stopped with an error")


class StorageCleanup(BaseModel):
    key: str = Field(description="Name of the task")
    title: str = Field(description="What it cleans, in a few words")
    description: str = Field(description="Which records it takes, and what stays")
    count: int = Field(description="How many records it would take now")
    last_run: StorageCleanupRun | None = Field(
        default=None,
        description="How it went last, None before the first time",
    )


class StorageOverview(BaseModel):
    disk_total: int = Field(description="Bytes of the disk that holds the data folder")
    disk_used: int = Field(description="Bytes in use on that disk, by anything")
    disk_free: int = Field(description="Bytes free on that disk")
    artifact_count: int = Field(description="How many e-book files are recorded")
    artifact_size: int = Field(description="Bytes of the recorded e-book files")
    by_user: list[StorageUser] = Field(description="The users whose e-book files take the most")
    measuring: bool = Field(description="Whether the novel folders are being measured now")
    progress: StorageProgress | None = Field(
        default=None,
        description="How far the measurement that is going on has come",
    )
    cleaning: bool = Field(description="Whether a cleanup is running now")
    measure: StorageMeasure | None = Field(
        default=None,
        description="The last measurement of the novel folders, None before the first",
    )
