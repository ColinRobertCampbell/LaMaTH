"""/api/spellcheck regression (Phase 1, item 1).

Root cause of the reported 404: app.py serves the route (calcbook/api/app.py) and
calls spelling.available(). Two divergent copies of spelling.py existed; the older one
has no available(), so a stack running it answers 500, and a server process started
before the route was added answers 404. The tests pin the contract so either failure
is caught here rather than by a user's browser.
"""
from __future__ import annotations

import pathlib

from fastapi.testclient import TestClient

from calcbook.api import spelling
from calcbook.api.app import app

client = TestClient(app)
PKG = pathlib.Path(spelling.__file__).resolve().parents[1]


def test_route_is_registered_and_answers_200():
    r = client.post("/api/spellcheck", json={"words": ["teh", "hello"]})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"status", "available", "results"}
    assert body["status"] == "ok"


def test_the_module_exposes_the_contract_the_route_needs():
    assert callable(spelling.available) and callable(spelling.check_words)


def test_there_is_exactly_one_spelling_module_in_the_package():
    found = sorted(str(p.relative_to(PKG)) for p in PKG.rglob("spelling*.py"))
    assert found == [str(pathlib.Path("api") / "spelling.py")], found


def test_misspelling_is_flagged_and_known_words_are_not():
    res = client.post("/api/spellcheck", json={"words": ["teh", "hello", "kg", "2nd"]}).json()
    assert res["available"] is True
    r = res["results"]
    assert r["teh"]["correct"] is False and "the" in r["teh"]["suggestions"]
    assert r["hello"]["correct"] and r["kg"]["correct"] and r["2nd"]["correct"]


def test_without_pyspellchecker_the_route_degrades_instead_of_failing(monkeypatch):
    monkeypatch.setattr(spelling, "_checker", lambda: None)
    res = client.post("/api/spellcheck", json={"words": ["teh"]})
    assert res.status_code == 200
    body = res.json()
    assert body["available"] is False
    assert body["results"]["teh"]["correct"] is True


def test_over_long_tokens_are_never_flagged():
    word = "x" * 500
    res = client.post("/api/spellcheck", json={"words": [word]}).json()
    assert res["results"][word] == {"correct": True, "suggestions": []}


def test_empty_request_is_fine():
    res = client.post("/api/spellcheck", json={"words": []})
    assert res.status_code == 200 and res.json()["results"] == {}
