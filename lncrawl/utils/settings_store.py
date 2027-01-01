"""What keeps the settings in a JSON file. `config.py` defines which ones there are.

A `SettingsStore` has a `Section` for each group of settings, as a cached property. A setting is a
property of its section, with the name of its key in the file. The getter knows the default, and the
setter checks a value.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from functools import cached_property
import json
import logging
from pathlib import Path
from typing import Any, TypeVar

from .file_tools import when_free, write_if_changed
from .settings_values import deserialize, serialize

T = TypeVar("T")

logger = logging.getLogger(__name__)

#: Where the file keeps what it holds of settings that are gone.
_DEPRECATED = "__deprecated__"


class Sensitive:
    """Use with `typing.Annotated` on the return type of a setting.

    The settings page shows such a value masked, and the admin API lists it with `sensitive=True`.
    """


class Hidden:
    """Use with `typing.Annotated` on the return type of a setting.

    The settings page leaves it out. For a value that its fields cannot edit, such as a list of
    records, which would otherwise be offered as JSON text and needs a screen of its own instead.
    """


class SettingsStore:
    def __init__(self) -> None:
        self.config_file: Path | None = None
        self._data: dict[str, Any] = {}
        _fill_in(self)
        self._defaults = deepcopy(self._data)

    def open(self, file: Path) -> None:
        """Read *file*, and use it from now on. It is made with the defaults when it is missing.

        Raises `SettingsProblem` when the file cannot be read. With the default settings the app
        would go on with another database, and look as if the library was gone.
        """
        if file == self.config_file:
            return

        if file.is_file():
            try:
                # Some editors on Windows put a mark at the start of the file
                source = json.loads(when_free(lambda: file.read_text(encoding="utf-8-sig")))
                assert isinstance(source, dict)

                self.config_file = None
                self._data = deepcopy(self._defaults)
                old_deprecated = source.pop(_DEPRECATED, {})
                new_deprecated = _update(self._data, source)
                _merge(new_deprecated, old_deprecated)

                if new_deprecated:
                    self._data[_DEPRECATED] = new_deprecated
            except Exception as e:
                # Not at the top, as it loads the scraper, which not every command needs
                from ..exceptions import SettingsProblem

                logger.debug("Failed to load the settings", exc_info=True)
                raise SettingsProblem(
                    f"The settings file '{file}' cannot be read: {str(e) or 'it holds no settings'}."
                ) from e

        self.config_file = file
        logger.info(f"Config file: {file}")

        self.save()

    def save(self) -> None:
        """Raises `SettingsProblem` when the file cannot be written."""
        if not self.config_file:
            return
        try:
            write_if_changed(self.config_file, json.dumps(self._data, indent=2, ensure_ascii=False))
        except OSError as e:
            from ..exceptions import SettingsProblem

            raise SettingsProblem(
                f"The settings file '{self.config_file}' cannot be written: {e.strerror or e}."
            ) from e

    def get(self, section: str, key: str, default: T | Callable[[], T] | None = None) -> Any:
        sub: dict = self._data.setdefault(section, {})
        if key not in sub:
            value = default() if callable(default) else default
            if value is None:
                raise ValueError(f"{section}.{key} is not set")
            sub[key] = serialize(value)
        return deserialize(sub[key], type(sub[key]))

    def set(self, section: str, key: str, value: Any) -> None:
        sub: dict = self._data.setdefault(section, {})
        if sub.get(key) is not None:
            value = deserialize(value, type(sub[key]))
        sub[key] = serialize(value)
        self.save()

    def holder_of(self, section: str, key: str) -> str | None:
        """The name of the `Section` with the setting that the file has as *section*.*key*."""
        for name, attr in vars(type(self)).items():
            if isinstance(attr, cached_property):
                holder = getattr(self, name)
                if holder.section == section and isinstance(
                    getattr(type(holder), key, None), property
                ):
                    return name
        return None


class Section:
    """A group of settings. *section* names the object in the file that holds them."""

    section: str

    def __init__(self, parent: SettingsStore) -> None:
        self.root = parent
        if not self.section:
            raise ValueError(f"section is not defined for {self}")

    def _get(self, key: str, default: T | Callable[[], Any]) -> T:
        return self.root.get(self.section, key, default)

    def _set(self, key: str, value: Any) -> None:
        self.root.set(self.section, key, value)


def _fill_in(obj: object) -> None:
    """Read each setting once, so that the store holds the default of them all.

    They are not set, or a value from the environment would end up in the file.
    """
    for name in dir(obj):
        if name.startswith("_"):
            continue
        attr = getattr(type(obj), name, None)
        if isinstance(attr, property) and attr.fset:
            getattr(obj, name)
        elif isinstance(attr, cached_property):
            value = getattr(obj, name)
            if isinstance(value, Section):
                _fill_in(value)


def _merge(target: dict, source: dict) -> None:
    """Merge source into target, overriding existing values."""
    for key, value in source.items():
        if isinstance(target.get(key), dict) and isinstance(value, dict):
            _merge(target[key], value)
        else:
            target[key] = value


def _update(target: dict, source: dict) -> dict:
    """Update target with source, returning deprecated values."""
    deprecated = {}
    for key, value in source.items():
        if key in target:
            if isinstance(target[key], dict) and isinstance(value, dict):
                inner = _update(target[key], value)
                if inner:
                    deprecated[key] = inner
            elif type(value) is type(target[key]):
                target[key] = value
            elif type(value) is int and type(target[key]) is float:
                target[key] = float(value)
            else:
                deprecated[key] = value
        else:
            deprecated[key] = value
    return deprecated
