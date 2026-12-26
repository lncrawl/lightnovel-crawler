from pydantic import BaseModel


class AnnouncementCreateRequest(BaseModel):
    type: str = "info"
    title: str = ""
    message: str | None = None
    is_active: bool = False


class AnnouncementUpdateRequest(BaseModel):
    title: str | None = None
    message: str | None = None
    type: str | None = None
    is_active: bool | None = None
    bump_version: bool = False
