"""What stored content came from, and whether that makes it out of date.

**Staleness needs positive evidence.** A version is also a cache key: stored chapters are
re-downloaded when it changes. Most libraries hold content from the Python crawlers that the
definitions replaced. Their versions say nothing about a definition, and comparing the two would
make every such library look stale at once, with nothing about the symptom pointing here. So each
stamp names the kind of crawler beside its version, and only two of a kind are compared.
"""

from collections.abc import Mapping
from typing import Any

__all__ = [
    "LEGACY",
    "SPEC",
    "stamp",
    "stored_version",
    "is_stale",
    "is_current",
]

#: A definition from the definitions repository.
SPEC = "spec"

#: Anything else. The Python crawlers are gone, but what they stored is not, and it carries this
#: name or none at all. What is read from a site without a definition gets it too.
LEGACY = "legacy"

#: Where a stamp records what produced some stored content.
VERSION_KEY = "crawler_version"
TIER_KEY = "crawler_tier"


def stamp(extra: Mapping[str, Any] | None, version: Any, tier: str) -> dict[str, Any]:
    """Record what produced this content, alongside whatever else *extra* holds."""
    out: dict[str, Any] = dict(extra or {})
    out[VERSION_KEY] = None if version is None else str(version)
    out[TIER_KEY] = tier
    return out


def stored_version(extra: Mapping[str, Any] | None) -> str | None:
    """The version stamped on stored content, as a string, or None when there is none.

    Older content was stamped with an integer, so this normalises rather than assuming. Reading
    it as a string is what lets the value become a digest without a comparison silently failing
    for every chapter ever stored.
    """
    if not extra:
        return None
    value = extra.get(VERSION_KEY)
    if value is None or value == "":
        return None
    return str(value)


def stored_tier(extra: Mapping[str, Any] | None) -> str:
    """The tier stamped on stored content. Content stamped before tiers existed is legacy."""
    if not extra:
        return LEGACY
    return str(extra.get(TIER_KEY) or LEGACY)


def is_stale(extra: Mapping[str, Any] | None, version: Any, tier: str) -> bool:
    """Whether stored content was produced by something other than this crawler.

    Deliberately conservative. It answers True only with evidence: the same tier, both versions
    known, and different. Anything else is "unknown", and unknown must not invalidate, because
    a needless re-download of a whole library is far worse than serving one stale chapter.
    """
    if stored_tier(extra) != tier:
        # The host moved tiers. Equivalence was verified before the spec was adopted, so the
        # content is fine and re-downloading it would be pure cost.
        return False

    stored = stored_version(extra)
    if stored is None:
        return False
    if version is None:
        return False
    return stored != str(version)


def is_current(extra: Mapping[str, Any] | None, version: Any, tier: str) -> bool:
    """Whether stored content is known to come from this crawler: the same tier and version.

    Not the opposite of `is_stale`, which also answers False where nothing is known.
    """
    if version is None or stored_tier(extra) != tier:
        return False
    return stored_version(extra) == str(version)
