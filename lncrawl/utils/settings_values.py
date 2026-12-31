"""The value of a setting: how it is stored as JSON, and what a setter refuses.

The settings page draws a plain field from the type of a setting, so nothing before the setter
stops a wrong value. One that is saved would only show where it is used, such as in the scraper,
which then fails for every source at once.
"""

from datetime import datetime
from decimal import Decimal
import json
from typing import Any, TypeVar, cast
from urllib.parse import urlsplit

T = TypeVar("T")
N = TypeVar("N", int, float)

_BOOLEANS = {
    "true": True,
    "yes": True,
    "1": True,
    "false": False,
    "no": False,
    "0": False,
}


def serialize(value: object) -> Any:
    """*value* as JSON can hold it."""
    if isinstance(value, (str, int, float, bool, type(None))):
        return value
    if isinstance(value, (list, tuple, set)):
        return [serialize(x) for x in value]
    if isinstance(value, dict):
        return {k: serialize(v) for k, v in value.items()}
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return str(value)  # fallback for unknown types


def deserialize(value: Any, kind: type[T]) -> T:
    """*value* as a *kind*, from the settings file, the settings page or the command line."""
    if value is None:
        return cast(T, None)
    if kind is bool and isinstance(value, str):
        # From the command line. Any text at all would count as true.
        if value.strip().lower() not in _BOOLEANS:
            raise ValueError(f"{value!r} is neither true nor false")
        return cast(T, _BOOLEANS[value.strip().lower()])
    if kind in (str, int, float, bool):
        return kind(value)  # type: ignore
    if kind == Decimal:
        return cast(T, Decimal(value))
    if kind == datetime:
        return cast(T, datetime.fromisoformat(value))
    if kind in (list, tuple, set):
        items = json.loads(value) if isinstance(value, str) else value
        return cast(T, kind(items))  # type: ignore
    if kind is dict:
        return cast(T, json.loads(value) if isinstance(value, str) else value)
    return cast(T, value)


def at_least(name: str, value: N, minimum: N) -> N:
    """*value*, unless it is below *minimum*."""
    if value is None or value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


def one_of(name: str, value: str, allowed: tuple[str, ...]) -> str:
    """*value* in small letters, if it is one of *allowed*."""
    chosen = (value or "").strip().lower()
    if chosen not in allowed:
        raise ValueError(f"{name} must be one of: {', '.join(allowed)}")
    return chosen


def web_address(name: str, value: str) -> str:
    """*value* without spaces around it, if it is the address of a website or blank."""
    address = (value or "").strip()
    parts = urlsplit(address)
    if address and (parts.scheme not in ("http", "https") or not parts.hostname):
        raise ValueError(f"{name} must start with http:// or https://, or be blank")
    return address
