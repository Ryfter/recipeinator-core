from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from recipeinator import agent_ops, useby
from recipeinator.store import open_store
from recipeinator.web import create_app


def test_soonest_comes_first_and_an_item_is_not_listed_twice(tmp_path):
    today = date(2026, 12, 8)
    with open_store(tmp_path / "r.db") as store:
        useby.add(store, "Cream", "2026-12-20")
        useby.add(store, "spinach", "2026-12-09")
        useby.add(store, "cream", "2026-12-07")
        rows = useby.entries(store, today)
        assert [(row["item"], row["when"]) for row in rows] == [("cream", "past its date"), ("spinach", "tomorrow")]
        assert useby.remove(store, "CREAM") and len(useby.entries(store, today)) == 1
        with pytest.raises(ValueError):
            useby.add(store, "eggs", "soon")


def test_page_and_agent_share_the_list(tmp_path):
    app = create_app(tmp_path / "r.db")
    client = TestClient(app)
    day = (date.today() + timedelta(days=1)).isoformat()
    client.post("/pantry/use-by", data={"csrf_token": app.state.csrf_token, "item": "<b>kale", "day": day})
    page = client.get("/pantry").text
    assert "&lt;b&gt;kale" in page and "<b>kale" not in page
    assert "about to go off" in page
    with open_store(tmp_path / "r.db") as store:
        assert agent_ops.call(store, "list_use_by")["items"][0]["when"] == "tomorrow"
