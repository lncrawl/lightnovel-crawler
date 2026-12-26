"""What a source may say about a novel beyond its main fields, ready to print."""

from ...dao import Novel


def translators(novel: Novel) -> list[str]:
    return _names(novel, "translators")


def novel_details(novel: Novel) -> list[tuple[str, str]]:
    """Label and value of each detail the source gave, most telling first."""
    # A crawler may keep anything in `extra`, so a value counts only in the expected shape.
    status = novel.extra.get("status")
    rows = [
        ("Status", status.capitalize() if isinstance(status, str) else ""),
        ("Also known as", ", ".join(_names(novel, "alt_titles"))),
        ("Translated by", ", ".join(translators(novel))),
    ]
    return [(label, value) for label, value in rows if value]


def _names(novel: Novel, key: str) -> list[str]:
    value = novel.extra.get(key)
    return [str(item) for item in value if item] if isinstance(value, list) else []
