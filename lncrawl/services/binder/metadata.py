from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ...core.models import NOVEL_METADATA_FIELDS


@dataclass
class NovelMetadata:
    status: str | None = None
    alternative_titles: list[str] = field(default_factory=list)
    genres: list[str] = field(default_factory=list)
    translators: list[str] = field(default_factory=list)
    editors: list[str] = field(default_factory=list)
    original_publisher: str = ""
    english_publisher: str = ""
    edition: str = ""
    is_adult: bool | None = None
    novelupdates_url: str = ""


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _optional_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _text_list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        return []
    result: list[str] = []
    for item in value:
        text = str(item).strip() if item is not None else ""
        if text:
            result.append(text)
    return result


def get_metadata(extra: Mapping[str, Any] | None) -> NovelMetadata:
    """Read the extra metadata fields from a stored novel's extra mapping."""
    values: Mapping[str, Any] = extra if isinstance(extra, dict) else {}
    raw = {name: values.get(name) for name in NOVEL_METADATA_FIELDS}
    return NovelMetadata(
        status=_text(raw.get("status")) or None,
        alternative_titles=_text_list(raw.get("alternative_titles")),
        genres=_text_list(raw.get("genres")),
        translators=_text_list(raw.get("translators")),
        editors=_text_list(raw.get("editors")),
        original_publisher=_text(raw.get("original_publisher")),
        english_publisher=_text(raw.get("english_publisher")),
        edition=_text(raw.get("edition")),
        is_adult=_optional_bool(raw.get("is_adult")),
        novelupdates_url=_text(raw.get("novelupdates_url")),
    )
