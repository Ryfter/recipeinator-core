import stat

from recipeinator.web import create_app


def test_form_token_survives_a_restart(tmp_path):
    db = tmp_path / "r.db"
    first = create_app(db).state.csrf_token
    second = create_app(db).state.csrf_token
    assert first == second and len(first) >= 32  # a page left open during an update still submits


def test_each_database_has_its_own_token(tmp_path):
    assert create_app(tmp_path / "a.db").state.csrf_token != create_app(tmp_path / "b.db").state.csrf_token


def test_token_file_is_owner_only_and_not_inside_the_database(tmp_path):
    db = tmp_path / "r.db"
    token = create_app(db).state.csrf_token
    key = tmp_path / "r.db.csrf"
    assert key.read_text().strip() == token
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert token.encode() not in db.read_bytes()


def test_damaged_token_file_is_replaced(tmp_path):
    db = tmp_path / "r.db"
    (tmp_path / "r.db.csrf").write_text("short")
    token = create_app(db).state.csrf_token
    assert len(token) >= 32 and (tmp_path / "r.db.csrf").read_text().strip() == token


def test_memory_database_gets_a_fresh_token():
    assert create_app(":memory:").state.csrf_token != create_app(":memory:").state.csrf_token
