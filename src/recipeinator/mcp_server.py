"""Newline-delimited JSON-RPC MCP server over stdin/stdout."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, TextIO

from recipeinator import agent_ops, auth
from recipeinator.store import StoreError, default_db_path, open_store

_DEFAULT_PROTOCOL_VERSION = "2024-11-05"
_SERVER_NAME = "recipeinator"
_SERVER_VERSION = "1.0.0"


def _response(
    message_id: Any, result: Any = None, error: dict[str, Any] | None = None
) -> dict[str, Any]:
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": message_id}
    if error is not None:
        payload["error"] = error
    else:
        payload["result"] = result if result is not None else {}
    return payload


def _error_response(
    message_id: Any, code: int, message: str
) -> dict[str, Any]:
    return _response(message_id, error={"code": code, "message": message})


def _tool_definitions(read_only: bool) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    for name, entry in agent_ops.OPERATIONS.items():
        _function, scope, description, schema = entry
        if read_only and not auth.allows("read", scope):
            continue
        tools.append(
            {
                "name": name,
                "description": description,
                "inputSchema": schema,
            }
        )
    return tools


def _tool_result(result: Any, is_error: bool) -> dict[str, Any]:
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(result, ensure_ascii=False),
            }
        ],
        "isError": is_error,
    }


def _handle_message(
    message: dict[str, Any], store: Any, read_only: bool, *, channel: str = "mcp", actor: str = ""
) -> dict[str, Any] | None:
    method = message.get("method")
    if isinstance(method, str) and method.startswith("notifications/"):
        return None
    if "id" not in message:
        return None
    message_id = message.get("id")
    if not isinstance(method, str) or not method:
        return _error_response(message_id, -32600, "invalid request")
    params = message.get("params")
    if not isinstance(params, dict):
        params = {}

    if method == "initialize":
        client_version = params.get("protocolVersion")
        protocol_version = (
            client_version
            if isinstance(client_version, str) and client_version.strip()
            else _DEFAULT_PROTOCOL_VERSION
        )
        return _response(
            message_id,
            result={
                "protocolVersion": protocol_version,
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": _SERVER_NAME,
                    "version": _SERVER_VERSION,
                },
            },
        )

    if method == "ping":
        return _response(message_id, result={})

    if method == "tools/list":
        return _response(
            message_id, result={"tools": _tool_definitions(read_only)}
        )

    if method == "tools/call":
        tool_name = params.get("name")
        arguments = params.get("arguments", {})
        if arguments is None:
            arguments = {}
        if not isinstance(tool_name, str) or not tool_name:
            return _response(
                message_id,
                result=_tool_result({"error": "tool name is required"}, True),
            )
        if not isinstance(arguments, dict):
            return _response(
                message_id,
                result=_tool_result(
                    {"error": "tool arguments must be an object"}, True
                ),
            )
        entry = agent_ops.OPERATIONS.get(tool_name)
        if entry is None:
            return _response(
                message_id,
                result=_tool_result(
                    {"error": f"unknown tool: {tool_name}"}, True
                ),
            )
        _function, scope, _description, _schema = entry
        if read_only and not auth.allows("read", scope):
            return _response(
                message_id,
                result=_tool_result(
                    {"error": f"tool is not available in read-only mode: {tool_name}"},
                    True,
                ),
            )
        try:
            result = agent_ops.call(store, tool_name, arguments, channel=channel, actor=actor)
        except agent_ops.OpError as exc:
            return _response(
                message_id,
                result=_tool_result({"error": str(exc)}, True),
            )
        except Exception:
            return _response(message_id, result=_tool_result({"error": "internal error"}, True))
        return _response(message_id, result=_tool_result(result, False))

    return _error_response(message_id, -32601, f"method not found: {method}")


def serve(
    store: Any,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    read_only: bool = False,
) -> int:
    """Serve JSON-RPC messages until EOF.  Only protocol messages go to stdout."""
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    for line in in_stream:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            response: dict[str, Any] = _error_response(
                None, -32700, "parse error"
            )
            out_stream.write(json.dumps(response, ensure_ascii=False) + "\n")
            out_stream.flush()
            continue
        if not isinstance(message, dict):
            response = _error_response(None, -32600, "invalid request")
            out_stream.write(json.dumps(response, ensure_ascii=False) + "\n")
            out_stream.flush()
            continue
        try:
            response = _handle_message(message, store, read_only)
        except Exception as exc:
            message_id = message.get("id") if "id" in message else None
            response = _error_response(
                message_id, -32603, str(exc) or "internal error"
            )
        if response is None:
            continue
        out_stream.write(json.dumps(response, ensure_ascii=False) + "\n")
        out_stream.flush()
    return 0


def run_stdio(
    store: Any,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    read_only: bool = False,
) -> int:
    return serve(store, stdin=stdin, stdout=stdout, read_only=read_only)


def run(
    db_path: Path | str | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    read_only: bool = False,
) -> int:
    path = Path(db_path) if db_path else default_db_path()
    with open_store(path) as store:
        return serve(store, stdin=stdin, stdout=stdout, read_only=read_only)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="recipeinator mcp",
        description="Run the Recipeinator MCP server over stdin/stdout.",
    )
    parser.add_argument(
        "--db",
        metavar="PATH",
        default=None,
        help="Path to the SQLite database file (defaults to RECIPEINATOR_DB or per-user recipes.db).",
    )
    parser.add_argument(
        "--read-only",
        action="store_true",
        help="Only offer read operations.",
    )
    args = parser.parse_args(argv)
    db_path = Path(args.db) if args.db else default_db_path()
    try:
        with open_store(db_path) as store:
            return serve(store, read_only=args.read_only)
    except StoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
