from typing import Any

import sqlalchemy as sa
from sqlmodel.sql.sqltypes import AutoString


def exact_text(length: int = 255) -> Any:
    """Text in which `a` and `A` differ, as they do in every database but MySQL.

    An index on it holds *length* letters there, 768 at most.
    """
    return AutoString().with_variant(sa.String(length, collation="utf8mb4_bin"), "mysql")
