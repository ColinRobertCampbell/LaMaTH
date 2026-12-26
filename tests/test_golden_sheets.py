"""Golden sheets: the shipped example worksheets must evaluate with zero block errors.

The sheet is parsed by the REAL frontend functions (parseRaw, tagSolveGroups,
_syncCriterion, _scenarioFilter, pulled out of worksheet.html and run in Node),
the engine blocks are selected the way evaluate() selects them, and the result is
posted to /api/evaluate. A sheet that parses to the wrong block types, or an
engine error on any line, fails here.

Why not frontend_extract.simulate_evaluate()? It extracts the whole evaluate()
function, which now depends on many page globals (_evalSeq, _variablePartOf,
buildReferenceBlock, ...). Keeping a stub list in step with it is brittle, so this
test extracts only the parsing functions, which have no DOM dependencies.

Under CI (LAMATH_REQUIRE_NODE=1) a missing Node is a failure, not a skip.
"""

from __future__ import annotations

import json
import os
import pathlib

import pytest
from fastapi.testclient import TestClient
from frontend_extract import NODE, grab, run_node

from calcbook.api.app import app

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML_CANDIDATES = [ROOT / "calcbook" / "static" / "worksheet.html", ROOT / "worksheet.html"]
GOLDEN_NAMES = ["demo.json"]
SEARCH_DIRS = [ROOT, ROOT / "examples", ROOT / "calcbook" / "static", ROOT / "tests" / "golden"]

# Block types evaluate() in worksheet.html sends to /api/evaluate.
ENGINE_TYPES = ["variable", "result", "check", "function", "given", "constraint", "unitdef"]

pytestmark = pytest.mark.golden


def _find(candidates):
    for p in candidates:
        if p.is_file():
            return p
    pytest.fail("none of these exist: " + ", ".join(str(c) for c in candidates))


def _golden_path(name: str) -> pathlib.Path:
    return _find([d / name for d in SEARCH_DIRS])


def _array_decl(src: str, name: str) -> str:
    """A multi-line top-level `let NAME = [ ... ];` declaration."""
    i = src.index(f"let {name} = [")
    return src[i : src.index("\n];", i) + 3]


def _const_line(src: str, prefix: str) -> str:
    return next(line for line in src.splitlines() if line.startswith(prefix))


def parse_sheet_with_frontend(sheet: dict) -> dict:
    """Run the real frontend parser over every raw line of `sheet`.

    Returns {"types": [...], "api": [engine blocks as evaluate() would send them]}.
    """
    src = _find(HTML_CANDIDATES).read_text(encoding="utf-8")
    parts = [
        _array_decl(src, "PLOT_OPTION_KEYS"),
        _const_line(src, "const SOLVER_CALL"),
        _const_line(src, "const ODE_TABLE_CALL"),
    ]
    parts += [
        grab(src, n)
        for n in (
            "splitTopLevelArgs",
            "_unquote",
            "parsePlotCall",
            "parseRaw",
            "tagSolveGroups",
            "_scenarioFilter",
            "_syncCriterion",
        )
    ]
    doc = {"activeScenario": sheet.get("activeScenario"), "scenarios": sheet.get("scenarios")}
    raws = [b["raw"] for b in sheet["blocks"]]
    driver = (
        "const doc = " + json.dumps(doc) + ";\n"
        "const document = { querySelectorAll: () => [], querySelector: () => null };\n"
        "let blocks = " + json.dumps(raws) + ".map((raw, i) => "
        "({id: 'k' + i, raw, parsed: parseRaw(raw), result: null}));\n"
        "tagSolveGroups(); blocks.forEach(_syncCriterion);\n"
        "const apiBlocks = [];\n"
        "blocks.forEach((b, idx) => {\n"
        "  if (!_scenarioFilter(b) || !b.parsed || b.parsed.type === 'plot') return;\n"
        "  const ok = Array.isArray(b.parsed) || "
        + json.dumps(ENGINE_TYPES)
        + ".includes(b.parsed.type);\n"
        "  if (!ok) return;\n"
        "  (Array.isArray(b.parsed) ? b.parsed : [b.parsed]).forEach((p, k) => {\n"
        "    p.id = `b${idx}_${k}`; apiBlocks.push(p); });\n"
        "});\n"
        "console.log(JSON.stringify({types: blocks.map(b => Array.isArray(b.parsed) ? 'array' : "
        "(b.parsed && b.parsed.type)), api: apiBlocks}));\n"
    )
    return json.loads(run_node("\n".join(parts) + "\n" + driver))


@pytest.fixture(scope="module", autouse=True)
def _node_available():
    if NODE is None:
        if os.environ.get("LAMATH_REQUIRE_NODE"):
            pytest.fail("Node is required for the golden-sheet tests under CI")
        pytest.skip("node is not installed")


@pytest.mark.parametrize("name", GOLDEN_NAMES)
def test_golden_sheet_has_zero_block_errors(name):
    sheet = json.loads(_golden_path(name).read_text(encoding="utf-8"))
    parsed = parse_sheet_with_frontend(sheet)
    api = parsed["api"]
    assert api, f"{name}: the frontend parser produced no engine blocks"

    client = TestClient(app)
    r = client.post(
        "/api/evaluate",
        json={
            "worksheet": {
                "title": sheet.get("title", "t"),
                "blocks": api,
                "settings": sheet.get("settings") or {},
            }
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    results = body["results"]
    failed = {
        bid: (res.get("error_type"), res.get("error"))
        for bid, res in results.items()
        if res and res.get("status") == "error"
    }
    assert not failed, f"{name}: {len(failed)} block(s) failed: {failed}"
    assert body["errors"] == [], f"{name}: {body['errors']}"
