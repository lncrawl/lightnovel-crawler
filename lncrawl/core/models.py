from datetime import date, datetime
from typing import Any

from pydantic import BaseModel

__all__ = [
    "Novel",
    "Volume",
    "Chapter",
    "SearchResult",
    "CombinedSearchResult",
]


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
        elif isinstance(v, _Model):
            out = v.get_original()
            out["extra"] = v.get_extras()
            return _json_safe(out, _seen)
        elif isinstance(v, dict):
            out = {}
            for k, val in v.items():
                if callable(val) or (isinstance(k, str) and k.startswith("__")):
                    continue
                safe = _json_safe(val, _seen)
                if safe or isinstance(safe, (int, float, bool)):
                    out[k] = safe
            return out
        else:
            return str(v)
    finally:
        _seen.discard(vid)


class _Model(dict[str, Any]):
    """A dict whose keys are its attributes too, which is how crawlers read and set them."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError:
            # What `getattr` with a default, `hasattr` and `copy` expect of a missing one.
            raise AttributeError(
                f"{type(self).__name__!r} object has no attribute {name!r}"
            ) from None

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value

    def __delattr__(self, name: str) -> None:
        try:
            del self[name]
        except KeyError:
            raise AttributeError(
                f"{type(self).__name__!r} object has no attribute {name!r}"
            ) from None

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


class SearchResult(_Model):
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


class CombinedSearchResult(_Model):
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


class Chapter(_Model):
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


class Volume(_Model):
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


class Novel(_Model):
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
        super().__init__(**kwargs)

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
