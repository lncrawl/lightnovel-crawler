from alembic import op
import sqlalchemy as sa


def drop_spare_index(table: str, name: str) -> None:
    """Drop the index that a downgrade made on MySQL to keep a foreign key served.

    MySQL wants an index for each foreign key. The one it makes itself goes away without a
    word as soon as another index serves the key, so the downgrade that drops that other one
    has to make an index first. That one is not MySQL's own any more: it would stay after
    the next upgrade, as an index the models do not have.
    """
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return
    if any(index["name"] == name for index in sa.inspect(bind).get_indexes(table)):
        op.drop_index(name, table_name=table)
