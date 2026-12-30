from enum import Enum

# What members were called while a table still held their names. A member that is renamed
# after that needs nothing here.
OLD_NAMES: dict[str, dict[str, int]] = {
    "UserTier": {"BASIC": 0, "PREMIUM": 1, "VIP": 2},
}


def stored_names(enum: type[Enum]) -> dict[str, int]:
    """Every name a table may hold for a member of *enum*, with the number it becomes."""
    return {**OLD_NAMES.get(enum.__name__, {}), **{m.name: int(m.value) for m in enum}}
