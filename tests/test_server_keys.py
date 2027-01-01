"""The keys of the server, without which no login and no saved password can be read."""

from helpers import add_user
import pytest
import sqlmodel as sq

from lncrawl.context import ctx
from lncrawl.dao import Secret, User, UserRole
from lncrawl.services.accounts.secrets import SECRET_KEY_ID, TOKEN_KEY_ID
from lncrawl.services.system.scrubber import cleanup_tasks

KEYS = (SECRET_KEY_ID, TOKEN_KEY_ID)


def give_keys_to(user_id: str) -> None:
    with ctx.db.session() as sess:
        sess.exec(sq.update(Secret).where(sq.col(Secret.name).in_(KEYS)).values(user_id=user_id))
        sess.commit()


def read_keys_again() -> tuple[bytes, bytes]:
    """The keys as the next start has them."""
    ctx.secrets._secret_key = ctx.secrets._token_key = None
    ctx.secrets.setup_secret()
    return ctx.secrets.get_secret_key(), ctx.secrets.get_token_key()


@pytest.fixture
def former_admin() -> User:
    """The administrator of the first start, before Admin Email was changed."""
    return add_user(role=UserRole.ADMIN)


def test_the_keys_stay_when_a_former_admin_is_deleted(former_admin):
    keys = read_keys_again()
    give_keys_to(former_admin.id)
    assert read_keys_again() == keys
    ctx.users.remove(former_admin.id)
    assert read_keys_again() == keys


def test_the_keys_stay_when_their_owner_is_deleted_before_a_restart(former_admin):
    keys = read_keys_again()
    give_keys_to(former_admin.id)
    ctx.users.remove(former_admin.id)
    assert read_keys_again() == keys


def test_the_cleanup_leaves_keys_whose_owner_is_gone():
    if ctx.db.engine.dialect.name != "sqlite":
        pytest.skip("Only SQLite can hold a key without its owner")
    keys = read_keys_again()
    connection = ctx.db.engine.raw_connection()
    try:
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute("UPDATE secrets SET user_id = 'gone' WHERE name IN (?, ?)", KEYS)
        connection.commit()
        connection.execute("PRAGMA foreign_keys=ON")
    finally:
        connection.close()

    assert read_keys_again() == keys
    next(task for task in cleanup_tasks() if task.key == "leftovers").run()
    assert read_keys_again() == keys
