"""What tying a tier to a sponsorship asks of GitHub: whose account a sign-in is, and who
sponsors an account with how much. Signing in to the server with GitHub asks the first of
the two as well.

Nothing here knows the server. Each call gets what it needs and raises `GithubRefusal`, or
an error of `httpx`, when GitHub does not give an answer to go by.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx

_GITHUB = "https://github.com"
_GITHUB_API = "https://api.github.com"
_TIMEOUT = 20

#: The permission to read the email addresses of an account, and nothing else of it
EMAIL_SCOPE = "user:email"

# A payment made once has no end that GitHub tells of. It counts for this long.
_ONE_TIME_DAYS = 31

# An account is one of the two, and the other is answered with "not found". The fields of
# a sponsorship need `read:user`, and GitHub answers with nothing at all without it.
_SPONSORS_QUERY = """
query($login: String!, $after: String) {
  user(login: $login) { ...Sponsors }
  organization(login: $login) { ...Sponsors }
}
fragment Sponsors on Sponsorable {
  sponsorshipsAsMaintainer(first: 100, after: $after, activeOnly: true, includePrivate: true) {
    pageInfo { hasNextPage endCursor }
    nodes {
      createdAt
      tierSelectedAt
      isOneTimePayment
      tier { monthlyPriceInDollars }
      sponsorEntity { ... on User { databaseId } }
    }
  }
}
"""


class GithubRefusal(Exception):
    """GitHub answered, and the answer is a no."""


def sponsors_page(account: str) -> str:
    """Where a visitor becomes a sponsor of *account*."""
    return f"{_GITHUB}/sponsors/{account}"


def sign_in_address(client_id: str, return_to: str, state: str, scope: str = "") -> str:
    """Where a user signs in to GitHub, to come back to *return_to* with a code.

    Without *scope* no permission is asked for, and the sign-in only tells which account
    it is.
    """
    query = {"client_id": client_id, "redirect_uri": return_to, "state": state}
    if scope:
        query["scope"] = scope
    return f"{_GITHUB}/login/oauth/authorize?{urlencode(query)}"


def account_of_code(
    client_id: str,
    client_secret: str,
    code: str,
    return_to: str,
) -> tuple[int, str]:
    """The number and the name of the account that signed in and came back with *code*.

    The number is what to keep: it stays when the account is renamed, and a name that is
    given up can be taken by somebody else. The token the code is traded for is used for
    this one question and is not kept.
    """
    with httpx.Client(timeout=_TIMEOUT, follow_redirects=True) as http:
        token = _token_of_code(http, client_id, client_secret, code, return_to)
        return _account(http, token)


def account_and_email_of_code(
    client_id: str,
    client_secret: str,
    code: str,
    return_to: str,
) -> tuple[int, str, str | None]:
    """As `account_of_code`, with the email address of the account when GitHub vouches for it.

    That is the primary address, and only once its owner has confirmed it to GitHub: any
    other is what somebody typed. It is there when the sign-in asked for `EMAIL_SCOPE` and
    the user agreed.
    """
    with httpx.Client(timeout=_TIMEOUT, follow_redirects=True) as http:
        token = _token_of_code(http, client_id, client_secret, code, return_to)
        number, login = _account(http, token)
        resp = http.get(f"{_GITHUB_API}/user/emails", headers=_api_headers(token))
        # Not asked for, or not agreed to
        if resp.status_code in (401, 403, 404):
            return number, login, None
        resp.raise_for_status()
        for entry in resp.json():
            if entry.get("primary") and entry.get("verified") and entry.get("email"):
                return number, login, str(entry["email"])
        return number, login, None


def _token_of_code(
    http: httpx.Client,
    client_id: str,
    client_secret: str,
    code: str,
    return_to: str,
) -> str:
    resp = http.post(
        f"{_GITHUB}/login/oauth/access_token",
        headers={"Accept": "application/json"},
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "redirect_uri": return_to,
        },
    )
    resp.raise_for_status()
    # A code that is wrong, used or too old is answered with a 200 that names the error
    answer = resp.json()
    token = answer.get("access_token")
    if not token:
        raise GithubRefusal(answer.get("error_description") or answer.get("error") or "No token")
    return str(token)


def _account(http: httpx.Client, token: str) -> tuple[int, str]:
    resp = http.get(f"{_GITHUB_API}/user", headers=_api_headers(token))
    resp.raise_for_status()
    account = resp.json()
    return int(account["id"]), str(account["login"])


def monthly_amounts(token: str, account: str) -> dict[int, int]:
    """Dollars a month from each user who sponsors *account* now, by the number of the user.

    Private sponsorships are among them, which only an owner of *account* gets to see, so
    *token* has to be one's. All of the list or an error: a part of it would take the tier
    from everybody on the rest.
    """
    amounts: dict[int, int] = {}
    after: str | None = None
    with httpx.Client(timeout=_TIMEOUT, headers=_api_headers(token)) as http:
        while True:
            resp = http.post(
                f"{_GITHUB_API}/graphql",
                json={"query": _SPONSORS_QUERY, "variables": {"login": account, "after": after}},
            )
            resp.raise_for_status()
            page = _sponsorships(resp.json(), account)
            for node in page["nodes"]:
                number = (node.get("sponsorEntity") or {}).get("databaseId")
                dollars = (node.get("tier") or {}).get("monthlyPriceInDollars")
                # An organization that sponsors has no number here: no user is one
                if not number or not dollars or not _counts(node):
                    continue
                amounts[number] = max(amounts.get(number, 0), int(dollars))
            if not page["pageInfo"]["hasNextPage"]:
                return amounts
            after = page["pageInfo"]["endCursor"]


def _api_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _sponsorships(answer: dict[str, Any], account: str) -> dict[str, Any]:
    """The page of sponsorships in *answer*, of whichever kind *account* is."""
    errors = [
        error.get("message") or str(error)
        for error in answer.get("errors") or []
        # the kind that the account is not
        if error.get("type") != "NOT_FOUND"
    ]
    if errors:
        raise GithubRefusal(errors[0])
    data = answer.get("data") or {}
    owner = data.get("organization") or data.get("user")
    if not owner:
        raise GithubRefusal(f"There is no account named {account}")
    return owner["sponsorshipsAsMaintainer"]


def _counts(node: dict[str, Any]) -> bool:
    """Whether a sponsorship gives a tier now. A monthly one does for as long as it is listed."""
    if not node.get("isOneTimePayment"):
        return True
    paid = [_time(node.get(key)) for key in ("createdAt", "tierSelectedAt")]
    latest = max((at for at in paid if at), default=None)
    return latest is not None and datetime.now(UTC) - latest <= timedelta(days=_ONE_TIME_DAYS)


def _time(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
