"""Chapter numbers as text, such as `1-120,122-310`, to keep what a user has read of a novel.

They are worked on as sorted ranges, so a novel with thousands of read chapters costs no more than
one with a few.
"""

from bisect import bisect_right
from collections.abc import Iterable

Ranges = list[tuple[int, int]]


def parse_ranges(text: str) -> Ranges:
    ranges: Ranges = []
    for part in filter(None, text.split(",")):
        first, _, last = part.partition("-")
        ranges.append((int(first), int(last or first)))
    return ranges


def format_ranges(ranges: Ranges) -> str:
    return ",".join(f"{a}-{b}" if a != b else f"{a}" for a, b in ranges)


def join_ranges(ranges: Iterable[tuple[int, int]]) -> Ranges:
    joined: Ranges = []
    for first, last in sorted(ranges):
        if joined and first <= joined[-1][1] + 1:
            joined[-1] = (joined[-1][0], max(last, joined[-1][1]))
        else:
            joined.append((first, last))
    return joined


def cut_ranges(ranges: Ranges, end: int) -> Ranges:
    """The part before *end*."""
    return [(first, min(last, end - 1)) for first, last in ranges if first < end]


def range_of(ranges: Ranges, serial: int) -> tuple[int, int] | None:
    i = bisect_right(ranges, serial, key=lambda item: item[0]) - 1
    return ranges[i] if i >= 0 and serial <= ranges[i][1] else None


def count_serials(ranges: Ranges) -> int:
    return sum(last - first + 1 for first, last in ranges)


def expand_ranges(ranges: Ranges) -> Iterable[int]:
    for first, last in ranges:
        yield from range(first, last + 1)


def format_serials(serials: Iterable[int]) -> str:
    return format_ranges(join_ranges((serial, serial) for serial in serials))
