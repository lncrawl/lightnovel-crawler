from typing import Literal

from pydantic import BaseModel, Field


class LoginData(BaseModel):
    username: str = Field(..., description="Username or email")
    password: str = Field(
        default="",
        description="Password or token. Empty to use the one you have saved for this site",
    )


class SiteLogin(BaseModel):
    """A user's login of a site, used only for that user's downloads.

    The password never leaves the server.
    """

    username: str = Field(..., description="Username or email")
    saved_at: int = Field(..., description="When it was saved (UNIX ms)")
    in_use: bool = Field(..., description="True for the one that downloads use")


class LoginChoice(BaseModel):
    """A username that a site gives a meaning of its own, such as a mode of its login."""

    username: str
    label: str = Field(..., description="What a login with this username does")


class SignInPage(BaseModel):
    """Where to sign in to a site, and what the browser extension reads there as the login."""

    url: str
    cookie: str = Field(default="", description="The cookie whose value is the login")
    storage: str = Field(default="", description="How the key in local storage starts")
    field: str = Field(default="", description="The name of the login in the JSON of that key")
    storage_key: str = Field(
        default="",
        description="The whole key in local storage, where the login is kept as it is",
    )


class LoginSite(BaseModel):
    """A site that can use a login, and the logins that a user has for it."""

    host: str = Field(..., description="The site, such as `example.com`")
    url: str
    language: str = Field(default="", description="2 letter language code")
    can_login: bool = Field(
        default=False,
        description="False if the site is turned off or has no login step now",
    )
    can_test: bool = Field(default=False, description="True if a login can be tested")
    password_label: str = Field(default="", description="What the password is, if not a password")
    help: str = Field(default="", description="Where to find the password")
    note: str = Field(default="", description="What to know before using a login of it")
    choices: list[LoginChoice] = Field(
        default=[], description="The only usernames it takes. Empty if any will do"
    )
    sign_in: SignInPage | None = Field(
        default=None,
        description="For the browser extension. None if the login has to be entered by hand",
    )
    logins: list[SiteLogin] = Field(default=[], description="Yours, of which one is in use")


class LoginTest(BaseModel):
    works: bool = Field(..., description="True if the site took the login")
    message: str = Field(default="", description="Why it did not")
    needs_person: bool = Field(
        default=False,
        description="True if the site first checks that you are a person, and a browser window"
        " can be opened for you to pass that. Test again with `window` to open it",
    )


class BrowserLogin(BaseModel):
    """A sign-in in a browser window on the machine the app runs on, and how it went."""

    host: str = Field(..., description="The site it is for, such as `example.com`")
    status: Literal["waiting", "saved", "failed", "cancelled"] = Field(
        ..., description="`waiting` while the window is open"
    )
    error: str = Field(default="", description="Why it failed")


class BrowserSites(BaseModel):
    sites: list[str] = Field(
        default=[],
        max_length=1000,
        description="The sites that the user lets this browser open, such as `https://example.com`",
    )


class BrowserErrand(BaseModel):
    """A page that a user's browser should open for a download of that user."""

    id: str
    url: str
    accept: str = Field(..., description="The `Accept` header to ask with")


class BrowserNews(BaseModel):
    enabled: bool = Field(..., description="False while User Browsers is off. Do not ask again")
    errand: BrowserErrand | None = None
    wanted: list[str] = Field(
        default=[],
        description="Sites that refused this server, and that the browser may not open yet",
    )


class BrowserPage(BaseModel):
    """What a user's browser got for an errand."""

    status: int = Field(default=0, ge=0, le=599)
    url: str = Field(default="", description="Where it ended, after redirects")
    headers: dict[str, str] = {}
    body: str = Field(default="", max_length=28_000_000, description="In base64")
    error: str = Field(default="", max_length=500, description="Why there is no page")


class ProxyItem(BaseModel):
    """One configured proxy, and what it is doing right now.

    Configuration and health together because they answer one question — an operator
    looking at a proxy wants to know whether it is working, and a proxy that has been
    retired is the reason a scrape slowed down.

    Secrets never come back out: `token` is replaced by `has_token`, and the URL's
    password by `***`. Send an entry back with either still elided to keep what is
    stored; anything actually typed replaces it.
    """

    id: str = Field(..., description="Stable row identity; send it back when editing")
    url: str = Field(..., description="Proxy URL with its password masked")
    kind: str = Field(..., description="datacenter, isp, residential, mobile, tor or torpool")
    label: str = Field(default="", description="Name shown in logs and here")
    enabled: bool = Field(default=True, description="False keeps the entry without using it")
    api_url: str = Field(default="", description="tor-pool API URL; tor-pool entries only")
    has_token: bool = Field(default=False, description="True if a tor-pool token is stored")

    clears_reputation: bool = Field(
        default=False,
        description="True if this kind of address can get past a reputation block",
    )
    retired: bool = Field(default=False, description="True if it is being rested after a failure")
    returns_in: float = Field(
        default=0.0, description="Seconds until a retired exit is usable again; 0 if available"
    )
    origins: int = Field(default=0, description="How many sites currently hold a lease on it")


class ProxyTest(BaseModel):
    works: bool = Field(..., description="True if a request got through the proxy")
    message: str = Field(default="", description="Why it did not")
    ip: str = Field(default="", description="The address that sites see")
    country: str = Field(default="", description="2 letter country code of it, or `T1` for Tor")
    seconds: float = Field(default=0.0, description="How long the request took")
