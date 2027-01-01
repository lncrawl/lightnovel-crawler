"""What the `login` hook of a definition says about signing in to its site.

The hook alone knows what it takes for a login, so its file may have these beside it, for this
application. None of it is part of the format, which leaves how a login reaches a hook to the
application.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import json
from typing import NamedTuple

__all__ = [
    "BROWSER_LOGIN",
    "CHECK_LOGIN",
    "CREDENTIALS",
    "LOGIN_FORM",
    "BrowserLoginPage",
    "LoginForm",
]

#: The key in a hook's `ctx.state` under which a login is given: `username` and `password`.
CREDENTIALS = "credentials"

#: The names that the file of a hook may have: a `BrowserLoginPage`, a `LoginForm`, and a function
#: that asks the site whether a login works.
BROWSER_LOGIN = "BROWSER_LOGIN"
LOGIN_FORM = "LOGIN_FORM"
CHECK_LOGIN = "check_login"


class BrowserLoginPage(NamedTuple):
    """Where a person signs in to a site, and what of it is the login."""

    url: str
    #: The username that the hook expects with it.
    username: str
    #: The cookie whose value is the password of the login.
    cookie: str = ""
    #: For a site that keeps its login in local storage: how the key starts, and the name of the
    #: password in the JSON that is kept under it.
    storage: str = ""
    field: str = ""
    #: For a site that keeps the password there as it is, not in JSON: the whole key. Not `storage`
    #: without a `field`, for which an older version opens a window and then finds no login.
    storage_key: str = ""

    @property
    def in_local_storage(self) -> bool:
        return bool(self.storage or self.storage_key)

    def password(self, cookies: Mapping[str, str], local_storage: Mapping[str, str]) -> str:
        """The login in what a browser window left, or nothing when nobody signed in."""
        if self.storage_key:
            return local_storage.get(self.storage_key, "")
        if not self.storage:
            return cookies.get(self.cookie, "")
        for key, value in local_storage.items():
            if key.startswith(self.storage):
                try:
                    return str(json.loads(value)[self.field] or "")
                except (ValueError, KeyError, TypeError):
                    continue
        return ""


@dataclass(frozen=True)
class LoginForm:
    """What to ask for, where the site has another meaning for a username and a password."""

    #: What the password is, such as an access token.
    password: str = ""
    #: Where to find it.
    help: str = ""
    #: What to know before using the login, such as what it spends.
    note: str = ""
    #: The only usernames that the hook takes, each with what it does.
    usernames: Mapping[str, str] = field(default_factory=dict)
