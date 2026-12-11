"""Login, logout, and session-gating middleware for the web app."""

from __future__ import annotations

import ipaddress
import os
import time
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from recipeinator import auth as auth_mod
from recipeinator.store import open_store

_FAILURE_LIMIT = 5
_FAILURE_LIMIT_ALL = 50  # a guesser can fake the address each limit is counted by
_FAILURE_WINDOW_SECONDS = 15 * 60
_CROWDED_PAUSE_SECONDS = 5  # past the all-visitors limit, one try at a time, so the owner can still get in


def _is_exempt_path(path: str) -> bool:
    return (
        path == "/login"
        or path == "/manifest.webmanifest"
        or path == "/api"
        or path.startswith("/api/")
        or path == "/static"
        or path.startswith("/static/")
        or path.startswith("/r/")
    )


def _cookie_token(scope: dict[str, Any]) -> str:
    for name, value in scope.get("headers", []):
        if name.lower() != b"cookie":
            continue
        cookie = SimpleCookie()
        try:
            cookie.load(value.decode("latin-1"))
        except CookieError:
            return ""
        morsel = cookie.get(auth_mod.SESSION_COOKIE)
        return morsel.value if morsel is not None else ""
    return ""


async def _send(
    send: Any,
    status_code: int,
    body: bytes = b"",
    *,
    location: str | None = None,
    content_type: str = "text/plain; charset=utf-8",
) -> None:
    headers = [
        (b"content-type", content_type.encode("latin-1")),
        (b"content-length", str(len(body)).encode("latin-1")),
    ]
    if location is not None:
        headers.append((b"location", location.encode("latin-1")))
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": headers,
        }
    )
    await send({"type": "http.response.body", "body": body})


class AuthMiddleware:
    """Pure ASGI middleware that gates web pages behind a session cookie."""

    def __init__(self, app: Any, db_path: Path | str) -> None:
        self.app = app
        self.db_path = db_path

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path") or "/"
        if _is_exempt_path(path):
            await self.app(scope, receive, send)
            return

        token = _cookie_token(scope)
        with open_store(self.db_path) as store:
            enabled = auth_mod.password_enabled(store)
            valid = enabled and auth_mod.session_valid(
                store, token, int(time.time())
            )
        if not enabled or valid:
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        if method in ("GET", "HEAD"):
            next_path = path
            query = scope.get("query_string", b"")
            if query:
                next_path += "?" + query.decode("latin-1")
            location = "/login?next=" + quote(next_path, safe="/")
            await _send(send, 303, b"", location=location)
            return

        await _send(send, 401, b"Unauthorized")
        return


def _is_loopback_peer(value: str) -> bool:
    """A proxy we believe about the visitor: this computer, or the network named in RECIPEINATOR_TRUSTED_PROXY."""
    cleaned = value.strip().lower()
    if cleaned in ("localhost", "testclient"):
        return True
    try:
        address = ipaddress.ip_address(cleaned)
        trusted = os.environ.get("RECIPEINATOR_TRUSTED_PROXY", "").strip()
        return address.is_loopback or bool(trusted) and address in ipaddress.ip_network(trusted)
    except ValueError:
        return False


def _peer(request: Request) -> str:
    return request.client.host if request.client else ""


def _client_key(request: Request) -> str:
    peer = _peer(request)
    forwarded = request.headers.get("cf-connecting-ip", "").strip()
    if forwarded and _is_loopback_peer(peer):
        return forwarded
    return peer or "unknown"


def _secure_cookie(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    return _is_loopback_peer(_peer(request)) and (
        request.headers.get("x-forwarded-proto", "").strip().lower() == "https"
    )


def _safe_next(value: str) -> str:
    if (
        not value
        or not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        return "/"
    return value


def register_auth_routes(app: Any, templates: Any, *, db_path: Path | str) -> None:
    """Register login/logout routes and the session-gating middleware."""
    failures: dict[str, list[float]] = {}

    env = getattr(templates, "env", None)
    if env is not None:
        def _password_enabled() -> bool:
            with open_store(db_path) as store:
                return auth_mod.password_enabled(store)

        env.globals["auth_enabled"] = _password_enabled

    app.add_middleware(AuthMiddleware, db_path=db_path)

    def _visitor_is_known(scope: dict[str, Any]) -> bool:
        with open_store(db_path) as store:
            return not auth_mod.password_enabled(store) or auth_mod.session_valid(
                store, _cookie_token(scope), int(time.time())
            )

    app.state.visitor_is_known = _visitor_is_known
    last_crowded_try = [0.0]

    def _login_page(
        request: Request, *, next_value: str = "", error: str = ""
    ) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "csrf_token": getattr(app.state, "csrf_token", ""),
                "next": next_value,
                "error": error,
            },
        )

    def _recent_failures(key: str, now: float) -> list[float]:
        recent = [
            when
            for when in failures.get(key, [])
            if when > now - _FAILURE_WINDOW_SECONDS
        ]
        if recent:
            failures[key] = recent
        else:
            failures.pop(key, None)
        return recent

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request) -> Any:
        next_value = request.query_params.get("next", "") or ""
        with open_store(db_path) as store:
            if not auth_mod.password_enabled(store):
                return RedirectResponse(url="/", status_code=303)
        return _login_page(request, next_value=next_value)

    @app.post("/login", response_class=HTMLResponse)
    async def login_submit(request: Request) -> Any:
        form = await request.form()
        password = str(form.get("password", "") or "")
        next_value = str(form.get("next", "") or "")
        key = _client_key(request)
        now = time.time()

        with open_store(db_path) as store:
            if not auth_mod.password_enabled(store):
                return RedirectResponse(url="/", status_code=303)
            everyone = sum(len(_recent_failures(other, now)) for other in list(failures))
            crowded = everyone >= _FAILURE_LIMIT_ALL and now - last_crowded_try[0] < _CROWDED_PAUSE_SECONDS
            if everyone >= _FAILURE_LIMIT_ALL:
                last_crowded_try[0] = now if not crowded else last_crowded_try[0]
            if len(_recent_failures(key, now)) >= _FAILURE_LIMIT or crowded:
                return PlainTextResponse(
                    "Too many failed login attempts. Try again later.",
                    status_code=429,
                )
            if auth_mod.check_password(store, password):
                failures.pop(key, None)
                token = auth_mod.create_session(store, int(now))
                target = _safe_next(next_value)
            else:
                failures.setdefault(key, []).append(now)
                return _login_page(
                    request,
                    next_value=next_value,
                    error="Incorrect password. Please try again.",
                )

        response = RedirectResponse(url=target, status_code=303)
        response.set_cookie(
            auth_mod.SESSION_COOKIE,
            token,
            max_age=auth_mod.SESSION_TTL_SECONDS,
            path="/",
            secure=_secure_cookie(request),
            httponly=True,
            samesite="lax",
        )
        return response

    @app.post("/logout")
    def logout(request: Request) -> RedirectResponse:
        token = request.cookies.get(auth_mod.SESSION_COOKIE, "")
        if token:
            with open_store(db_path) as store:
                auth_mod.end_session(store, token)
        response = RedirectResponse(url="/login", status_code=303)
        response.delete_cookie(
            auth_mod.SESSION_COOKIE,
            path="/",
            httponly=True,
            samesite="lax",
        )
        return response
