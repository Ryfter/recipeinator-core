"""Google Sheets sync (explicit Push and Pull with three-way diff)."""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import logging
import math
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.parse import quote

from recipeinator.config import Config, DEFAULT_SHEET_TAB, parse_sheet_id as _parse_sheet_id
from recipeinator.model import (
    FLAG_VALUES,
    RATING_VALUES,
    REVIEW_MAX_CHARS,
    SOURCE_RELATIONS,
    SOURCE_TYPES,
    SOURCE_TYPE_ALIASES,
    STATUS_VALUES,
    Recipe,
    parse_made,
)
from recipeinator.store import Store, _contains_newline, _normalize_csv_field

logger = logging.getLogger(__name__)

DEFAULT_TAB = DEFAULT_SHEET_TAB
TOKEN_URL = "https://oauth2.googleapis.com/token"
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"

SHEET_COLUMNS: tuple[str, ...] = (
    "Recipe ID",
    "Title",
    "Category",
    "Status",
    "Flag",
    "Rating",
    "Review",
    "Source type",
    "Source",
    "Source relation",
    "Creator",
    "Family",
    "Friend of",
    "Shared by",
    "Book",
    "Page",
    "Video timestamp",
    "Tags",
    "Cookbooks",
    "Last made",
    "Times made",
)
LEGACY_SHEET_COLUMNS: tuple[tuple[str, ...], ...] = (SHEET_COLUMNS[:20],)
READ_ONLY_COLUMNS: tuple[str, ...] = ("Recipe ID", "Last made", "Times made")
_READ_ONLY_SET: frozenset[str] = frozenset(READ_ONLY_COLUMNS)
_EDITABLE_COLUMNS: tuple[str, ...] = tuple(
    col for col in SHEET_COLUMNS if col not in _READ_ONLY_SET
)

_TRIGGER_CHARS: tuple[str, ...] = ("=", "+", "-", "@")
_FORMULA_PREFIXES: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r", "\n")
_OAUTH_ERR_CODE_RE = re.compile(r"[a-z_]+", re.ASCII)

_STATUS_VALUES_SET: frozenset[str] = frozenset(STATUS_VALUES)
_FLAG_VALUES_SET: frozenset[str] = frozenset(FLAG_VALUES)
_RATING_VALUES_SET: frozenset[str] = frozenset(RATING_VALUES)
_SOURCE_TYPES_SET: frozenset[str] = frozenset(SOURCE_TYPES)
_SOURCE_RELATIONS_SET: frozenset[str] = frozenset(SOURCE_RELATIONS)

_CANONICAL_ENUM_MAPS: dict[str, dict[str, str]] = {
    "Status": {v.casefold(): v for v in STATUS_VALUES},
    "Flag": {v.casefold(): v for v in FLAG_VALUES},
    # 'Recipe book' rows from before the rename still read, as 'Cookbook'.
    "Source type": {**SOURCE_TYPE_ALIASES, **{v.casefold(): v for v in SOURCE_TYPES}},
    "Source relation": {v.casefold(): v for v in SOURCE_RELATIONS},
}

MAX_CELL_CHARS = 1000
MAX_TITLE_CHARS = 200


class SheetError(Exception):
    """User-facing Google Sheet sync error whose message is safe to display."""


class SheetChanged(SheetError):
    """Raised when the Sheet contents differ from the previewed fingerprint."""


class PushNeedsConfirm(SheetError):
    """Raised when push has blocking warnings and force=False."""

    def __init__(self, plan: PushPlan, message: str | None = None) -> None:
        self.plan = plan
        super().__init__(
            message
            or "Sheet has unseen edits or warnings; re-run with confirmation to overwrite"
        )


@dataclass(frozen=True)
class HttpRequest:
    method: str
    url: str
    headers: dict[str, str]
    body: bytes | None = None


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)


Transport = Callable[[HttpRequest], HttpResponse]


def default_transport() -> Transport:
    """Build a synchronous HTTP transport backed by a single httpx.Client."""
    import httpx

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    client = httpx.Client(timeout=30.0, follow_redirects=False)

    def _send(req: HttpRequest) -> HttpResponse:
        resp = client.request(
            req.method,
            req.url,
            headers=req.headers,
            content=req.body,
        )
        return HttpResponse(
            status=resp.status_code,
            body=resp.content,
            headers=dict(resp.headers),
        )

    return _send


@dataclass(frozen=True)
class SheetSettings:
    key_file: Path = field(repr=False)
    sheet_id: str = field(repr=False)
    tab: str = DEFAULT_TAB

    def __post_init__(self) -> None:
        if not isinstance(self.key_file, Path):
            object.__setattr__(self, "key_file", Path(self.key_file))
        object.__setattr__(self, "sheet_id", _parse_sheet_id(self.sheet_id))
        if not self.tab or not self.tab.strip():
            object.__setattr__(self, "tab", DEFAULT_TAB)


def parse_sheet_id(value: str) -> str:
    """Validate and extract a Google Sheet ID from a bare ID or Google Sheets URL."""
    return _parse_sheet_id(value)


def settings_from_config(cfg: Config) -> SheetSettings | None:
    """Build SheetSettings when both sheet_key_file and sheet_id are configured."""
    if cfg.sheet_key_file is None or not cfg.sheet_id:
        return None
    tab = cfg.sheet_tab.strip() if cfg.sheet_tab and cfg.sheet_tab.strip() else DEFAULT_TAB
    return SheetSettings(
        key_file=Path(cfg.sheet_key_file),
        sheet_id=cfg.sheet_id,
        tab=tab,
    )


def _sheet_target(settings: SheetSettings) -> str:
    return hashlib.sha256(
        f"{settings.sheet_id}\n{settings.tab}".encode("utf-8")
    ).hexdigest()


def _needs_escape(value: str) -> bool:
    return bool(value) and (
        value[0] in _FORMULA_PREFIXES
        or value.lstrip().startswith(_TRIGGER_CHARS)
    )


def escape_cell(value: str) -> str:
    """Prefix spreadsheet formula trigger characters with a leading apostrophe."""
    if _needs_escape(value):
        return "'" + value
    return value


def unescape_cell(value: str) -> str:
    """Strip a leading apostrophe only when it escapes a formula trigger character."""
    if len(value) >= 2 and value[0] == "'" and _needs_escape(value[1:]):
        return value[1:]
    return value


def _raw_cell_to_str(val: Any) -> str:
    """Convert a JSON cell value from Google Sheets to a string without stripping."""
    if val is None:
        return ""
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if math.isfinite(val) and val.is_integer():
            return str(int(val))
        return str(val)
    if isinstance(val, str):
        return val
    return str(val)


def _cell_text(val: Any) -> str:
    """Normalise a raw cell value from Google Sheets into comparable plain text."""
    if val is None:
        return ""
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if math.isfinite(val) and val.is_integer():
            return str(int(val))
        return str(val)
    if isinstance(val, str):
        return unescape_cell(val).strip()
    return str(val).strip()


def _normalize_column_value(column: str, text: str) -> str:
    """Apply column-specific normalisation (CSV fields, case-insensitive enums)."""
    if column in ("Tags", "Cookbooks"):
        return _normalize_csv_field(text)
    enum_map = _CANONICAL_ENUM_MAPS.get(column)
    if enum_map is not None:
        return enum_map.get(text.casefold(), text)
    return text


def recipe_to_row(recipe: Recipe) -> dict[str, str]:
    """Build an ordered, unescaped metadata dict matching SHEET_COLUMNS for a Recipe."""
    info = recipe.info
    made_dates = parse_made(info.get("Made"))
    last_made = max(made_dates).isoformat() if made_dates else ""
    times_made = str(len(made_dates)) if made_dates else ""
    row: dict[str, str] = {}
    for col in SHEET_COLUMNS:
        if col == "Recipe ID":
            val = recipe.recipe_id
        elif col == "Title":
            val = recipe.title
        elif col == "Status":
            raw = info.get("Status", "").strip()
            val = _normalize_column_value("Status", raw) if raw else "Untested"
        elif col == "Last made":
            val = last_made
        elif col == "Times made":
            val = times_made
        elif col in ("Tags", "Cookbooks"):
            val = _normalize_csv_field(info.get(col, ""))
        else:
            raw = info.get(col, "").strip()
            val = _normalize_column_value(col, raw)
        row[col] = val
    return row


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _sign_rs256(signing_input: bytes, private_key_pem: bytes) -> bytes:
    """Sign JWT bytes with RSASSA-PKCS1-v1_5 + SHA-256 via lazily imported cryptography."""
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
    except ImportError:
        raise SheetError(
            "Google Sheet sync needs the 'cryptography' package: pip install 'recipeinator[sheets]'"
        ) from None

    try:
        key = serialization.load_pem_private_key(private_key_pem, password=None)
    except Exception:
        raise SheetError("the service-account key file is not valid") from None

    if not isinstance(key, rsa.RSAPrivateKey):
        raise SheetError("the service-account key file is not valid")

    return key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())


def _col_letter(n: int) -> str:
    letters: list[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(ord("A") + rem))
    return "".join(reversed(letters))


def _a1_range(tab: str, row_count: int | None = None) -> str:
    escaped_tab = tab.replace("'", "''")
    last_col = _col_letter(len(SHEET_COLUMNS))
    if row_count is None:
        return f"'{escaped_tab}'!A1:{last_col}"
    return f"'{escaped_tab}'!A1:{last_col}{row_count}"


def _fingerprint(values: list[list[Any]]) -> str:
    encoded = json.dumps(values, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class SheetClient:
    """Thin Google Sheets API v4 client using service-account JWT bearer OAuth."""

    def __init__(
        self,
        settings: SheetSettings,
        transport: Transport,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._clock = clock
        self.target: str = _sheet_target(settings)
        self._lock = threading.Lock()
        self._sa_email: str | None = None
        self._sa_key_id: str | None = None
        self._sa_key_pem: bytes | None = None
        self._access_token: str | None = None
        self._token_expires_at: float = 0.0

    def _load_key(self) -> tuple[str, bytes, str | None]:
        with self._lock:
            if self._sa_key_pem is not None and self._sa_email is not None:
                return self._sa_email, self._sa_key_pem, self._sa_key_id
            try:
                raw_bytes = self._settings.key_file.read_bytes()
            except OSError:
                raise SheetError(
                    "the service-account key file was not found (check sheet_key_file in the config)"
                ) from None

            try:
                data = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise SheetError("the service-account key file is not valid") from None

            if not isinstance(data, dict) or data.get("type") != "service_account":
                raise SheetError("the service-account key file is not valid")

            email = data.get("client_email")
            key_pem = data.get("private_key")
            key_id = data.get("private_key_id")

            if (
                not isinstance(email, str)
                or not email.strip()
                or not isinstance(key_pem, str)
                or not key_pem.strip()
            ):
                raise SheetError("the service-account key file is not valid")

            sa_email = email.strip()
            sa_key_pem = key_pem.encode("utf-8")
            sa_key_id = (
                key_id.strip() if isinstance(key_id, str) and key_id.strip() else None
            )
            self._sa_email = sa_email
            self._sa_key_id = sa_key_id
            self._sa_key_pem = sa_key_pem
            return sa_email, sa_key_pem, sa_key_id

    def _send(self, req: HttpRequest) -> HttpResponse:
        try:
            return self._transport(req)
        except SheetError:
            raise
        except Exception as exc:
            raise SheetError(f"could not reach Google ({type(exc).__name__})") from None

    def _get_token(self) -> str:
        now_f = self._clock()
        with self._lock:
            token = self._access_token
            if token is not None and now_f < self._token_expires_at:
                return token

        sa_email, sa_key_pem, sa_key_id = self._load_key()

        iat = int(now_f)
        header: dict[str, str] = {"alg": "RS256", "typ": "JWT"}
        if sa_key_id is not None:
            header["kid"] = sa_key_id
        claims: dict[str, Any] = {
            "iss": sa_email,
            "scope": SHEETS_SCOPE,
            "aud": TOKEN_URL,
            "iat": iat,
            "exp": iat + 3600,
        }
        header_b64 = _b64url(
            json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
        claims_b64 = _b64url(
            json.dumps(claims, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
        signing_input = f"{header_b64}.{claims_b64}".encode("ascii")
        sig_b64 = _b64url(_sign_rs256(signing_input, sa_key_pem))
        assertion = f"{header_b64}.{claims_b64}.{sig_b64}"

        body = (
            "grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer"
            f"&assertion={assertion}"
        ).encode("ascii")
        req = HttpRequest(
            method="POST",
            url=TOKEN_URL,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            body=body,
        )
        resp = self._send(req)

        if resp.status != 200:
            err_code: str | None = None
            try:
                err_data = json.loads(resp.body.decode("utf-8"))
                if isinstance(err_data, dict):
                    raw_err = err_data.get("error")
                    if (
                        isinstance(raw_err, str)
                        and _OAUTH_ERR_CODE_RE.fullmatch(raw_err) is not None
                    ):
                        err_code = raw_err
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
            if err_code:
                raise SheetError(f"authorization failed ({err_code})")
            raise SheetError("authorization failed")

        try:
            tok_data = json.loads(resp.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise SheetError("authorization failed") from None

        if not isinstance(tok_data, dict):
            raise SheetError("authorization failed")

        access_token = tok_data.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise SheetError("authorization failed")

        raw_exp = tok_data.get("expires_in", 3600)
        if isinstance(raw_exp, bool) or not isinstance(raw_exp, (int, float)):
            expires_in = 3600.0
        else:
            expires_in = float(raw_exp)

        with self._lock:
            self._access_token = access_token
            self._token_expires_at = iat + expires_in - 60
        return access_token

    def _check_sheets_response(self, resp: HttpResponse) -> None:
        if 200 <= resp.status < 300:
            return
        if resp.status == 401:
            with self._lock:
                self._access_token = None
                self._token_expires_at = 0.0
            raise SheetError("authorization failed")
        if resp.status == 403:
            raise SheetError("Share the Sheet with the service account (Editor)")
        if resp.status == 404:
            raise SheetError("Sheet not found; check sheet_id")
        if resp.status == 400:
            body_text = resp.body.decode("utf-8", errors="replace")
            if "Unable to parse range" in body_text:
                raise SheetError(f"tab {self._settings.tab!r} not found in the Sheet")
        raise SheetError(f"Google returned an error (HTTP {resp.status})")

    def read_values(self) -> list[list[Any]]:
        """Read all rows in A1:U from the configured tab (raw values, [] if empty)."""
        token = self._get_token()
        rng = _a1_range(self._settings.tab)
        encoded_rng = quote(rng, safe="")
        encoded_id = quote(self._settings.sheet_id, safe="")
        url = (
            f"{SHEETS_API}/{encoded_id}/values/{encoded_rng}"
            "?valueRenderOption=FORMULA&majorDimension=ROWS"
        )
        req = HttpRequest(
            method="GET",
            url=url,
            headers={"Authorization": f"Bearer {token}"},
        )
        resp = self._send(req)
        self._check_sheets_response(resp)

        try:
            data = json.loads(resp.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise SheetError("Google returned an unexpected response") from None

        if not isinstance(data, dict):
            raise SheetError("Google returned an unexpected response")

        values = data.get("values")
        if values is None:
            return []
        if not isinstance(values, list) or not all(
            isinstance(row, list) for row in values
        ):
            raise SheetError("Google returned an unexpected response")
        logger.debug("read %d row(s) from Sheet", len(values))
        return values

    def write_values(self, rows: list[list[str]]) -> None:
        """Write rows to A1:U{n} on the configured tab using valueInputOption=RAW."""
        if not rows:
            return
        token = self._get_token()
        rng = _a1_range(self._settings.tab, len(rows))
        encoded_rng = quote(rng, safe="")
        encoded_id = quote(self._settings.sheet_id, safe="")
        url = f"{SHEETS_API}/{encoded_id}/values/{encoded_rng}?valueInputOption=RAW"
        payload = {
            "range": rng,
            "majorDimension": "ROWS",
            "values": rows,
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = HttpRequest(
            method="PUT",
            url=url,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            body=body,
        )
        resp = self._send(req)
        self._check_sheets_response(resp)
        logger.debug("wrote %d row(s) to Sheet", len(rows))


@dataclass(frozen=True)
class PushWarning:
    kind: str
    recipe_id: str | None
    message: str
    blocking: bool


@dataclass(frozen=True)
class PushPlan:
    rows: list[list[str]]
    warnings: list[PushWarning]
    fingerprint: str
    previous_row_count: int

    @property
    def needs_confirm(self) -> bool:
        return any(w.blocking for w in self.warnings)


@dataclass(frozen=True)
class PushResult:
    written: int
    preserved: int


@dataclass(frozen=True)
class FieldDiff:
    column: str
    app: str
    sheet: str
    base: str | None
    side: str  # "sheet" | "conflict"


@dataclass(frozen=True)
class PullItem:
    recipe_id: str | None
    kind: str  # "change" | "conflict" | "invalid" | "formula" | "unknown" | "duplicate" | "missing"
    diffs: tuple[FieldDiff, ...]
    reasons: tuple[str, ...]
    sheet_row: int
    app_row: dict[str, str] | None
    sheet_values: dict[str, str]


@dataclass(frozen=True)
class PullPlan:
    items: tuple[PullItem, ...]
    fingerprint: str
    target: str


@dataclass(frozen=True)
class PullResult:
    applied: tuple[str, ...]
    skipped: tuple[tuple[str, str], ...]


def _pad_row(raw_row: list[Any]) -> list[Any]:
    col_count = len(SHEET_COLUMNS)
    if len(raw_row) >= col_count:
        return list(raw_row[:col_count])
    return list(raw_row) + [""] * (col_count - len(raw_row))


def _is_blank_row(raw_row: list[Any]) -> bool:
    return all(_cell_text(c) == "" for c in raw_row)


def _header_matches(raw_values: list[list[Any]]) -> bool:
    if not raw_values:
        return False
    first = raw_values[0]
    if not all(isinstance(cell, str) for cell in first):
        return False
    header = tuple(first)
    return header == SHEET_COLUMNS or header in LEGACY_SHEET_COLUMNS


def _load_app_rows(store: Store) -> tuple[list[str], dict[str, dict[str, str]]]:
    ordered_ids: list[str] = []
    rows_by_id: dict[str, dict[str, str]] = {}
    for meta in store.list_recipes():
        rec = store.get(meta.recipe_id)
        if rec is not None:
            ordered_ids.append(rec.recipe_id)
            rows_by_id[rec.recipe_id] = recipe_to_row(rec)
    return ordered_ids, rows_by_id


def _editable_subset(row: dict[str, str]) -> dict[str, str]:
    return {col: row.get(col, "") for col in _EDITABLE_COLUMNS}


def _normalize_sheet_row(padded_raw: list[Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for col, raw_cell in zip(SHEET_COLUMNS, padded_raw):
        out[col] = _normalize_column_value(col, _cell_text(raw_cell))
    return out


def _plan_push_internal(
    store: Store, client: SheetClient
) -> tuple[PushPlan, dict[str, dict[str, str]], int, int]:
    raw_values = client.read_values()
    fp = _fingerprint(raw_values)
    prev_count = len(raw_values)

    ordered_ids, app_rows_by_id = _load_app_rows(store)
    base = store.sheet_base(client.target)

    warnings: list[PushWarning] = []
    preserved_rows: list[list[str]] = []

    if not raw_values:
        for rid in sorted(base):
            warnings.append(
                PushWarning(
                    kind="deleted",
                    recipe_id=rid,
                    message=f"Recipe {rid!r} is missing from the empty Sheet",
                    blocking=True,
                )
            )
    elif not _header_matches(raw_values):
        warnings.append(
            PushWarning(
                kind="header",
                recipe_id=None,
                message="Sheet header row does not match the expected Recipeinator columns",
                blocking=True,
            )
        )
    else:
        data_rows: list[tuple[int, list[Any]]] = []
        id_counts: dict[str, int] = {}
        for sheet_row_no, raw_row in enumerate(raw_values[1:], start=2):
            if _is_blank_row(raw_row):
                continue
            padded = _pad_row(raw_row)
            rid = _cell_text(padded[0])
            data_rows.append((sheet_row_no, padded))
            if rid:
                id_counts[rid] = id_counts.get(rid, 0) + 1

        seen_app_ids: set[str] = set()
        emitted_dup_ids: set[str] = set()

        for sheet_row_no, padded in data_rows:
            rid = _cell_text(padded[0])
            if not rid or rid not in app_rows_by_id:
                preserved_rows.append(
                    [escape_cell(_raw_cell_to_str(cell)) for cell in padded]
                )
                msg = (
                    f"Row {sheet_row_no} has a blank Recipe ID and will be kept after app rows"
                    if not rid
                    else f"Recipe {rid!r} (row {sheet_row_no}) is not in the app and will be kept"
                )
                warnings.append(
                    PushWarning(
                        kind="unknown",
                        recipe_id=rid or None,
                        message=msg,
                        blocking=False,
                    )
                )
                continue

            seen_app_ids.add(rid)
            if id_counts[rid] > 1:
                if rid not in emitted_dup_ids:
                    emitted_dup_ids.add(rid)
                    warnings.append(
                        PushWarning(
                            kind="duplicate",
                            recipe_id=rid,
                            message=f"Recipe {rid!r} appears {id_counts[rid]} times in the Sheet",
                            blocking=True,
                        )
                    )
                continue

            sheet_norm = _normalize_sheet_row(padded)
            sheet_ed = _editable_subset(sheet_norm)
            app_ed = _editable_subset(app_rows_by_id[rid])
            base_ed = base.get(rid)

            if sheet_ed == app_ed:
                continue
            if base_ed is not None and sheet_ed == base_ed:
                continue
            warnings.append(
                PushWarning(
                    kind="changed",
                    recipe_id=rid,
                    message=f"Recipe {rid!r} has unseen edits in the Sheet",
                    blocking=True,
                )
            )

        for rid in sorted(base):
            if rid in app_rows_by_id and rid not in seen_app_ids:
                warnings.append(
                    PushWarning(
                        kind="deleted",
                        recipe_id=rid,
                        message=f"Recipe {rid!r} was removed from the Sheet since the last sync",
                        blocking=True,
                    )
                )

    grid: list[list[str]] = [list(SHEET_COLUMNS)]
    for rid in ordered_ids:
        row_dict = app_rows_by_id[rid]
        grid.append([escape_cell(row_dict[col]) for col in SHEET_COLUMNS])
    grid.extend(preserved_rows)

    plan = PushPlan(
        rows=grid,
        warnings=warnings,
        fingerprint=fp,
        previous_row_count=prev_count,
    )
    app_editable_map = {
        rid: _editable_subset(app_rows_by_id[rid]) for rid in ordered_ids
    }
    return plan, app_editable_map, len(ordered_ids), len(preserved_rows)


def plan_push(store: Store, client: SheetClient) -> PushPlan:
    """Read the Sheet once and return a PushPlan with rows and warnings."""
    plan, _, _, _ = _plan_push_internal(store, client)
    return plan


def _push_with_plan(
    store: Store,
    client: SheetClient,
    *,
    fingerprint: str | None = None,
    force: bool = False,
) -> tuple[PushPlan, PushResult]:
    plan, app_editable_map, written_count, preserved_count = _plan_push_internal(
        store, client
    )
    if fingerprint is not None and plan.fingerprint != fingerprint:
        raise SheetChanged("The Sheet changed since the preview; preview again")
    if plan.needs_confirm and not force:
        raise PushNeedsConfirm(plan)

    rows_to_write = list(plan.rows)
    if plan.previous_row_count > len(rows_to_write):
        blank_row = [""] * len(SHEET_COLUMNS)
        rows_to_write.extend(
            list(blank_row)
            for _ in range(plan.previous_row_count - len(rows_to_write))
        )

    client.write_values(rows_to_write)
    pushed_at = (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )
    store.replace_sheet_base(client.target, app_editable_map, pushed_at=pushed_at)
    logger.info(
        "pushed %d recipe(s), preserved %d row(s)", written_count, preserved_count
    )
    return plan, PushResult(written=written_count, preserved=preserved_count)


def push(
    store: Store,
    client: SheetClient,
    *,
    fingerprint: str | None = None,
    force: bool = False,
) -> PushResult:
    """Push app metadata to the Sheet, refusing unseen edits unless force=True."""
    _, result = _push_with_plan(store, client, fingerprint=fingerprint, force=force)
    return result


def _validate_sheet_row(
    padded_raw: list[Any], sheet_values: dict[str, str]
) -> list[str]:
    reasons: list[str] = []
    for col, raw_cell in zip(SHEET_COLUMNS, padded_raw):
        val = sheet_values[col]
        raw_unescaped = (
            unescape_cell(raw_cell) if isinstance(raw_cell, str) else val
        )
        if _contains_newline(raw_unescaped):
            reasons.append(f"{col}: must not contain a newline")
            continue
        if len(val) > MAX_CELL_CHARS:
            reasons.append(f"{col}: exceeds {MAX_CELL_CHARS} characters")
            continue
        if col == "Title":
            if not val:
                reasons.append("Title: must not be blank")
                continue
            if len(val) > MAX_TITLE_CHARS:
                reasons.append(f"Title: exceeds {MAX_TITLE_CHARS} characters")
                continue
        elif col == "Status":
            if val not in _STATUS_VALUES_SET:
                allowed = ", ".join(STATUS_VALUES)
                reasons.append(
                    f"Status: must be one of {allowed} (Sheet has {val[:60]!r})"
                )
                continue
        elif col == "Flag":
            if val and val not in _FLAG_VALUES_SET:
                allowed = ", ".join(FLAG_VALUES)
                reasons.append(
                    f"Flag: must be one of {allowed} (Sheet has {val[:60]!r})"
                )
                continue
        elif col == "Rating":
            if val and val not in _RATING_VALUES_SET:
                allowed = ", ".join(RATING_VALUES)
                reasons.append(
                    f"Rating: must be one of {allowed} (Sheet has {val[:60]!r})"
                )
                continue
        elif col == "Review":
            if len(val) > REVIEW_MAX_CHARS:
                reasons.append(f"Review: exceeds {REVIEW_MAX_CHARS} characters")
                continue
        elif col == "Source type":
            if val and val not in _SOURCE_TYPES_SET:
                allowed = ", ".join(SOURCE_TYPES)
                reasons.append(
                    f"Source type: must be one of {allowed} (Sheet has {val[:60]!r})"
                )
                continue
        elif col == "Source relation":
            if val and val not in _SOURCE_RELATIONS_SET:
                allowed = ", ".join(SOURCE_RELATIONS)
                reasons.append(
                    f"Source relation: must be one of {allowed} (Sheet has {val[:60]!r})"
                )
                continue
    return reasons


def plan_pull(store: Store, client: SheetClient) -> PullPlan:
    """Read the Sheet and compute a three-way pull diff plan against the app store."""
    raw_values = client.read_values()
    fp = _fingerprint(raw_values)
    _, app_rows_by_id = _load_app_rows(store)
    base = store.sheet_base(client.target)

    if raw_values and not _header_matches(raw_values):
        raise SheetError("the Sheet's header row does not match; push first")

    items: list[PullItem] = []

    if not raw_values:
        for rid in sorted(base):
            items.append(
                PullItem(
                    recipe_id=rid,
                    kind="missing",
                    diffs=(),
                    reasons=(
                        "row is missing from the Sheet (app recipe will not be deleted)",
                    ),
                    sheet_row=0,
                    app_row=app_rows_by_id.get(rid),
                    sheet_values={},
                )
            )
        return PullPlan(items=tuple(items), fingerprint=fp, target=client.target)

    non_blank_rows: list[tuple[int, list[Any], list[Any]]] = []
    id_counts: dict[str, int] = {}
    seen_ids: set[str] = set()

    for sheet_row_no, raw_row in enumerate(raw_values[1:], start=2):
        if _is_blank_row(raw_row):
            continue
        padded = _pad_row(raw_row)
        rid = _cell_text(padded[0])
        non_blank_rows.append((sheet_row_no, raw_row, padded))
        if rid:
            seen_ids.add(rid)
            id_counts[rid] = id_counts.get(rid, 0) + 1

    for sheet_row_no, raw_row, padded in non_blank_rows:
        rid_str = _cell_text(padded[0])
        rid: str | None = rid_str or None
        sheet_values = _normalize_sheet_row(padded)
        app_row = app_rows_by_id.get(rid) if rid is not None else None

        # 1. Formula check (highest precedence)
        formula_cols: list[str] = [
            col
            for col, raw_cell in zip(SHEET_COLUMNS, padded)
            if isinstance(raw_cell, str) and raw_cell.startswith("=")
        ]
        if not formula_cols and any(
            isinstance(c, str) and c.startswith("=")
            for c in raw_row[len(SHEET_COLUMNS) :]
        ):
            formula_cols.append("extra column")
        if formula_cols:
            items.append(
                PullItem(
                    recipe_id=rid,
                    kind="formula",
                    diffs=(),
                    reasons=tuple(
                        f"{col}: contains a formula" for col in formula_cols
                    ),
                    sheet_row=sheet_row_no,
                    app_row=app_row,
                    sheet_values=sheet_values,
                )
            )
            continue

        # 2. Unknown Recipe ID (or blank ID with content)
        if rid is None or app_row is None:
            reason = (
                "blank Recipe ID"
                if rid is None
                else f"Recipe ID {rid!r} is not in the app"
            )
            items.append(
                PullItem(
                    recipe_id=rid,
                    kind="unknown",
                    diffs=(),
                    reasons=(reason,),
                    sheet_row=sheet_row_no,
                    app_row=None,
                    sheet_values=sheet_values,
                )
            )
            continue

        # 3. Validation (precedence: formula > invalid > duplicate > change/conflict)
        validation_reasons = _validate_sheet_row(padded, sheet_values)
        if validation_reasons:
            items.append(
                PullItem(
                    recipe_id=rid,
                    kind="invalid",
                    diffs=(),
                    reasons=tuple(validation_reasons),
                    sheet_row=sheet_row_no,
                    app_row=app_row,
                    sheet_values=sheet_values,
                )
            )
            continue

        # 4. Duplicate Recipe ID
        if id_counts[rid] > 1:
            items.append(
                PullItem(
                    recipe_id=rid,
                    kind="duplicate",
                    diffs=(),
                    reasons=(f"Recipe ID {rid!r} appears more than once in the Sheet",),
                    sheet_row=sheet_row_no,
                    app_row=app_row,
                    sheet_values=sheet_values,
                )
            )
            continue

        # 5. Three-way diff on editable columns
        base_row = base.get(rid)
        diffs: list[FieldDiff] = []
        for col in _EDITABLE_COLUMNS:
            app_val = app_row[col]
            sheet_val = sheet_values[col]
            base_val = base_row.get(col, "") if base_row is not None else None
            if sheet_val == app_val:
                continue
            if base_val is not None and app_val == base_val:
                diffs.append(
                    FieldDiff(
                        column=col,
                        app=app_val,
                        sheet=sheet_val,
                        base=base_val,
                        side="sheet",
                    )
                )
            elif base_val is not None and sheet_val == base_val:
                continue
            else:
                diffs.append(
                    FieldDiff(
                        column=col,
                        app=app_val,
                        sheet=sheet_val,
                        base=base_val,
                        side="conflict",
                    )
                )

        if not diffs:
            continue

        kind = "conflict" if any(d.side == "conflict" for d in diffs) else "change"
        items.append(
            PullItem(
                recipe_id=rid,
                kind=kind,
                diffs=tuple(diffs),
                reasons=(),
                sheet_row=sheet_row_no,
                app_row=app_row,
                sheet_values=sheet_values,
            )
        )

    # Missing rows last
    for rid in sorted(base):
        if rid not in seen_ids:
            items.append(
                PullItem(
                    recipe_id=rid,
                    kind="missing",
                    diffs=(),
                    reasons=(
                        "row is missing from the Sheet (app recipe will not be deleted)",
                    ),
                    sheet_row=0,
                    app_row=app_rows_by_id.get(rid),
                    sheet_values={},
                )
            )

    logger.debug("planned pull with %d item(s)", len(items))
    return PullPlan(items=tuple(items), fingerprint=fp, target=client.target)


def apply_pull(
    store: Store, plan: PullPlan, accepted: Iterable[str]
) -> PullResult:
    """Apply accepted change/conflict items from a PullPlan to the Store."""
    accepted_order = list(dict.fromkeys(accepted))
    accepted_set = set(accepted_order)

    applied: list[str] = []
    skipped: list[tuple[str, str]] = []
    handled: set[str] = set()

    for item in plan.items:
        rid = item.recipe_id
        if rid is None or rid not in accepted_set or rid in handled:
            continue
        handled.add(rid)

        if item.kind not in ("change", "conflict"):
            reason = (
                "; ".join(item.reasons)
                if item.reasons
                else f"row of kind {item.kind!r} cannot be applied"
            )
            skipped.append((rid, reason))
            continue

        current_rec = store.get(rid)
        if current_rec is None:
            skipped.append((rid, "recipe no longer exists in the app"))
            continue

        current_row = recipe_to_row(current_rec)
        if item.app_row is None or current_row != item.app_row:
            skipped.append((rid, "changed in the app since the preview"))
            continue

        diffs_to_apply = (
            [d for d in item.diffs if d.side == "sheet"]
            if item.kind == "change"
            else list(item.diffs)
        )

        info_changes: dict[str, str] = {}
        new_title: str | None = None
        for diff in diffs_to_apply:
            if diff.column == "Title":
                new_title = diff.sheet
            else:
                info_changes[diff.column] = diff.sheet

        try:
            store.update_info(rid, info_changes, title=new_title)
        except ValueError as exc:
            skipped.append((rid, str(exc)))
            continue
        except KeyError:
            skipped.append((rid, "recipe no longer exists in the app"))
            continue

        base_entry = _editable_subset(item.sheet_values)
        store.update_sheet_base(plan.target, {rid: base_entry})
        applied.append(rid)

    for rid in accepted_order:
        if rid not in handled:
            skipped.append((rid, "not in pull plan"))

    logger.info("applied %d pull item(s), skipped %d", len(applied), len(skipped))
    return PullResult(applied=tuple(applied), skipped=tuple(skipped))
