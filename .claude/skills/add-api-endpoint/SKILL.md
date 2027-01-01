---
name: add-api-endpoint
description: Add or change a FastAPI endpoint of lncrawl. Use when touching lncrawl/server/api/, security.py, tokens, logins or server/models/.
---

# Server API (`lncrawl/server/api/`)

Each domain is a module with a `router = APIRouter()`. `server/api/__init__.py` includes them, each with a
prefix, tags and `dependencies=[Security(...)]`, and the whole is mounted at `/api`.

## Recipe

1. Put the handler in `server/api/<domain>.py`. A new module needs an `include_router` block in `__init__.py`.
2. Auth: most routers have `Security(ensure_user)`, those for administrators `Security(ensure_admin)`. A
   `user: User = Security(ensure_user)` parameter gives the caller. One stricter route gets
   `dependencies=[Security(ensure_admin)]` of its own.
3. Keep it thin: call `ctx.<service>` and return DAO objects or DTOs as they are.
4. A body is a Pydantic model in `server/models/`, exported from its `__init__.py`.
5. Limits and permissions are `ctx.tier.<check>(user)`.

## Conventions

- **Lists** extend the prefix with a bare `"s"`: `@router.get("s")` under `/novel` is `GET /api/novels`, and
  `@router.get("/{novel_id}")` is `GET /api/novel/{id}`.
- **Pagination**: `Paginated[T]` is `{total, offset, limit, items}`, with `offset: int = Query(default=0, ge=0)`
  and `limit: int = Query(default=20, ge=0, le=100)`. Apply the filters to the `total` query too. Some services do not:
  do not copy that.
- **Errors**: raise a `ServerErrors` singleton (`lncrawl/exceptions.py`), with `.with_extra(detail)` if needed.
  Add new kinds there. Never make an `HTTPException`.
- A route that returns a job that may have failed calls `hide_traceback` (`server/security.py`) on it.
- A header that the web UI reads from another origin must be in `expose_headers` in `app.py`.

## Security (`server/security.py`)

Who is asking:

- `ensure_user` takes HTTP Basic or a Bearer JWT, and refuses inactive users.
- `ensure_admin` checks the role the user has now in the database, not the scope of the token, which is as old
  as the sign-in. `_authorize` in `api/translator.py` does the same.
- `ensure_admin_here` is for what happens on the server's own machine, such as `/api/browser-login`: an admin
  whose request comes from that machine, not through a proxy. In Docker nobody passes. In a handler for others
  too, ask `is_admin_here`.
- A router for a WebSocket must not inherit HTTP security. Include it alone, and check the token in the route.
- Only the desktop app has `OwnWindowOnly` and refuses the default admin password. Add no such check to
  `lncrawl server` (`SECURITY.md`).

Tokens:

- **The login token never goes in an address**, which ends up in logs. What is loaded by address gets a token
  with a `use` claim of its own, which `verify_token` refuses: `static` for `/static` and `/api/meta/favicon`
  (`ensure_static_user`), `reset` for the link of a password mail, `verify` for a mailed code. Anything new
  gets its own `use` the same way.
- `GET /api/auth/me` sends the `static` token in `X-Static-Token` and a renewed login in `X-Refresh-Token`.
- A login token carries `pwd`, a print of the password hash, so a new password ends every older login. Never
  hash a password again that did not change. A route that lets users change their own password calls
  `keep_signed_in(response, bearer)` after it. A token without `pwd` is from before 4.16 and still taken.
- `reset_password` refuses a link once the password it was sent for is gone. Its failures are 403, because the
  web UI logs out on a 401.
- The `?authToken=` of the desktop window lasts ten minutes, as it is on a command line.

Guessing and telling:

- Count with `Attempts` (`utils/attempts.py`) whatever can be guessed or asked for over and over. A mailed code
  is kept as an HMAC, never as a plain hash.
- A route that checks a password passes `client_address(request)` on to `ctx.users`, which counts wrong ones by
  address. It is None behind a proxy or a home network, and then nothing is counted. A blocked address is
  refused before the password is looked at.
- A route that takes an email address must not tell whether it has an account: not by its answer, its time, or
  an error of the mail server. See `verify`, `send_password_reset_link` and `invite`. `signup` is the
  exception, since it needs an invitation.

GitHub, with the server's token (`services/sources/github.py`, `utils/github.py`), in public repositories:

- Name a branch by the normalised host (`_source_branch`), never by the path parameter.
- A commit gets the user's name and `user-<hash>@users.lncrawl.invalid`, never their address.
- Only the opener of a pull request (its `user:<hash>` label) or an admin replaces its title and description.
  Others add a commit and a comment.
- Never put a user's text into a GitHub search: `OR repo:...` in it leaves the repository.
- Count what a user asks for with `Attempts`, but not for an admin.

`SecurityHeaders` (`server/middleware/headers.py`) forbids framing by other sites, except for
`/api/translator`, which the web UI shows in a frame.
