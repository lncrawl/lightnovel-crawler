---
name: add-api-endpoint
description: Add or modify a FastAPI endpoint in lncrawl — router aggregation, ensure_user/ensure_admin security, DTO vs DAO models, pagination, ServerErrors. Use when touching lncrawl/server/api/, security.py, or server/models/.
---

# Server API (`lncrawl/server/api/`)

Each domain is one module with a module-level `router = APIRouter()` and relative paths.
`server/api/__init__.py` aggregates them: one `include_router(alias, prefix, tags,
dependencies=[Security(...)])` block per module; the composite router mounts at `/api` in
`server/app.py`.

## Recipe: new endpoint / router

1. Add the handler to the matching `server/api/<domain>.py` (or create a new module +
   `include_router` block in `__init__.py`).
2. Auth: router-level `dependencies=[Security(ensure_user)]` covers most modules; use
   `Security(ensure_admin)` for admin routers. To get the caller inside a handler, add a
   `user: User = Security(ensure_user)` parameter; to tighten one route inside a looser
   router, use per-route `dependencies=[Security(ensure_admin)]`.
3. Delegate all logic to a service singleton (`ctx.<service>`) — handlers stay thin. Return
   DAO SQLModel objects or `server/models/` Pydantic DTOs directly; FastAPI serializes them.
4. Request bodies are Pydantic models in `server/models/` (re-exported from its
   `__init__.py`) via `Body(...)`; query/path params via `Query(...)`/`Path(...)`.
5. Quota/permission checks go through `ctx.tier.<check>(user)` — never inline tier logic.

## Security model (`server/security.py`)

- `ensure_user` accepts **either** HTTP Basic (email+password) **or** a Bearer JWT; rejects
  inactive users. JWT scopes = provided scopes ∪ {user.role, user.tier}
  (`services/users.py`); `verify_token` requires all `Security(..., scopes=[...])` scopes.
- `ensure_admin` = `ensure_user` plus a check of the role the user has now, in the database. It
  asks for no ADMIN scope: a token keeps the role of its sign-in, so a user promoted since then
  would be refused. `_authorize` in `api/translator.py` does the same.
- `ensure_local` exists but is currently used by no endpoint — don't copy it as a live
  pattern without checking.
- `ensure_admin_here` is for what happens on the machine the server runs on, such as the browser
  window of `/api/browser-login`: an admin whose request comes from that machine, and not through
  a proxy on it. The desktop app passes, and so does a browser on the machine of
  `lncrawl server`, also when it uses the machine's address on the network, as the dev site can.
  In Docker nobody does. Inside a handler that others may call too, ask `is_admin_here`.
- The desktop app adds two things at its start (`LocalServer._serve` in `server/desktop/server.py`), and
  `lncrawl server` has neither: `OwnWindowOnly` (`server/desktop/middleware.py`) refuses a request
  whose `Host` or `Origin` is not `localhost` on the app's port, and
  `ctx.users.refuse_default_password()` makes `verify` refuse the default admin password. On a
  server the default login is accepted as it is (`SECURITY.md`); do not add checks against it.
- WebSocket routers must **not** inherit HTTP security dependencies — that's why the LSP
  router is included first, without a parent dependency (see the comment in
  `api/__init__.py`). The only WebSocket is `/api/lsp`.
- Protected static files (`/static/novels|sources/...`) authenticate via a `?token=`
  **query param** (`StaticFilesGuard` middleware), not headers — that's how the web UI loads
  images and downloads artifacts.
- A token in an address ends up in logs and history, so the web UI does not put the login
  token there. `POST /api/auth/me/url-token/{static|lsp}` gives one with a `use` claim
  (`generate_url_token` in `services/users.py`) that `/static` or `/api/lsp` accepts and
  `verify_token` refuses, so it opens no API route. The one exception is
  `/api/meta/favicon`, which an `<img>` loads: it takes the `static` one through
  `ensure_static_user` (`security.py`). Anything else loaded by address gets its own `use`,
  not the login token. `GET /api/auth/me` also sends the `static` one in an
  `X-Static-Token` header, next to `X-Refresh-Token`, so the web UI starts with one request;
  a header the web UI reads from another origin must be in `expose_headers` in `app.py`.
- The link of a password reset mail carries a token with the `reset` use
  (`generate_reset_token`), not a login. `POST /api/auth/reset-password-with-token` takes
  only that one, in the `Authorization` header, and no login: `ctx.users.reset_password`
  refuses it once the password it was sent for is gone. Its failures are 403
  (`reset_link_invalid`), as the web UI logs out on a 401. Anything else that a mail or a
  link lets a visitor do gets its own `use` the same way.
- A login token carries `pwd`, a print of the stored password hash (`_password_mark`), and
  `verify_token` and `refresh_token` refuse one whose print is not the current one. So a new
  password ends every login made before it, with no table of sessions. A route that lets a
  user change their own password calls `keep_signed_in(response, bearer)` (`security.py`)
  after the change: it sends a login for the new password in `X-Refresh-Token`, which the
  web UI takes from any response. Never rehash a password that did not change, as
  `setup_admin` takes care not to: a new hash is a new print. A token without `pwd` is from
  before 4.16 and is still taken (`_is_current`).
- The desktop window gets its login in `?authToken=`, on the command line of the browser,
  so `LocalServer.url()` makes it last ten minutes. The web UI swaps it for a usual one with
  its first `GET /api/auth/me`.
- The code mailed by `POST /api/auth/me/send-otp` comes with a token of the `verify` use.
  The token holds an HMAC of the code made with the token key (`_code_print`), never a
  plain hash: six digits can all be tried against a hash at home. `verify_otp` counts the
  tries of a code and `send_otp` the codes of a user, with `Attempts`
  (`utils/attempts.py`), which counts in memory, for each process by itself. Use it for
  anything else that can be guessed or asked for over and over.
- Wrong passwords are counted by `client_address(request)` (`security.py`), so a route that
  checks a password passes it on to `ctx.users`. It is None when only the address of a proxy
  or of a home network is known, and then nothing is counted. A blocked address is refused
  before the password is looked at, a right one too: an answer would tell a guesser.
- A route that takes an email address from a stranger must not tell whether it has an
  account: not by its answer, its time, or an error of the mail server. `verify` answers
  `wrong_login` for both and checks a dummy hash when there is no user.
  `send_password_reset_link` always succeeds and sends on a thread
  (`ctx.mail.in_background`). `invite` mails "you already have an account" in place of the
  invitation. `POST /api/auth/signup` is the one left: it makes the account at once, so it
  says when the address is taken, to someone who holds an invitation.
- What a user does on GitHub is done with the token of the server (`services/github.py`,
  `utils/github.py`), in public repositories:
  - Name a branch by the normalised host (`_source_branch`), never by the path parameter.
    `GithubClient` refuses a branch or file name that would cut a request address short,
    and `ensure_branch` moves a branch only when GitHub says that it exists.
  - A commit gets the user's name and `user-<hash>@users.lncrawl.invalid`. The account's
    address never goes to GitHub.
  - Only the opener of a pull request (its `user:<hash>` label) or an admin replaces its
    title and description. Anybody else adds a commit and a comment, and gets no label.
  - Text a user typed never goes into a GitHub search as it is: GitHub reads a search as a
    query, and `OR repo:...` in it leaves the repository.
  - Count what a user asks for with `Attempts`. An admin is not counted.
- `SecurityHeaders` (`server/middleware/headers.py`) adds `nosniff`, a referrer policy and
  "no framing by other sites" to every response. `/api/translator` is the exception to the
  framing part, as the web UI shows it in a frame.

## Conventions

- **Paths**: list endpoints extend the router prefix with a bare `"s"` —
  `@router.get("s")` under prefix `/novel` serves `GET /api/novels` while
  `@router.get("/{novel_id}")` serves `GET /api/novel/{id}`. Follow it for new list routes.
- **Pagination**: `Paginated[T]` (`server/models/pagination.py`) = `{total, offset, limit,
  items}`; conventional params `offset: int = Query(default=0)`, `limit: Query(default=20,
  le=100)`. When adding filters, apply the same conditions to the `total` count query —
  some existing services count unfiltered totals; don't copy that.
- **Errors**: raise the pre-instantiated singletons from `ServerErrors`
  (`lncrawl/exceptions.py`), optionally `.with_extra(detail)`. Add new error kinds to that
  catalog; do **not** hand-roll `HTTPException`. Exception handlers registered in `app.py`
  produce `{"error": ..., "detail": ...}` bodies. WebSocket errors use the separate
  `WebSocketError` classes.
- Swagger UI at `/docs`, ReDoc at `/redoc`, raw spec at `/openapi.json`; `/health` is the
  unauthenticated liveness probe.
- `server/web/` is committed build output synced from the lncrawl-web repo's `artifacts`
  branch by the "Sync Web" workflow — **never hand-edit it**.
