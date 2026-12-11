"""Password and API-token authentication for Recipeinator."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

SESSION_COOKIE = "rcp_session"
PASSWORD_SETTING = "auth_password"
SESSION_TTL_SECONDS = 30 * 24 * 60 * 60
TOKEN_PREFIX = "rcp_"
SCOPES = ("read", "write", "admin")
_SCOPE_LEVEL = {scope: level for level, scope in enumerate(SCOPES)}


@dataclass(frozen=True)
class ApiToken:
    id: int
    name: str
    scope: str
    created_at: str
    last_used: str | None

    def __getitem__(self, key: str) -> object:
        if key in ("id", "name", "scope", "created_at", "last_used"):
            return getattr(self, key)
        raise KeyError(key)

    def get(self, key: str, default: object = None) -> object:
        try:
            return self[key]
        except KeyError:
            return default

    def keys(self) -> tuple[str, ...]:
        return ("id", "name", "scope", "created_at", "last_used")


def _connection(store: Any) -> sqlite3.Connection:
    conn = getattr(store, "_conn", None)
    if conn is not None:
        return conn
    if isinstance(store, sqlite3.Connection):
        return store
    if hasattr(store, "execute"):
        return store
    raise TypeError("auth functions require a Store")


def _commit(conn: sqlite3.Connection) -> None:
    if conn.in_transaction:
        conn.commit()


def _now_seconds(now: object = None) -> int:
    if now is None:
        return int(time.time())
    if isinstance(now, datetime):
        return int(now.timestamp())
    return int(now)  # type: ignore[arg-type]


def _now_text(now: object = None) -> str:
    if now is None:
        moment = datetime.now(timezone.utc)
    elif isinstance(now, datetime):
        moment = now
    elif isinstance(now, (int, float)):
        moment = datetime.fromtimestamp(now, timezone.utc)
    else:
        return str(now)
    return moment.isoformat(timespec="seconds")


def _stored_password(conn: sqlite3.Connection) -> str | None:
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = ?", (PASSWORD_SETTING,)
        ).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    value = row[0]
    return str(value) if value else None


def _delete_sessions(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM auth_sessions")


def set_password(store: Any, password: str) -> None:
    """Set the web password with scrypt and invalidate existing sessions."""
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=16384,
        r=8,
        p=1,
        dklen=32,
        maxmem=64 * 1024 * 1024,
    )
    stored = f"scrypt$16384$8$1${salt.hex()}${digest.hex()}"
    conn = _connection(store)
    conn.execute(
        """
        INSERT INTO settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (PASSWORD_SETTING, stored),
    )
    _delete_sessions(conn)
    _commit(conn)


def clear_password(store: Any) -> None:
    """Clear the web password and all sessions."""
    conn = _connection(store)
    conn.execute("DELETE FROM settings WHERE key = ?", (PASSWORD_SETTING,))
    _delete_sessions(conn)
    _commit(conn)


def password_enabled(store: Any) -> bool:
    """Return True when a web password is set."""
    return _stored_password(_connection(store)) is not None


def check_password(store: Any, password: str) -> bool:
    """Return True when password matches the stored scrypt hash."""
    if not isinstance(password, str) or not password:
        return False
    stored = _stored_password(_connection(store))
    if not stored:
        return False
    try:
        scheme, n_text, r_text, p_text, salt_hex, digest_hex = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        candidate = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_text),
            r=int(r_text),
            p=int(p_text),
            dklen=len(expected),
            maxmem=64 * 1024 * 1024,
        )
    except (TypeError, ValueError):
        return False
    return hmac.compare_digest(candidate, expected)


def _hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def create_session(store: Any, now: object = None) -> str:
    """Create a 30-day session and return its raw token."""
    created = _now_seconds(now)
    token = secrets.token_urlsafe(32)
    conn = _connection(store)
    conn.execute(
        """
        INSERT INTO auth_sessions (token_hash, created_at, expires_at)
        VALUES (?, ?, ?)
        """,
        (_hash_secret(token), created, created + SESSION_TTL_SECONDS),
    )
    _commit(conn)
    return token


def session_valid(store: Any, token: str, now: object = None) -> bool:
    """Return True when token is a known, unexpired session."""
    if not isinstance(token, str) or not token:
        return False
    conn = _connection(store)
    token_hash = _hash_secret(token)
    row = conn.execute(
        "SELECT expires_at FROM auth_sessions WHERE token_hash = ?",
        (token_hash,),
    ).fetchone()
    if row is None:
        return False
    if int(row[0] or 0) <= _now_seconds(now):
        conn.execute(
            "DELETE FROM auth_sessions WHERE token_hash = ?", (token_hash,)
        )
        _commit(conn)
        return False
    return True


def end_session(store: Any, token: str) -> bool:
    """Delete the session for token, if present."""
    if not isinstance(token, str) or not token:
        return False
    conn = _connection(store)
    cursor = conn.execute(
        "DELETE FROM auth_sessions WHERE token_hash = ?",
        (_hash_secret(token),),
    )
    _commit(conn)
    return cursor.rowcount > 0


def create_token(store: Any, name: str, scope: str = "read") -> str:
    """Create an API token and return its secret, shown only once."""
    if scope not in _SCOPE_LEVEL:
        allowed = ", ".join(SCOPES)
        raise ValueError(f"invalid scope {scope!r}; allowed values: {allowed}")
    cleaned = name.strip() if isinstance(name, str) else ""
    if not cleaned:
        raise ValueError("token name must not be empty")
    secret = TOKEN_PREFIX + secrets.token_urlsafe(32)
    conn = _connection(store)
    conn.execute(
        """
        INSERT INTO api_tokens (name, token_hash, scope, created_at, last_used)
        VALUES (?, ?, ?, ?, NULL)
        """,
        (cleaned, _hash_secret(secret), scope, _now_text()),
    )
    _commit(conn)
    return secret


def list_tokens(store: Any) -> list[ApiToken]:
    """Return metadata for all API tokens, ordered by id."""
    conn = _connection(store)
    rows = conn.execute(
        """
        SELECT id, name, token_hash, scope, created_at, last_used
          FROM api_tokens
         ORDER BY id
        """
    ).fetchall()
    return [
        ApiToken(
            id=int(row[0]),
            name=str(row[1] or ""),
            scope=str(row[3] or ""),
            created_at=str(row[4] or ""),
            last_used=None if row[5] is None else str(row[5]),
        )
        for row in rows
    ]


def revoke_token(store: Any, token_id: object) -> bool:
    """Delete an API token by id; return True when a row was removed."""
    try:
        cleaned = int(token_id)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    conn = _connection(store)
    cursor = conn.execute("DELETE FROM api_tokens WHERE id = ?", (cleaned,))
    _commit(conn)
    return cursor.rowcount > 0


def token_scope(store: Any, secret: str, now: object = None) -> str | None:
    """Return the scope for secret and record last use, or None."""
    if not isinstance(secret, str) or not secret.strip():
        return None
    cleaned = secret.strip()
    if not cleaned.startswith(TOKEN_PREFIX):
        return None
    conn = _connection(store)
    token_hash = _hash_secret(cleaned)
    row = conn.execute(
        "SELECT scope FROM api_tokens WHERE token_hash = ?", (token_hash,)
    ).fetchone()
    if row is None:
        return None
    conn.execute(
        "UPDATE api_tokens SET last_used = ? WHERE token_hash = ?",
        (_now_text(now), token_hash),
    )
    _commit(conn)
    return str(row[0]) if row[0] else None


def token_name(store: Any, secret: str) -> str:
    """Return the name of the token for secret, or an empty string."""
    if not isinstance(secret, str) or not secret.strip().startswith(TOKEN_PREFIX):
        return ""
    row = _connection(store).execute(
        "SELECT name FROM api_tokens WHERE token_hash = ?", (_hash_secret(secret.strip()),)
    ).fetchone()
    return str(row[0] or "") if row else ""


def allows(scope: str, needed: str) -> bool:
    """Return True when scope is at least needed in read < write < admin."""
    if scope not in _SCOPE_LEVEL or needed not in _SCOPE_LEVEL:
        return False
    return _SCOPE_LEVEL[scope] >= _SCOPE_LEVEL[needed]
