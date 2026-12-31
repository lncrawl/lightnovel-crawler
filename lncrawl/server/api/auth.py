from typing import Literal

from fastapi import APIRouter, Body, Form, Path, Query, Request, Response, Security
from fastapi.security import HTTPAuthorizationCredentials

from ...context import ctx
from ...dao import ActivityType, User, UserToken
from ...exceptions import ServerErrors
from ...services.users import URL_TOKEN_LSP, URL_TOKEN_STATIC
from ..models import (
    ForgotPasswordRequest,
    GithubConnectRequest,
    GithubLoginInfo,
    GithubSignIn,
    LoginRequest,
    LoginResponse,
    NameUpdateRequest,
    PasswordUpdateRequest,
    ResetPasswordRequest,
    SendInviteRequest,
    SignupRequest,
    TokenResponse,
    UpdateRequest,
    UserActivityStats,
)
from ..security import bearer_auth, client_address, ensure_user, keep_signed_in

# The root router
router = APIRouter()


@router.post("/login", summary="Login with username or email and password")
def login(
    request: Request,
    credentials: LoginRequest = Body(
        default=...,
        description="The login credentials",
    ),
) -> LoginResponse:
    user = ctx.users.verify(credentials, client_address(request))
    token = ctx.users.generate_token(user)
    return LoginResponse(
        token=token,
        user=user,
    )


@router.get("/github", summary="Whether users can sign in with GitHub")
def github_login_info() -> GithubLoginInfo:
    return GithubLoginInfo(enabled=ctx.github_login.enabled)


@router.post("/github/sign-in", summary="Get the address to sign in to GitHub at, to login")
def github_sign_in() -> GithubSignIn:
    return GithubSignIn(url=ctx.github_login.sign_in_address())


@router.post("/github", summary="Login with the GitHub account that has just signed in")
def github_login(
    body: GithubConnectRequest = Body(description="What GitHub came back with"),
) -> LoginResponse:
    user = ctx.github_login.login(body.code, body.state)
    token = ctx.users.generate_token(user)
    return LoginResponse(
        token=token,
        user=user,
    )


@router.post("/signup", summary="Signup as a new user")
def signup(
    body: SignupRequest = Body(
        default=...,
        description="The signup request",
    ),
) -> LoginResponse:
    user = ctx.users.signup(body)
    token = ctx.users.generate_token(user)
    return LoginResponse(
        token=token,
        user=user,
    )


@router.get("/me", summary="Get current user details")
def me(
    response: Response,
    user: User = Security(ensure_user),
    bearer: HTTPAuthorizationCredentials | None = Security(bearer_auth),
) -> User:
    ctx.activity.record(user.id, ActivityType.ACCOUNT, user.id)
    if bearer:
        refreshed = ctx.users.refresh_token(bearer.credentials)
        if refreshed:
            response.headers["X-Refresh-Token"] = refreshed
    # The web app starts with this request, and would have to make a second one
    # for the token it loads covers and pictures with.
    response.headers["X-Static-Token"] = ctx.users.generate_url_token(user, URL_TOKEN_STATIC)
    return user


@router.post(
    "/me/url-token/{use}",
    summary="Get a token to put in an address, which opens only what it names",
)
def create_url_token(
    use: Literal["static", "lsp"] = Path(
        description="`static` for the files under /static and the site icons,"
        " `lsp` for the language server, for a minute",
    ),
    user: User = Security(ensure_user),
) -> TokenResponse:
    # Its settings can name a program to run, so it is not for every user.
    if use == URL_TOKEN_LSP and not user.is_admin:
        raise ServerErrors.forbidden
    return TokenResponse(token=ctx.users.generate_url_token(user, use))


@router.get("/me/stats", summary="Get current user's activity stats")
def my_stats(
    user: User = Security(ensure_user),
) -> UserActivityStats:
    return ctx.activity.get_user_stats(user.id)


@router.delete("/me", summary="Deactivate current user")
def delete_me(
    user: User = Security(ensure_user),
) -> bool:
    ctx.users.update(user.id, UpdateRequest(is_active=False))
    return True


@router.put("/me/name", summary="Update current user name")
def self_name_update(
    user: User = Security(ensure_user),
    body: NameUpdateRequest = Body(description="The update request"),
) -> bool:
    request = UpdateRequest(name=body.name)
    ctx.users.update(user.id, request)
    return True


@router.put("/me/password", summary="Update current user password")
def self_password_update(
    request: Request,
    response: Response,
    user: User = Security(ensure_user),
    bearer: HTTPAuthorizationCredentials | None = Security(bearer_auth),
    body: PasswordUpdateRequest = Body(description="The update request"),
) -> bool:
    ctx.users.change_password(user, body, client_address(request))
    keep_signed_in(response, bearer)
    return True


@router.post("/send-password-reset-link", summary="Send reset password link to email")
def send_password_reset_link(
    body: ForgotPasswordRequest = Body(description="The request body"),
) -> bool:
    ctx.users.send_password_reset_link(body.email)
    return True


@router.post(
    "/reset-password-with-token",
    summary="Set a new password with the token of a reset link",
)
def reset_password_with_token(
    bearer: HTTPAuthorizationCredentials | None = Security(bearer_auth),
    body: ResetPasswordRequest = Body(description="The request body"),
) -> bool:
    # Not `ensure_user`: a login must not be enough here, or whoever holds one could set
    # a password without knowing the current one, which `PUT /me/password` asks for.
    if not bearer:
        raise ServerErrors.reset_link_invalid
    ctx.users.reset_password(bearer.credentials, body.password)
    return True


@router.post("/me/send-otp", summary="Send OTP to current user email for verification")
def send_otp(
    user: User = Security(ensure_user),
) -> TokenResponse:
    token = ctx.users.send_otp(user)
    return TokenResponse(token=token)


@router.post("/verify-otp", summary="Verify OTP and set user as verified")
def verify_otp(
    otp: str = Form(),
    token: str = Form(),
) -> bool:
    ctx.users.verify_otp(token, otp)
    return True


@router.post("/me/create-token", summary="Generate a user token")
def generate_my_token(
    user: User = Security(ensure_user),
) -> TokenResponse:
    token = ctx.users.get_signup_token(user)
    return TokenResponse(token=token)


@router.get("/verify-token", summary="Verify a user token")
def verify_user_token(token: str = Query(description="User token")) -> bool:
    user = ctx.users.verify_user_token(token)
    return user.is_active


@router.post("/me/tokens", summary="List all of my tokens")
def list_my_tokens(
    user: User = Security(ensure_user),
) -> list[UserToken]:
    return ctx.users.list_user_tokens(user.id)


@router.post("/me/send-invite", summary="Send a signup invitation email with referral token")
def send_invite(
    user: User = Security(ensure_user),
    body: SendInviteRequest = Body(description="The invite request"),
) -> bool:
    ctx.users.invite(user, body.email)
    return True
