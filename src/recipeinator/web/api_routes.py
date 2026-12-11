"""Token-authenticated JSON API for agent operations."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from recipeinator import agent_ops, auth, mcp_server
from recipeinator.store import open_store

MAX_BODY_BYTES = 64 * 1024


def _success(result: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse({"ok": True, "result": result}, status_code=status_code)


def _error(status_code: int, message: str) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": message}, status_code=status_code
    )


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization") or ""
    parts = header.strip().split(None, 1)
    if len(parts) != 2 or parts[0].casefold() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def _authorise(
    store: Any, request: Request, needed: str | None
) -> tuple[str | None, JSONResponse | None]:
    token = _bearer_token(request)
    if token is None:
        return None, _error(401, "missing or invalid token")
    scope = auth.token_scope(store, token)
    if scope is None:
        return None, _error(401, "missing or invalid token")
    if needed is not None and not auth.allows(scope, needed):
        return None, _error(403, "insufficient scope")
    return scope, None


async def _read_capped(request: Request, limit: int = MAX_BODY_BYTES) -> bytes | None:
    """The body, or None once it passes the limit. These requests skip the page upload cap, so stop reading early."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            return None
    return bytes(body)


def register_api_routes(app: Any, *, db_path: Path | str) -> None:
    """Register /api/v1/operations, /api/v1/call/{name} and the network MCP endpoint /api/mcp."""

    @app.post("/api/mcp")
    async def mcp(request: Request) -> Any:
        """MCP "streamable HTTP", one JSON reply per message. A read token sees and runs only read tools."""
        body = await _read_capped(request)
        if body is None:
            return _error(413, "request body too large")
        with open_store(db_path) as store:
            scope, error = _authorise(store, request, "read")
            if error is not None:
                return error
            try:
                message = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                message = None
            if not isinstance(message, dict):
                return JSONResponse(mcp_server._error_response(None, -32700, "parse error"), status_code=400)
            reply = mcp_server._handle_message(
                message, store, not auth.allows(scope or "", "write"),
                channel="mcp", actor=auth.token_name(store, _bearer_token(request) or ""),
            )
        return Response(status_code=202) if reply is None else JSONResponse(reply)

    @app.get("/api/v1/operations")
    def list_operations(request: Request) -> Any:
        with open_store(db_path) as store:
            _scope, error = _authorise(store, request, "read")
            if error is not None:
                return error
            operations: list[dict[str, Any]] = []
            for name, entry in agent_ops.OPERATIONS.items():
                _function, needed_scope, description, schema = entry
                operations.append(
                    {
                        "name": name,
                        "description": description,
                        "scope": needed_scope,
                        "schema": schema,
                        "inputSchema": schema,
                    }
                )
            return _success({"operations": operations})

    @app.post("/api/v1/call/{name}")
    async def call_operation(name: str, request: Request) -> Any:
        body = await _read_capped(request)
        if body is None:
            return _error(413, "request body too large")
        with open_store(db_path) as store:
            scope, error = _authorise(store, request, None)
            if error is not None:
                return error
            entry = agent_ops.OPERATIONS.get(name)
            if entry is None:
                return _error(404, f"unknown operation: {name}")
            _function, needed_scope, _description, _schema = entry
            if scope is None or not auth.allows(scope, needed_scope):
                return _error(403, "insufficient scope")
            try:
                arguments = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return _error(400, "request body must be a JSON object")
            if not isinstance(arguments, dict):
                return _error(400, "request body must be a JSON object")
            try:
                result = agent_ops.call(
                    store, name, arguments,
                    channel="api", actor=auth.token_name(store, _bearer_token(request) or ""),
                )
            except agent_ops.OpError as exc:
                return _error(400, str(exc) or "invalid operation arguments")
            except Exception:
                return _error(500, "internal error")
            return _success(result)
