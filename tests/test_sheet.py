"""Tests for Google Sheet sync (config, store, sheet client/sync, web UI, CLI)."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tomllib
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient
import pytest

from recipeinator import cli as cli_mod
from recipeinator import sheet as sheet_mod
from recipeinator.config import CONFIG_ENV, Config, ConfigError, load_config
from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.sheet import (
    DEFAULT_TAB,
    READ_ONLY_COLUMNS,
    SHEET_COLUMNS,
    SHEETS_API,
    SHEETS_SCOPE,
    TOKEN_URL,
    FieldDiff,
    HttpRequest,
    HttpResponse,
    PullItem,
    PullPlan,
    PushNeedsConfirm,
    SheetChanged,
    SheetClient,
    SheetError,
    SheetSettings,
    apply_pull,
    default_transport,
    escape_cell,
    parse_sheet_id,
    plan_pull,
    plan_push,
    push,
    recipe_to_row,
    settings_from_config,
    unescape_cell,
)
from recipeinator.store import MIGRATIONS, SCHEMA_VERSION, open_store
from recipeinator.web import create_app

FAKE_SHEET_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-"
FAKE_EMAIL = "sheet-bot@demo-project.example.com"
FAKE_KEY_ID = "key-id-99999"
FAKE_TOKEN = "ya29.fake-access-token-secret-value"


@pytest.fixture(autouse=True)
def _isolate_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir(exist_ok=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("APPDATA", str(fake_home / "AppData" / "Roaming"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(fake_home / ".config"))
    for var in (
        CONFIG_ENV,
        "RECIPEINATOR_DB",
        "RECIPEINATOR_SHEET_KEY_FILE",
        "RECIPEINATOR_SHEET_ID",
        "RECIPEINATOR_SHEET_TAB",
    ):
        monkeypatch.delenv(var, raising=False)


def _generate_sa_key(
    tmp_path: Path,
    *,
    filename: str = "sa-key.json",
    email: str = FAKE_EMAIL,
    key_id: str | None = FAKE_KEY_ID,
    token_uri: str | None = None,
) -> tuple[Path, rsa.RSAPrivateKey]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    payload: dict[str, Any] = {
        "type": "service_account",
        "client_email": email,
        "private_key": pem,
    }
    if key_id is not None:
        payload["private_key_id"] = key_id
    if token_uri is not None:
        payload["token_uri"] = token_uri
    key_path = tmp_path / filename
    key_path.write_text(json.dumps(payload), encoding="utf-8")
    return key_path, priv


def _make_recipe(
    recipe_id: str = "oat-bars",
    title: str = "Maple Oat Bars",
    *,
    info: dict[str, str] | None = None,
    ingredients: list[Ingredient] | None = None,
    instructions: list[str] | None = None,
    story: str | None = None,
    notes: str | None = None,
    source_note: str | None = None,
    picture: str | None = None,
) -> Recipe:
    full_info: dict[str, str] = {"Recipe ID": recipe_id}
    if info:
        full_info.update(info)
    return Recipe(
        title=title,
        recipe_id=recipe_id,
        info=full_info,
        ingredients=ingredients
        or [Ingredient("2", "cups", "rolled oats", "toasted")],
        instructions=instructions or ["Bake at 350 F for 20 minutes."],
        story=story,
        notes=notes,
        source_note=source_note,
        picture=picture,
    )


def _seed_store(tmp_path: Path, recipes: list[Recipe]) -> Path:
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as st:
        for rec in recipes:
            probs = st.add_markdown(render_markdown(rec))
            assert probs == [], probs
    return db_path


class FakeSheetServer:
    """In-memory fake Google OAuth + Sheets API v4 transport."""

    def __init__(
        self,
        initial_rows: list[list[Any]] | None = None,
        *,
        expected_tab: str = DEFAULT_TAB,
        token: str = FAKE_TOKEN,
        expires_in: int = 3600,
    ) -> None:
        self.rows: list[list[Any]] = [list(r) for r in (initial_rows or [])]
        self.expected_tab = expected_tab
        self.token = token
        self.expires_in = expires_in
        self.requests: list[HttpRequest] = []
        self.token_calls: int = 0
        self.get_calls: int = 0
        self.put_calls: int = 0
        self.next_error: HttpResponse | None = None
        self.mutate_before_put: Any = None

    def __call__(self, req: HttpRequest) -> HttpResponse:
        self.requests.append(req)
        if req.url == TOKEN_URL and req.method == "POST":
            self.token_calls += 1
            if self.next_error is not None:
                err = self.next_error
                self.next_error = None
                return err
            body = json.dumps(
                {
                    "access_token": self.token,
                    "expires_in": self.expires_in,
                    "token_type": "Bearer",
                }
            ).encode("utf-8")
            return HttpResponse(status=200, body=body)

        if self.next_error is not None:
            err = self.next_error
            self.next_error = None
            return err

        if req.headers.get("Authorization") != f"Bearer {self.token}":
            return HttpResponse(status=401, body=b'{"error":"unauthorized"}')

        if req.method == "GET":
            self.get_calls += 1
            if self.mutate_before_put is not None and self.get_calls >= 2:
                fn = self.mutate_before_put
                self.mutate_before_put = None
                fn(self)
            payload: dict[str, Any] = {
                "range": f"'{self.expected_tab}'!A1:U1000",
                "majorDimension": "ROWS",
            }
            if self.rows:
                payload["values"] = [list(r) for r in self.rows]
            return HttpResponse(
                status=200, body=json.dumps(payload).encode("utf-8")
            )

        if req.method == "PUT":
            self.put_calls += 1
            assert req.body is not None
            data = json.loads(req.body.decode("utf-8"))
            self.rows = [list(r) for r in data["values"]]
            return HttpResponse(
                status=200,
                body=json.dumps({"updatedRows": len(self.rows)}).encode("utf-8"),
            )

        return HttpResponse(status=405, body=b"method not allowed")


# ---------------------------------------------------------------------------
# 1. Packaging & lazy imports
# ---------------------------------------------------------------------------


def test_pyproject_extras_and_lazy_cryptography(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    base_deps = data["project"]["dependencies"]
    assert not any("cryptography" in d or "google" in d or "gspread" in d for d in base_deps)
    opt = data["project"]["optional-dependencies"]
    assert opt["sheets"] == ["cryptography>=42"]
    assert "cryptography>=42" in opt["dev"]

    # Module imports cleanly without cryptography or web stack.
    code = """
import sys
for mod in ("cryptography", "fastapi", "starlette", "uvicorn", "jinja2"):
    sys.modules[mod] = None
import recipeinator.sheet
import recipeinator.cli
print("ok")
"""
    res = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "ok"

    # Missing cryptography raises the pinned SheetError inside signing.
    key_path, _ = _generate_sa_key(tmp_path)
    settings = SheetSettings(key_file=key_path, sheet_id=FAKE_SHEET_ID)
    client = SheetClient(settings, FakeSheetServer())
    monkeypatch.setitem(sys.modules, "cryptography", None)
    monkeypatch.setitem(sys.modules, "cryptography.hazmat", None)
    monkeypatch.setitem(sys.modules, "cryptography.hazmat.primitives", None)
    with pytest.raises(
        SheetError,
        match=r"Google Sheet sync needs the 'cryptography' package: pip install 'recipeinator\[sheets\]'",
    ):
        client.read_values()


# ---------------------------------------------------------------------------
# 2. parse_sheet_id, config.py, and SheetSettings
# ---------------------------------------------------------------------------


def test_parse_sheet_id_and_config_loading(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert parse_sheet_id(FAKE_SHEET_ID) == FAKE_SHEET_ID
    assert parse_sheet_id(f"  {FAKE_SHEET_ID}  ") == FAKE_SHEET_ID
    assert (
        parse_sheet_id(f"https://docs.google.com/spreadsheets/d/{FAKE_SHEET_ID}")
        == FAKE_SHEET_ID
    )
    assert (
        parse_sheet_id(
            f"https://docs.google.com/spreadsheets/d/{FAKE_SHEET_ID}/edit#gid=0"
        )
        == FAKE_SHEET_ID
    )
    assert (
        parse_sheet_id(
            f"https://docs.google.com/spreadsheets/d/{FAKE_SHEET_ID}?usp=sharing"
        )
        == FAKE_SHEET_ID
    )
    assert (
        parse_sheet_id(
            f"https://docs.google.com/spreadsheets/d/{FAKE_SHEET_ID}#gid=42"
        )
        == FAKE_SHEET_ID
    )

    bad_values = [
        "",
        "   ",
        "too-short-12345",
        f"http://docs.google.com/spreadsheets/d/{FAKE_SHEET_ID}/edit",
        f"https://docs.google.com.evil.example/spreadsheets/d/{FAKE_SHEET_ID}/edit",
        f"https://user" + f"@docs.google.com/spreadsheets/d/{FAKE_SHEET_ID}/edit",
        f"https://docs.google.com:8443/spreadsheets/d/{FAKE_SHEET_ID}/edit",
        f"https://docs.google.com/spreadsheets/u/0/d/{FAKE_SHEET_ID}/edit",
        f"https://docs.google.com/spreadsheets/d/{FAKE_SHEET_ID} extra",
        "secret bad!sheet@value",
    ]
    for bad in bad_values:
        with pytest.raises(ValueError) as exc_info:
            parse_sheet_id(bad)
        if bad.strip():
            assert bad.strip() not in str(exc_info.value)

    # Config TOML with relative key path, link sheet_id, blank tab, and forbidden private_key
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    cfg_path = cfg_dir / "config.toml"
    secret_pk = "SUPER-SECRET-PRIVATE-KEY-VALUE"
    cfg_path.write_text(
        f'sheet_key_file = "keys/sa.json"\n'
        f'sheet_id = "https://docs.google.com/spreadsheets/d/{FAKE_SHEET_ID}/edit"\n'
        f'sheet_tab = "   "\n'
        f'private_key = "{secret_pk}"\n',
        encoding="utf-8",
    )
    cfg = load_config(cfg_path)
    err_out = capsys.readouterr().err
    assert "private_key" in err_out
    assert secret_pk not in err_out
    assert cfg.sheet_key_file == cfg_dir / "keys/sa.json"
    assert cfg.sheet_id == FAKE_SHEET_ID
    assert cfg.sheet_tab == DEFAULT_TAB
    assert FAKE_SHEET_ID not in repr(cfg)
    assert "sa.json" not in repr(cfg)

    settings = settings_from_config(cfg)
    assert settings is not None
    assert repr(settings) == "SheetSettings(tab='Recipes')"
    assert str(settings) == "SheetSettings(tab='Recipes')"
    assert FAKE_SHEET_ID not in repr(settings)
    assert "sa.json" not in repr(settings)

    # settings_from_config returns None if either is missing
    assert settings_from_config(Config(sheet_key_file=cfg.sheet_key_file)) is None
    assert settings_from_config(Config(sheet_id=FAKE_SHEET_ID)) is None

    # Bad sheet_id in TOML raises ConfigError without echoing value
    bad_cfg = cfg_dir / "bad.toml"
    bad_cfg.write_text('sheet_id = "secret not a valid sheet!"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid sheet_id: expected a Google Sheet link or id") as exc_info:
        load_config(bad_cfg)
    assert "secret not a valid sheet!" not in str(exc_info.value)

    # Env overrides
    monkeypatch.setenv("RECIPEINATOR_SHEET_KEY_FILE", str(tmp_path / "env-key.json"))
    monkeypatch.setenv("RECIPEINATOR_SHEET_ID", FAKE_SHEET_ID)
    monkeypatch.setenv("RECIPEINATOR_SHEET_TAB", "My Tab")
    env_cfg = load_config(cfg_path)
    assert env_cfg.sheet_key_file == tmp_path / "env-key.json"
    assert env_cfg.sheet_id == FAKE_SHEET_ID
    assert env_cfg.sheet_tab == "My Tab"


# ---------------------------------------------------------------------------
# 3. Cell escaping and recipe_to_row
# ---------------------------------------------------------------------------


def test_escape_unescape_and_recipe_to_row() -> None:
    assert len(SHEET_COLUMNS) == 21
    assert READ_ONLY_COLUMNS == ("Recipe ID", "Last made", "Times made")

    for prefix in ("=", "+", "-", "@", "\t", "\r"):
        val = f"{prefix}payload"
        escaped = escape_cell(val)
        assert escaped == f"'{val}"
        assert unescape_cell(escaped) == val

    assert escape_cell("'Tis the season") == "'Tis the season"
    assert unescape_cell("'Tis the season") == "'Tis the season"
    assert escape_cell("") == ""
    assert unescape_cell("") == ""
    assert unescape_cell("'") == "'"
    assert unescape_cell("''=1") == "''=1"

    rec = _make_recipe(
        "spiced-pear-tart",
        "+Spiced Pear Tart",
        info={
            "Category": "Dessert",
            "Status": "Regular rotation",
            "Flag": "Thumbs up",
            "Rating": "5",
            "Review": "Crisp crust and warm spice",
            "Source type": "Website",
            "Source": "https://example.com/pear-tart",
            "Source relation": "Based on",
            "Creator": "Baker Clara",
            "Tags": "tart, autumn, TART, , dessert",
            "Cookbooks": "Holiday, holiday, Baking",
            "Made": "2026-01-05, bad-date, 2026-02-30, 20261205, 2026-W01-1, 2026-11-18, 2026-04-02",
        },
        story="Secret story that must not go to Sheet",
        notes="Private note that must not go to Sheet",
        source_note="Source note that must not go to Sheet",
        picture="pictures/spiced-pear-tart/0123456789abcdef.jpg",
    )
    row = recipe_to_row(rec)
    assert tuple(row.keys()) == SHEET_COLUMNS
    assert row["Recipe ID"] == "spiced-pear-tart"
    assert row["Title"] == "+Spiced Pear Tart"  # unescaped
    assert row["Tags"] == "tart, autumn, dessert"
    assert row["Cookbooks"] == "Holiday, Baking"
    assert row["Last made"] == "2026-11-18"
    assert row["Times made"] == "3"
    assert row["Family"] == ""

    bare = _make_recipe("bare-toast", "Bare Toast", info={"Made": "nope, 2026-13-01"})
    bare_row = recipe_to_row(bare)
    assert bare_row["Status"] == "Untested"
    assert bare_row["Last made"] == ""
    assert bare_row["Times made"] == ""


# ---------------------------------------------------------------------------
# 4. Store migration 4, sync tables, update_info(title=...)
# ---------------------------------------------------------------------------


def test_store_migration_v4_sync_base_and_update_title(tmp_path: Path) -> None:
    assert SCHEMA_VERSION >= 4
    db_path = tmp_path / "v3.db"
    rec = _make_recipe("chili-pot", "Chili Pot", info={"Category": "Dinner", "Status": "Untested"})
    md = render_markdown(rec)

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            "\n".join(MIGRATIONS[:3]) + "\nPRAGMA user_version = 3;"
        )
        conn.execute(
            """
            INSERT INTO recipes (
                recipe_id, title, category, status, shared_by,
                needs_review, edited_in_app, markdown, search_text, flag, rating
            ) VALUES (?, ?, 'Dinner', 'Untested', '', 0, 0, ?, ?, '', 0)
            """,
            (rec.recipe_id, rec.title, md, rec.title),
        )
        conn.commit()
    finally:
        conn.close()

    with open_store(db_path) as st:
        assert st.sheet_base("target-a") == {}
        assert st.sheet_last_push("target-a") is None

        st.replace_sheet_base(
            "target-a",
            {"chili-pot": {"Title": "Chili Pot", "Category": "Dinner"}},
            pushed_at="2026-12-05T10:00:00Z",
        )
        assert st.sheet_last_push("target-a") == "2026-12-05T10:00:00Z"
        assert st.sheet_base("target-a") == {
            "chili-pot": {"Title": "Chili Pot", "Category": "Dinner"}
        }
        assert st.sheet_base("target-b") == {}

        st.update_sheet_base(
            "target-a",
            {"chili-pot": {"Title": "Smoky Chili Pot", "Category": "Dinner"}},
        )
        assert st.sheet_base("target-a")["chili-pot"]["Title"] == "Smoky Chili Pot"

        # update_info with title validation (errors leave DB untouched)
        before_md = st.get_markdown("chili-pot")
        for bad_title in ("", "   ", "Line1\nLine2", "x" * 201):
            with pytest.raises(ValueError):
                st.update_info("chili-pot", {"Category": "Lunch"}, title=bad_title)
        assert st.get_markdown("chili-pot") == before_md
        assert st.list_recipes()[0].edited_in_app is False

        # Valid title + info change in one transaction; recipe_id unchanged
        st.update_info("chili-pot", {"Category": "Supper"}, title="  Smoky Chili  ")
        updated = st.get("chili-pot")
        assert updated is not None
        assert updated.recipe_id == "chili-pot"
        assert updated.title == "Smoky Chili"
        assert updated.info["Category"] == "Supper"
        assert st.list_recipes()[0].title == "Smoky Chili"


# ---------------------------------------------------------------------------
# 5. SheetClient auth, JWT verification, token cache, range quoting, errors
# ---------------------------------------------------------------------------


def test_sheet_client_jwt_signing_token_cache_and_errors(tmp_path: Path) -> None:
    # Lazy key loading: missing file does not fail in __init__
    missing_path = tmp_path / "does-not-exist-secret-dir" / "key.json"
    missing_client = SheetClient(
        SheetSettings(key_file=missing_path, sheet_id=FAKE_SHEET_ID),
        FakeSheetServer(),
    )
    with pytest.raises(
        SheetError,
        match="the service-account key file was not found",
    ) as exc_info:
        missing_client.read_values()
    assert str(missing_path) not in str(exc_info.value)

    # Invalid key JSON
    bad_key = tmp_path / "bad-key.json"
    bad_key.write_text('{"type":"authorized_user"}', encoding="utf-8")
    bad_client = SheetClient(
        SheetSettings(key_file=bad_key, sheet_id=FAKE_SHEET_ID),
        FakeSheetServer(),
    )
    with pytest.raises(SheetError, match="the service-account key file is not valid"):
        bad_client.read_values()

    # Valid key with malicious token_uri that must be ignored
    key_path, priv = _generate_sa_key(
        tmp_path, token_uri="https://evil.example/steal-jwt"
    )
    now = [1_700_000_000.0]
    server = FakeSheetServer(
        initial_rows=[list(SHEET_COLUMNS)],
        expected_tab="Mom's Recipes",
    )
    client = SheetClient(
        SheetSettings(key_file=key_path, sheet_id=FAKE_SHEET_ID, tab="Mom's Recipes"),
        server,
        clock=lambda: now[0],
    )

    vals = client.read_values()
    assert vals == [list(SHEET_COLUMNS)]
    assert server.token_calls == 1

    # Verify JWT bearer request and RS256 signature
    tok_req = server.requests[0]
    assert tok_req.url == TOKEN_URL
    assert tok_req.headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert tok_req.body is not None
    qs = parse_qs(tok_req.body.decode("ascii"))
    assert qs["grant_type"] == ["urn:ietf:params:oauth:grant-type:jwt-bearer"]
    jwt_str = qs["assertion"][0]
    parts = jwt_str.split(".")
    assert len(parts) == 3
    assert all("=" not in p for p in parts)

    def _b64dec(s: str) -> bytes:
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

    hdr = json.loads(_b64dec(parts[0]))
    claims = json.loads(_b64dec(parts[1]))
    sig = _b64dec(parts[2])
    assert hdr == {"alg": "RS256", "typ": "JWT", "kid": FAKE_KEY_ID}
    assert claims == {
        "iss": FAKE_EMAIL,
        "scope": SHEETS_SCOPE,
        "aud": TOKEN_URL,
        "iat": 1_700_000_000,
        "exp": 1_700_003_600,
    }
    priv.public_key().verify(
        sig,
        f"{parts[0]}.{parts[1]}".encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )

    # Verify GET URL quoting for tab with single quote & FORMULA render option
    get_req = server.requests[1]
    assert get_req.url.startswith(f"{SHEETS_API}/{FAKE_SHEET_ID}/values/")
    parsed_get = urlsplit(get_req.url)
    range_seg = unquote(parsed_get.path.rsplit("/", 1)[-1])
    assert range_seg == "'Mom''s Recipes'!A1:U"
    get_qs = parse_qs(parsed_get.query)
    assert get_qs["valueRenderOption"] == ["FORMULA"]
    assert get_qs["majorDimension"] == ["ROWS"]

    # Token reuse before expiry - 60s
    now[0] = 1_700_000_000.0 + 3539.0
    client.read_values()
    assert server.token_calls == 1

    # Token refresh at expiry - 60s
    now[0] = 1_700_000_000.0 + 3540.0
    client.read_values()
    assert server.token_calls == 2

    # write_values uses valueInputOption=RAW
    client.write_values([list(SHEET_COLUMNS)])
    put_req = server.requests[-1]
    assert put_req.method == "PUT"
    assert "valueInputOption=RAW" in put_req.url
    assert "USER_ENTERED" not in put_req.url
    put_body = json.loads((put_req.body or b"").decode("utf-8"))
    assert put_body["range"] == "'Mom''s Recipes'!A1:U1"
    assert put_body["majorDimension"] == "ROWS"

    # Error mappings (and no secret leakage)
    server.next_error = HttpResponse(403, b"forbidden")
    with pytest.raises(SheetError, match=r"Share the Sheet with the service account \(Editor\)"):
        client.read_values()

    server.next_error = HttpResponse(404, b"not found")
    with pytest.raises(SheetError, match="Sheet not found; check sheet_id"):
        client.read_values()

    server.next_error = HttpResponse(400, b'{"error":{"message":"Unable to parse range: foo"}}')
    with pytest.raises(SheetError, match=r"tab \"Mom's Recipes\" not found in the Sheet"):
        client.read_values()

    server.next_error = HttpResponse(503, b"service unavailable")
    with pytest.raises(SheetError, match=r"Google returned an error \(HTTP 503\)"):
        client.read_values()

    server.next_error = HttpResponse(401, b"bad token")
    with pytest.raises(SheetError, match="authorization failed"):
        client.read_values()

    # Token endpoint error includes safe code only, never error_description
    server.next_error = HttpResponse(
        400,
        json.dumps(
            {
                "error": "invalid_grant",
                "error_description": f"secret {FAKE_EMAIL} {FAKE_SHEET_ID}",
            }
        ).encode("utf-8"),
    )
    with pytest.raises(SheetError, match="authorization failed.*invalid_grant") as exc_info:
        client.read_values()
    assert FAKE_EMAIL not in str(exc_info.value)
    assert FAKE_SHEET_ID not in str(exc_info.value)

    # Transport exception never leaks URL or sheet_id
    def _boom(req: HttpRequest) -> HttpResponse:
        raise RuntimeError(f"failed connecting to {req.url} with {FAKE_SHEET_ID}")

    boom_client = SheetClient(
        SheetSettings(key_file=key_path, sheet_id=FAKE_SHEET_ID), _boom
    )
    with pytest.raises(SheetError, match=r"could not reach Google \(RuntimeError\)") as exc_info:
        boom_client.read_values()
    assert FAKE_SHEET_ID not in str(exc_info.value)
    assert "http" not in str(exc_info.value)
    assert exc_info.value.__cause__ is None

    # default_transport sets httpx/httpcore log levels to WARNING
    logging.getLogger("httpx").setLevel(logging.INFO)
    logging.getLogger("httpcore").setLevel(logging.DEBUG)
    t = default_transport()
    assert callable(t)
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING


# ---------------------------------------------------------------------------
# 6. Push planning, warnings, preservation, clearing, and DB secret scan
# ---------------------------------------------------------------------------


def test_push_lifecycle_warnings_and_secrets_never_in_db(tmp_path: Path) -> None:
    r1 = _make_recipe(
        "apple-cake",
        "+Apple Cake",
        info={"Category": "Dessert", "Status": "Regular rotation", "Tags": "fruit, cake"},
        story="NEVER_TO_SHEET_STORY",
        notes="NEVER_TO_SHEET_NOTES",
        source_note="NEVER_TO_SHEET_SOURCE_NOTE",
        ingredients=[Ingredient("3", "whole", "NEVER_TO_SHEET_ING", None)],
        instructions=["NEVER_TO_SHEET_STEP"],
    )
    r2 = _make_recipe(
        "bean-chili",
        "Bean Chili",
        info={"Category": "Dinner", "Status": "Untested"},
    )
    db_path = _seed_store(tmp_path, [r2, r1])
    key_path, _ = _generate_sa_key(tmp_path)
    server = FakeSheetServer()
    settings = SheetSettings(key_file=key_path, sheet_id=FAKE_SHEET_ID)
    client = SheetClient(settings, server)

    with open_store(db_path) as st:
        # First push to empty sheet
        res = push(st, client)
        assert res.written == 2
        assert res.preserved == 0
        assert server.rows[0] == list(SHEET_COLUMNS)
        # Sorted by (title.casefold(), recipe_id): "+Apple Cake" < "Bean Chili"
        assert server.rows[1][0] == "apple-cake"
        assert server.rows[1][1] == "'+Apple Cake"  # escaped
        assert server.rows[2][0] == "bean-chili"
        assert server.rows[2][19] == ""

        # No body fields sent over the wire
        put_body = (server.requests[-1].body or b"").decode("utf-8")
        for forbidden in (
            "NEVER_TO_SHEET_STORY",
            "NEVER_TO_SHEET_NOTES",
            "NEVER_TO_SHEET_SOURCE_NOTE",
            "NEVER_TO_SHEET_ING",
            "NEVER_TO_SHEET_STEP",
        ):
            assert forbidden not in put_body

        # Re-push with no Sheet changes (even after app edit + Last made edit on Sheet) -> no blocking warnings
        st.update_info("bean-chili", {"Category": "Supper"})
        server.rows[2][19] = "2026-12-05"  # Last made edit ignored on push
        plan_clean = plan_push(st, client)
        assert not plan_clean.needs_confirm
        res2 = push(st, client, fingerprint=plan_clean.fingerprint)
        assert res2.written == 2
        assert server.rows[2][2] == "Supper"
        assert server.rows[2][19] == ""

        # Unseen Sheet edit + unknown row + blank row -> changed blocks, unknown preserved
        server.rows[1][2] = "Breakfast"  # unseen edit to apple-cake
        server.rows.append([""] * len(SHEET_COLUMNS))  # fully blank row -> dropped
        server.rows.append(["custom-note", "Notes row", "keep me"])
        server.rows.append(["", "Blank ID with note"])
        with pytest.raises(PushNeedsConfirm) as exc_info:
            push(st, client)
        kinds = [(w.kind, w.recipe_id, w.blocking) for w in exc_info.value.plan.warnings]
        assert ("changed", "apple-cake", True) in kinds
        assert ("unknown", "custom-note", False) in kinds
        assert ("unknown", None, False) in kinds

        # Forced push overwrites unseen edit, drops blank row, keeps unknown rows, clears leftover rows
        prev_len = len(server.rows)
        assert prev_len == 6
        res3 = push(st, client, force=True)
        assert res3.written == 2
        assert res3.preserved == 2
        assert server.rows[1][2] == "Dessert"
        assert server.rows[3][0] == "custom-note"
        assert server.rows[4][1] == "Blank ID with note"
        # Leftover row 6 cleared to empty strings
        assert len(server.rows) == 6
        assert server.rows[5] == [""] * len(SHEET_COLUMNS)

        # Duplicate row gives ONE duplicate warning and NO changed warning; deleted gives deleted
        dup_row = list(server.rows[1])
        dup_row[2] = "Edited Dup"
        server.rows = [list(SHEET_COLUMNS), server.rows[1], dup_row]  # bean-chili deleted!
        plan_dup = plan_push(st, client)
        dup_warnings = [w for w in plan_dup.warnings if w.recipe_id == "apple-cake"]
        assert [w.kind for w in dup_warnings] == ["duplicate"]
        del_warnings = [w for w in plan_dup.warnings if w.recipe_id == "bean-chili"]
        assert [w.kind for w in del_warnings] == ["deleted"]

        # Forced push collapses duplicates and restores deleted row
        res4 = push(st, client, force=True)
        assert res4.written == 2
        assert [r[0] for r in server.rows[1:3]] == ["apple-cake", "bean-chili"]

        # Fingerprint mismatch raises SheetChanged without writing
        fp_plan = plan_push(st, client)
        server.rows[2][2] = "Changed concurrently"
        puts_before = server.put_calls
        with pytest.raises(SheetChanged):
            push(st, client, fingerprint=fp_plan.fingerprint, force=True)
        assert server.put_calls == puts_before

        # Wrong header emits blocking header warning
        server.rows[0] = ["Wrong", "Header"]
        bad_hdr_plan = plan_push(st, client)
        assert any(w.kind == "header" and w.blocking for w in bad_hdr_plan.warnings)

    # DB file never contains sheet_id, key path, email, key_id, private key, or token
    db_bytes = db_path.read_bytes()
    for secret in (
        FAKE_SHEET_ID.encode(),
        str(key_path).encode(),
        FAKE_EMAIL.encode(),
        FAKE_KEY_ID.encode(),
        FAKE_TOKEN.encode(),
        b"BEGIN PRIVATE KEY",
    ):
        assert secret not in db_bytes


# ---------------------------------------------------------------------------
# 7. Pull planning, precedence, validation, conflicts, stale check, apply
# ---------------------------------------------------------------------------


def test_pull_diffs_validation_precedence_and_apply(tmp_path: Path) -> None:
    r1 = _make_recipe(
        "oat-bars",
        "Oat Bars",
        info={
            "Category": "Dessert",
            "Status": "Untested",
            "Tags": "oats, sweet",
            "Source type": "Family",
            "Family": "Ostrander",
        },
    )
    r2 = _make_recipe(
        "herb-soup",
        "Herb Soup",
        info={"Category": "Dinner", "Status": "Occasional", "Rating": "3"},
    )
    r3 = _make_recipe(
        "lemon-loaf",
        "Lemon Loaf",
        info={"Category": "Baking", "Status": "Untested"},
    )
    r4 = _make_recipe(
        "missing-pie",
        "Missing Pie",
        info={"Category": "Dessert", "Status": "Untested"},
    )
    db_path = _seed_store(tmp_path, [r1, r2, r3, r4])
    key_path, _ = _generate_sa_key(tmp_path)
    server = FakeSheetServer()
    client = SheetClient(SheetSettings(key_file=key_path, sheet_id=FAKE_SHEET_ID), server)

    with open_store(db_path) as st:
        push(st, client)
        # Wrong header -> SheetError
        saved_header = list(server.rows[0])
        server.rows[0] = ["Not", "Matching"]
        with pytest.raises(SheetError, match="header row does not match; push first"):
            plan_pull(st, client)
        server.rows[0] = saved_header

        # Build Sheet edits:
        # - oat-bars: Sheet edits Category & Flag ("thumbs up") & Rating (5.0) & Source type ("Website"),
        #   while app edits Tags -> app-only edit survives on apply_pull!
        # - herb-soup: both app and Sheet edit Category -> conflict!
        # - lemon-loaf: formula in Rating ("=1+1") -> formula > invalid!
        # - missing-pie: removed from Sheet -> missing (app recipe NOT deleted!)
        # - plus an unknown row
        st.update_info("oat-bars", {"Tags": "oats, sweet, cozy"})
        st.update_info("herb-soup", {"Category": "Lunch"})

        rows_by_id = {r[0]: list(r) for r in server.rows[1:]}
        oat = rows_by_id["oat-bars"]
        oat[1] = "Maple Oat Bars"  # Title changed on Sheet
        oat[2] = "Snacks"  # Category changed on Sheet
        oat[4] = "thumbs up"  # case-insensitive enum
        oat[5] = 5.0  # integral float -> "5"
        oat[7] = "website"  # Source type changed (Family column kept as-is!)
        oat[19] = "2026-12-05"  # Last made ignored

        herb = rows_by_id["herb-soup"]
        herb[2] = "Supper"  # conflicts with app "Lunch"

        lemon = rows_by_id["lemon-loaf"]
        lemon[5] = "=1+1"  # formula AND invalid Rating -> formula wins!

        server.rows = [
            list(SHEET_COLUMNS),
            oat,
            herb,
            lemon,
            ["extra-unknown", "Mystery"],
        ]

        plan = plan_pull(st, client)
        by_id = {item.recipe_id: item for item in plan.items}
        assert [i.kind for i in plan.items] == [
            "change",
            "conflict",
            "formula",
            "unknown",
            "missing",
        ]
        assert by_id["oat-bars"].diffs == (
            FieldDiff("Title", "Oat Bars", "Maple Oat Bars", "Oat Bars", "sheet"),
            FieldDiff("Category", "Dessert", "Snacks", "Dessert", "sheet"),
            FieldDiff("Flag", "", "Thumbs up", "", "sheet"),
            FieldDiff("Rating", "", "5", "", "sheet"),
            FieldDiff("Source type", "Family", "Website", "Family", "sheet"),
        )
        assert by_id["herb-soup"].diffs == (
            FieldDiff("Category", "Lunch", "Supper", "Dinner", "conflict"),
        )
        assert by_id["missing-pie"].sheet_row == 0

        # Apply oat-bars (change) and try applying formula & missing -> only oat-bars applied
        res = apply_pull(st, plan, ["oat-bars", "lemon-loaf", "missing-pie"])
        assert res.applied == ("oat-bars",)
        skipped_ids = {rid for rid, _ in res.skipped}
        assert skipped_ids == {"lemon-loaf", "missing-pie"}

        # Verify oat-bars updates + app-only Tags edit survived + Family kept as-is + missing-pie still exists
        updated_oat = st.get("oat-bars")
        assert updated_oat is not None
        assert updated_oat.title == "Maple Oat Bars"
        assert updated_oat.info["Category"] == "Snacks"
        assert updated_oat.info["Flag"] == "Thumbs up"
        assert updated_oat.info["Rating"] == "5"
        assert updated_oat.info["Source type"] == "Website"
        assert updated_oat.info["Family"] == "Ostrander"
        assert updated_oat.info["Tags"] == "oats, sweet, cozy"
        assert st.get("missing-pie") is not None

        # Stale check: modify herb-soup in app before applying old plan
        st.update_info("herb-soup", {"Category": "Brunch"})
        res_stale = apply_pull(st, plan, ["herb-soup"])
        assert res_stale.applied == ()
        assert res_stale.skipped == (("herb-soup", "changed in the app since the preview"),)

        # Invalid validation reasons & precedence (invalid > duplicate)
        bad_row = list(rows_by_id["lemon-loaf"])
        bad_row[1] = ""  # blank Title
        bad_row[2] = "Line1\nLine2"  # newline
        bad_row[3] = ""  # blank Status (invalid)
        bad_row[4] = "Sideways"  # bad Flag
        bad_row[5] = "0"  # bad Rating
        bad_row[6] = "r" * 281  # Review > 280
        bad_row[7] = "Carrier pigeon"  # bad Source type
        bad_row[9] = "Copied from"  # bad Source relation
        bad_row[10] = "c" * 1001  # > 1000 chars
        good_dup = list(rows_by_id["lemon-loaf"])
        good_dup[5] = "4"
        server.rows = [list(SHEET_COLUMNS), bad_row, good_dup]
        inv_plan = plan_pull(st, client)
        assert [i.kind for i in inv_plan.items[:2]] == ["invalid", "duplicate"]
        reasons = inv_plan.items[0].reasons
        assert len(reasons) == 9
        for col_name in (
            "Title",
            "Category",
            "Status",
            "Flag",
            "Rating",
            "Review",
            "Source type",
            "Source relation",
            "Creator",
        ):
            assert any(col_name in r for r in reasons), col_name


# ---------------------------------------------------------------------------
# 8. Web UI routes, CSRF, 400/409/502, pending pull cap, escaping
# ---------------------------------------------------------------------------


def test_web_sheet_routes_and_security(tmp_path: Path) -> None:
    rec = _make_recipe(
        "berry-tart",
        "Berry Tart",
        info={"Category": "Dessert", "Status": "Untested"},
    )
    db_path = _seed_store(tmp_path, [rec])

    # Unconfigured app
    unconf_app = create_app(db_path)
    unconf_client = TestClient(unconf_app)
    nav_html = unconf_client.get("/").text
    assert 'href="/sheet"' in nav_html
    get_unconf = unconf_client.get("/sheet")
    assert get_unconf.status_code == 200
    assert "Google Sheets API" in get_unconf.text
    for ep in ("/sheet/push/preview", "/sheet/push", "/sheet/pull", "/sheet/pull/apply"):
        # Without CSRF -> 403
        assert unconf_client.post(ep).status_code == 403
        # With CSRF -> 400 "Sheet sync is not set up"
        resp = unconf_client.post(ep, data={"csrf_token": unconf_app.state.csrf_token})
        assert resp.status_code == 400
        assert "Sheet sync is not set up" in resp.text

    # Configured app
    key_path, _ = _generate_sa_key(tmp_path)
    server = FakeSheetServer()
    settings = SheetSettings(key_file=key_path, sheet_id=FAKE_SHEET_ID, tab="Recipes")
    app = create_app(db_path, sheet_settings=settings, sheet_transport=server)
    client = TestClient(app)
    csrf = app.state.csrf_token

    page = client.get("/sheet")
    assert page.status_code == 200
    assert "Sheet sync is set up" in page.text
    assert "Recipes" in page.text
    assert "Editor" in page.text
    assert FAKE_SHEET_ID not in page.text
    assert str(key_path) not in page.text
    assert FAKE_EMAIL not in page.text

    # Push preview -> push
    prev = client.post("/sheet/push/preview", data={"csrf_token": csrf})
    assert prev.status_code == 200
    fp_match = re.search(r'name="fingerprint" value="([^"]+)"', prev.text)
    assert fp_match is not None
    fp = fp_match.group(1)

    pushed = client.post(
        "/sheet/push", data={"csrf_token": csrf, "fingerprint": fp}
    )
    assert pushed.status_code == 200
    assert "Rows written: 1" in pushed.text

    # Unseen edit on Sheet -> preview has confirm_overwrite checkbox; push without it -> 409; with it -> 200
    server.rows[1][2] = "<script>alert(1)</script>"
    prev2 = client.post("/sheet/push/preview", data={"csrf_token": csrf})
    assert prev2.status_code == 200
    assert 'name="confirm_overwrite"' in prev2.text
    assert "Overwrite the Sheet edits listed above" in prev2.text
    fp2 = re.search(r'name="fingerprint" value="([^"]+)"', prev2.text).group(1)  # type: ignore[union-attr]

    blocked = client.post(
        "/sheet/push", data={"csrf_token": csrf, "fingerprint": fp2}
    )
    assert blocked.status_code == 409
    assert "berry-tart" in blocked.text

    # Stale fingerprint -> 409
    stale = client.post(
        "/sheet/push",
        data={
            "csrf_token": csrf,
            "fingerprint": "0" * 64,
            "confirm_overwrite": "1",
        },
    )
    assert stale.status_code == 409
    assert "The Sheet changed since the preview; preview again" in stale.text

    # Pull preview escapes values and checks change box; pending_sheet_pulls capped at 8
    pull_prev = client.post("/sheet/pull", data={"csrf_token": csrf})
    assert pull_prev.status_code == 200
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in pull_prev.text
    assert "<script>alert(1)</script>" not in pull_prev.text
    assert re.search(
        r'<input type="checkbox" name="accept" value="berry-tart"[^>]*checked',
        pull_prev.text,
    )
    tok = re.search(r'name="token" value="([^"]+)"', pull_prev.text).group(1)  # type: ignore[union-attr]

    for _ in range(9):
        client.post("/sheet/pull", data={"csrf_token": csrf})
    assert len(app.state.pending_sheet_pulls) == 8
    assert tok not in app.state.pending_sheet_pulls

    # Reusing expired token -> 400
    expired = client.post(
        "/sheet/pull/apply", data={"csrf_token": csrf, "token": tok}
    )
    assert expired.status_code == 400

    # Apply latest token -> 200
    latest_tok = next(reversed(app.state.pending_sheet_pulls))
    applied = client.post(
        "/sheet/pull/apply",
        data={"csrf_token": csrf, "token": latest_tok, "accept": "berry-tart"},
    )
    assert applied.status_code == 200
    assert "berry-tart" in applied.text

    # Token cached across all requests on this app
    assert server.token_calls == 1

    # SheetError -> 502 with safe message
    server.next_error = HttpResponse(403, b"forbidden")
    err_resp = client.post("/sheet/pull", data={"csrf_token": csrf})
    assert err_resp.status_code == 502
    assert "Share the Sheet with the service account (Editor)" in err_resp.text
    assert "Traceback" not in err_resp.text


# ---------------------------------------------------------------------------
# 9. CLI sheet commands and serve --config
# ---------------------------------------------------------------------------


def test_cli_sheet_status_push_pull_and_serve_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    r1 = _make_recipe("oat-bars", "Oat Bars", info={"Category": "Dessert", "Status": "Untested"})
    r2 = _make_recipe("pea-soup", "Pea Soup", info={"Category": "Dinner", "Status": "Untested"})
    db_path = _seed_store(tmp_path, [r1, r2])

    # Unconfigured status -> 0; push/pull -> 2 naming sheet_key_file and sheet_id
    assert cli_mod.main(["sheet", "status", "--db", str(db_path)]) == 0
    assert "no" in capsys.readouterr().out.lower()

    assert cli_mod.main(["sheet", "push", "--db", str(db_path)]) == 2
    err = capsys.readouterr().err
    assert "sheet_key_file" in err and "sheet_id" in err

    assert cli_mod.main(["sheet", "pull", "--db", str(db_path)]) == 2
    capsys.readouterr()

    # Write config.toml
    key_path, _ = _generate_sa_key(tmp_path)
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        f'sheet_key_file = "{key_path.name}"\n'
        f'sheet_id = "{FAKE_SHEET_ID}"\n'
        f'sheet_tab = "Recipes"\n',
        encoding="utf-8",
    )
    server = FakeSheetServer()
    monkeypatch.setattr(sheet_mod, "default_transport", lambda: server)

    # Configured status (no network call)
    assert cli_mod.main(["sheet", "status", "--db", str(db_path), "--config", str(cfg_path)]) == 0
    out = capsys.readouterr().out
    assert "Configured: yes" in out
    assert "Recipes" in out
    assert FAKE_SHEET_ID not in out
    assert FAKE_EMAIL not in out
    assert str(key_path) not in out
    assert server.requests == []

    # Clean push -> 0
    assert cli_mod.main(["sheet", "push", "--db", str(db_path), "--config", str(cfg_path)]) == 0
    out = capsys.readouterr().out
    assert "2" in out

    # Unseen edit -> push without --force returns 3 naming recipe id and --force
    server.rows[1][2] = "Snacks"
    assert cli_mod.main(["sheet", "push", "--db", str(db_path), "--config", str(cfg_path)]) == 3
    out = capsys.readouterr().out
    assert "oat-bars" in out and "--force" in out

    # Make pea-soup a conflict too
    with open_store(db_path) as st:
        st.update_info("pea-soup", {"Category": "Lunch"})
    server.rows[2][2] = "Supper"

    # Pull without accept applies nothing
    assert cli_mod.main(["sheet", "pull", "--db", str(db_path), "--config", str(cfg_path)]) == 0
    out = capsys.readouterr().out
    assert "oat-bars" in out and "Snacks" in out
    assert "pea-soup" in out and "Supper" in out
    with open_store(db_path) as st:
        assert st.get("oat-bars").info["Category"] == "Dessert"  # type: ignore[union-attr]

    # Pull with --accept-changes applies oat-bars only, never conflict pea-soup
    assert (
        cli_mod.main(
            ["sheet", "pull", "--db", str(db_path), "--config", str(cfg_path), "--accept-changes"]
        )
        == 0
    )
    capsys.readouterr()
    with open_store(db_path) as st:
        assert st.get("oat-bars").info["Category"] == "Snacks"  # type: ignore[union-attr]
        assert st.get("pea-soup").info["Category"] == "Lunch"  # type: ignore[union-attr]

    # Pull with explicit --accept pea-soup applies the conflict
    assert (
        cli_mod.main(
            ["sheet", "pull", "--db", str(db_path), "--config", str(cfg_path), "--accept", "pea-soup"]
        )
        == 0
    )
    capsys.readouterr()
    with open_store(db_path) as st:
        assert st.get("pea-soup").info["Category"] == "Supper"  # type: ignore[union-attr]

    # SheetError -> exit 1
    server.next_error = HttpResponse(404, b"missing")
    assert cli_mod.main(["sheet", "pull", "--db", str(db_path), "--config", str(cfg_path)]) == 1
    capsys.readouterr()

    # serve --config with invalid config -> exit 2
    bad_cfg = tmp_path / "bad.toml"
    bad_cfg.write_text('sheet_id = "bad"\n', encoding="utf-8")
    assert cli_mod.main(["serve", "--db", str(db_path), "--config", str(bad_cfg)]) == 2
    capsys.readouterr()

    # serve --config passes sheet_settings to create_app
    captured: dict[str, Any] = {}

    def _fake_uvicorn_run(app: Any, host: str, port: int) -> None:
        captured["sheet_settings"] = app.state.sheet_settings

    import uvicorn

    monkeypatch.setattr(uvicorn, "run", _fake_uvicorn_run)
    assert cli_mod.main(["serve", "--db", str(db_path), "--config", str(cfg_path)]) == 0
    assert captured["sheet_settings"] == SheetSettings(
        key_file=key_path, sheet_id=FAKE_SHEET_ID, tab="Recipes"
    )


def test_escape_cell_handles_newline_and_leading_whitespace() -> None:
    for val in ("\n=HYPERLINK(\"https://example.com\")", "  =SUM(A1:A2)", " +1", " -2", " @cmd"):
        escaped = escape_cell(val)
        assert escaped == "'" + val
        assert unescape_cell(escaped) == val
    assert escape_cell("  normal text") == "  normal text"
    assert unescape_cell("''=1") == "''=1"


def test_sheet_settings_rejects_traversal_sheet_id(tmp_path: Path) -> None:
    key_path, _ = _generate_sa_key(tmp_path)
    with pytest.raises(ValueError):
        SheetSettings(key_file=key_path, sheet_id="..")
    with pytest.raises(ValueError):
        SheetSettings(key_file=key_path, sheet_id="../other")


def test_read_values_rejects_non_list_row_entries(tmp_path: Path) -> None:
    key_path, _ = _generate_sa_key(tmp_path)

    def _bad_rows(req: HttpRequest) -> HttpResponse:
        if req.url == TOKEN_URL:
            return HttpResponse(200, json.dumps({"access_token": FAKE_TOKEN, "expires_in": 3600}).encode())
        return HttpResponse(200, json.dumps({"values": [None]}).encode())

    client = SheetClient(SheetSettings(key_file=key_path, sheet_id=FAKE_SHEET_ID), _bad_rows)
    with pytest.raises(SheetError, match="unexpected response"):
        client.read_values()


def test_push_does_not_emit_false_deleted_warning_when_removed_from_app(tmp_path: Path) -> None:
    key_path, _ = _generate_sa_key(tmp_path)
    db_path = tmp_path / "recipes.db"
    server = FakeSheetServer()
    client = SheetClient(SheetSettings(key_file=key_path, sheet_id=FAKE_SHEET_ID), server)

    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(_make_recipe("oat-bars", "Maple Oat Bars"))) == []
        assert st.add_markdown(render_markdown(_make_recipe("pea-soup", "Split Pea Soup"))) == []
        push(st, client)

        # Remove pea-soup from the app DB while it still exists on the Sheet.
        st._conn.execute("DELETE FROM recipes WHERE recipe_id = ?", ("pea-soup",))
        st._conn.commit()
        plan = plan_push(st, client)

    kinds = [(w.kind, w.recipe_id, w.blocking) for w in plan.warnings]
    assert ("unknown", "pea-soup", False) in kinds
    assert not any(w.kind == "deleted" and w.recipe_id == "pea-soup" for w in plan.warnings)
    assert not plan.needs_confirm
