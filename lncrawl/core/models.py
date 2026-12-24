from datetime import date, datetime
from enum import Enum
from typing import Any

from box import Box
from pydantic import BaseModel

__all__ = [
    "NOVEL_METADATA_FIELDS",
    "NovelStatus",
    "parse_status",
    "Novel",
    "Volume",
    "Chapter",
    "SearchResult",
    "CombinedSearchResult",
]


NOVEL_METADATA_FIELDS = (
    "status",
    "alternative_titles",
    "genres",
    "translators",
    "editors",
    "original_publisher",
    "english_publisher",
    "edition",
    "is_adult",
    "novelupdates_url",
)


class NovelStatus(str, Enum):
    unknown = "Unknown"
    ongoing = "Ongoing"
    completed = "Completed"
    hiatus = "Hiatus"
    cancelled = "Cancelled"


_STATUS_WORDS = {
    "ongoing": NovelStatus.ongoing,
    "on going": NovelStatus.ongoing,
    "releasing": NovelStatus.ongoing,
    "translating": NovelStatus.ongoing,
    "in_progress": NovelStatus.ongoing,
    "in progress": NovelStatus.ongoing,
    "publishing": NovelStatus.ongoing,
    "serializing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "finished": NovelStatus.completed,
    "end": NovelStatus.completed,
    "ended": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "on hold": NovelStatus.hiatus,
    "on-hold": NovelStatus.hiatus,
    "paused": NovelStatus.hiatus,
    "inactive": NovelStatus.hiatus,
    "cancelled": NovelStatus.cancelled,
    "canceled": NovelStatus.cancelled,
    "discontinued": NovelStatus.cancelled,
    "abandoned": NovelStatus.cancelled,
    "unknown": NovelStatus.unknown,
}


def parse_status(text: str | None) -> str | None:
    """Map a status label from a source to a NovelStatus value, or None if unknown."""
    if isinstance(text, NovelStatus):
        return text.value
    if not isinstance(text, str):
        return None
    key = " ".join(text.strip().lower().split())
    status = _STATUS_WORDS.get(key)
    return status.value if status is not None else None


_keys_ = "__model_keys__"


def _json_safe(v: Any, _seen: set[int] | None = None) -> Any:
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if isinstance(v, (datetime, date)):
        return v.isoformat()

    # Ids on the current path, to stop at a cycle. Never shared between calls: two threads
    # serialising the same object would each read the other's progress as a cycle.
    if _seen is None:
        _seen = set()
    vid = id(v)
    if vid in _seen:
        return None
    _seen.add(vid)

    try:
        if isinstance(v, (list, tuple, set, frozenset)):
            return [_json_safe(i, _seen) for i in v]
        elif isinstance(v, BaseModel):
            return v.model_dump()
        elif isinstance(v, _ModelBox):
            out = v.get_original()
            out["extra"] = v.get_extras()
            return _json_safe(out, _seen)
        elif isinstance(v, Box):
            return _json_safe(v.to_dict(), _seen)
        elif isinstance(v, dict):
            out = {}
            for k, val in v.items():
                if callable(val) or k.startswith("__"):
                    continue
                safe = _json_safe(val, _seen)
                if safe or isinstance(safe, (int, float, bool)):
                    out[k] = safe
            return out
        else:
            return str(v)
    finally:
        _seen.discard(vid)


class _ModelBox(Box):
    def __new__(cls, *args: Any, **kwargs: Any):
        obj = super().__new__(cls, *args, **kwargs)
        existing = obj._box_config.get("box_intact_types", ())
        if _ModelBox not in existing:
            obj._box_config["box_intact_types"] = existing + (_ModelBox,)
        return obj

    def __init__(self, **kwargs: Any) -> None:
        _original = list(self.keys())
        self[_keys_] = _original
        self.update(**kwargs)

    def to_dict(self) -> dict:
        return _json_safe(self)

    def get_original(self) -> dict[str, Any]:
        if _keys_ not in self:
            return {}
        return {k: self[k] for k in self[_keys_]}

    def get_extras(self) -> dict[str, Any]:
        keys = set(self.keys())
        if _keys_ not in keys:
            return {}
        keys -= set(self[_keys_])
        keys.discard(_keys_)
        return {k: self[k] for k in keys}


class SearchResult(_ModelBox):
    def __init__(
        self,
        title: str,
        url: str,
        info: str = "",
        **kwargs: Any,
    ) -> None:
        self.title = str(title)
        self.url = str(url)
        self.info = str(info)
        super().__init__(**kwargs)


class CombinedSearchResult(_ModelBox):
    def __init__(
        self,
        id: str,
        title: str,
        novels: list[SearchResult] | None = None,
        **kwargs: Any,
    ) -> None:
        self.id = id
        self.title = str(title)
        self.novels = novels or []
        super().__init__(**kwargs)


class Chapter(_ModelBox):
    def __init__(
        self,
        id: int,
        url: str = "",
        title: str = "",
        volume: int | None = None,
        body: str | None = None,
        images: dict[str, str] | None = None,
        success: bool = False,
        crawler_version: str | None = None,
        **kwargs: Any,
    ) -> None:
        self.id = id
        self.url = url
        self.title = title
        self.volume = volume
        self.body = body
        self.images = images or {}
        self.success = success
        self.crawler_version = crawler_version
        super().__init__(**kwargs)


class Volume(_ModelBox):
    def __init__(
        self,
        id: int,
        title: str = "",
        chapters: int = 0,
        crawler_version: str | None = None,
        **kwargs: Any,
    ) -> None:
        self.id = id
        self.title = title
        self.chapters = chapters
        self.crawler_version = crawler_version
        super().__init__(**kwargs)


class Novel(_ModelBox):
    def __init__(
        self,
        url: str,
        title: str = "",
        cover_url: str = "",
        volumes: list[Volume] | None = None,
        chapters: list[Chapter] | None = None,
        author: str = "",
        synopsis: str = "",
        tags: list[str] | None = None,
        language: str | None = None,
        is_manga: bool | None = None,
        is_mtl: bool | None = None,
        is_rtl: bool | None = None,
        crawler_version: str | None = None,
        status: str | None = None,
        alternative_titles: list[str] | None = None,
        genres: list[str] | None = None,
        translators: list[str] | None = None,
        editors: list[str] | None = None,
        original_publisher: str = "",
        english_publisher: str = "",
        edition: str = "",
        is_adult: bool | None = None,
        novelupdates_url: str = "",
        **kwargs: Any,
    ) -> None:
        self.crawler_version = crawler_version
        self.url = url
        self.title = title
        self.cover_url = cover_url
        self.author = author
        self.language = language
        self.is_manga = is_manga
        self.is_mtl = is_mtl
        self.is_rtl = is_rtl
        self.tags = tags or []
        self.synopsis = synopsis
        self.volumes = volumes or []
        self.chapters = chapters or []
        self.status = status
        self.alternative_titles = alternative_titles or []
        self.genres = genres or []
        self.translators = translators or []
        self.editors = editors or []
        self.original_publisher = original_publisher
        self.english_publisher = english_publisher
        self.edition = edition
        self.is_adult = is_adult
        self.novelupdates_url = novelupdates_url
        super().__init__(**kwargs)

    def get_metadata(self) -> dict[str, Any]:
        """Return the non-empty source metadata fields for persistence."""
        metadata: dict[str, Any] = {}
        for field in NOVEL_METADATA_FIELDS:
            value = self.get(field)
            if field == "is_adult":
                if value is not None:
                    metadata[field] = value
            elif value:
                metadata[field] = value
        return metadata

    def add_volume(
        self,
        id: int | None = None,
        title: str = "",
        **kwargs: Any,
    ) -> Volume:
        if id is None:
            id = len(self.volumes) + 1
        volume = Volume(
            id=id,
            title=title,
            crawler_version=self.crawler_version,
            **kwargs,
        )
        self.volumes.append(volume)
        return volume

    def add_chapter(
        self,
        id: int | None = None,
        url: str = "",
        title: str = "",
        volume: int | None = None,
        **kwargs: Any,
    ) -> Chapter:
        if id is None:
            id = len(self.chapters) + 1
        chapter = Chapter(
            id=id,
            url=url,
            title=title,
            volume=volume,
            crawler_version=self.crawler_version,
            **kwargs,
        )
        self.chapters.append(chapter)
        return chapter
