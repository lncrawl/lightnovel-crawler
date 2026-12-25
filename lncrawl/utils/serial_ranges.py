"""Chapter numbers as text, such as `1-120,122-310`, to keep what a user has read of a novel."""

from collections.abc import Iterable


def parse_serials(text: str) -> set[int]:
    serials: set[int] = set()
    for part in filter(None, text.split(",")):
        first, _, last = part.partition("-")
        serials.update(range(int(first), int(last or first) + 1))
    return serials


def format_serials(serials: Iterable[int]) -> str:
    parts: list[str] = []
    first = last = None
    for serial in [*sorted(set(serials)), None]:
        if last is not None and serial == last + 1:
            last = serial
            continue
        if last is not None:
            parts.append(f"{first}-{last}" if last != first else f"{first}")
        first = last = serial
    return ",".join(parts)
