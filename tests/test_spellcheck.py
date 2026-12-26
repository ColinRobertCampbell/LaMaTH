"""Spell check: the pure helper, the /api/spellcheck route the page depends on, and the page itself."""
import pytest

pytest.importorskip("spellchecker", reason="pyspellchecker not installed")

from calcbook.api import spelling


# ------------------------------------------------------------------ helper
def test_helper_flags_misspellings_and_offers_suggestions():
    out = spelling.check_words(["beam", "defleciton", "kg", "2nd", "ab"])
    assert out["beam"]["correct"] is True
    assert out["defleciton"]["correct"] is False and "deflection" in out["defleciton"]["suggestions"]
    assert all(out[w]["correct"] for w in ("kg", "2nd", "ab"))          # short / digit-bearing tokens are never flagged


def test_helper_reports_availability():
    assert spelling.available() is True


def test_helper_degrades_to_everything_correct_without_the_package(monkeypatch):
    monkeypatch.setattr(spelling, "_checker", lambda: None)
    assert spelling.available() is False
    out = spelling.check_words(["defleciton"])
    assert out["defleciton"]["correct"] is True and out["defleciton"]["disabled"] is True


# ------------------------------------------------------------------ route
@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    from calcbook.api.app import app
    return TestClient(app)


def test_route_exists_and_matches_the_contract_the_page_expects(client):
    r = client.post("/api/spellcheck", json={"words": ["beam", "defleciton"]})
    assert r.status_code == 200                                         # a 404 makes the page disable spell check
    body = r.json()
    assert body["available"] is True
    assert body["results"]["beam"] == {"correct": True, "suggestions": []}
    assert body["results"]["defleciton"]["correct"] is False
    assert "deflection" in body["results"]["defleciton"]["suggestions"]


def test_route_empty_and_oversized_requests(client):
    assert client.post("/api/spellcheck", json={"words": []}).json()["results"] == {}
    assert client.post("/api/spellcheck", json={"words": ["a"] * 501}).status_code == 422
    long_word = "x" * 200
    r = client.post("/api/spellcheck", json={"words": [long_word, "defleciton"]}).json()
    assert r["results"][long_word]["correct"] is True and r["results"]["defleciton"]["correct"] is False


def test_route_reports_when_the_package_is_missing(client, monkeypatch):
    monkeypatch.setattr(spelling, "_checker", lambda: None)
    r = client.post("/api/spellcheck", json={"words": ["defleciton"]})
    assert r.status_code == 200 and r.json()["available"] is False      # page shows a notice instead of failing silently
