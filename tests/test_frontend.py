"""worksheet.html line parsing, executed with node against the real source."""
import json

import pytest

from frontend_extract import HTML, NODE, grid_to_matrix, js_source, line_const, render_parsed, run_node, simulate_evaluate

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def parse(lines):
    script = js_source("splitTopLevelArgs", "_unquote", "parsePlotCall", "parseRaw",
                       consts=(line_const("const PLOT_OPTION_KEYS"),))
    script += f"\nfor (const t of {json.dumps(lines)}) console.log(JSON.stringify(parseRaw(t)));"
    return [json.loads(l) for l in run_node(script).strip().splitlines()]


@pytest.mark.parametrize("line", ["x < 5", "x <= 5", "x >= 0", "x > 1", "a == b", "x != 3",
                                  "norm([3,4]) == 5", "0 <= x <= 4"])
def test_comparisons_are_checks_not_definitions(line):
    (p,) = parse([line])
    assert p["type"] == "check" and p["expr"] == line


@pytest.mark.parametrize("line, kind, name", [
    ("x : 5", "variable", "x"),
    ("y := 2*x", "variable", "y"),
    ("F : A[] * N", "variable", "F"),
    ("z := diff(x^2)", "variable", "z"),
    ("ok : x <= 3", "variable", "ok"),
    ("A[0,1] =", "result", "A[0,1]"),
    ("det(A) =", "result", "det(A)"),
])
def test_assignments_still_parse(line, kind, name):
    (p,) = parse([line])
    assert p["type"] == kind and p["name"] == name


def test_function_definitions_headings_plots_unchanged():
    f, h, pl = parse(["y(t) : 2*t", "## Title", "plot(x^2, xmin=-2)"])
    assert f["type"] == "function" and f["name"] == "y" and f["params"] == ["t"]
    assert h == {"type": "heading", "level": 2, "text": "Title"}
    assert pl["type"] == "plot" and pl["options"] == {"xmin": "-2"}


# --------------------------------------------------------------- solve blocks
def test_given_keyword_is_case_insensitive():
    assert parse(["Given", "given", "GIVEN"]) == [{"type": "given"}] * 3


def test_lines_between_given_and_solver_call_become_constraints():
    out = simulate_evaluate(["x : 1", "Given", "x^2 == 9", "x > 0", "sol : find(x)", "y <= 3"])
    assert out["types"] == ["variable", "given", "constraint", "constraint", "variable", "check"]
    assert [b["type"] for b in out["sent"]] == ["variable", "given", "constraint", "constraint", "variable", "check"]


def test_group_ends_at_an_ordinary_definition_but_not_at_headings_or_prose():
    out = simulate_evaluate(["Given", "x == 1", "k : 2", "x == 3"])
    assert out["types"] == ["given", "constraint", "variable", "check"]
    out = simulate_evaluate(["Given", "## note", "x == 1", "sol : minimize(f, x)"])
    assert out["types"] == ["given", "heading", "constraint", "variable"]


@pytest.mark.parametrize("call", ["find(x)", "Find(x)", "minerr(x)", "minimize(f, x)", "maximize(f, x)", "FIND(x)"])
def test_every_solver_call_closes_the_group(call):
    out = simulate_evaluate(["Given", "x == 1", f"sol : {call}", "x == 2"])
    assert out["types"] == ["given", "constraint", "variable", "check"]


def test_constraints_revert_to_checks_when_the_given_line_goes_away():
    script = js_source("splitTopLevelArgs", "_unquote", "parsePlotCall", "parseRaw", "tagSolveGroups",
                       consts=(line_const("const PLOT_OPTION_KEYS"), line_const("const SOLVER_CALL")))
    script += """
let blocks = [{parsed: parseRaw('Given')}, {parsed: parseRaw('x < 1')}, {parsed: parseRaw('sol : find(x)')}];
tagSolveGroups(); const first = blocks.map(b => b.parsed.type);
blocks.splice(0, 1); tagSolveGroups(); const second = blocks.map(b => b.parsed.type);
console.log(JSON.stringify({first, second}));
"""
    out = json.loads(run_node(script))
    assert out["first"] == ["given", "constraint", "variable"]
    assert out["second"] == ["check", "variable"]


def test_given_and_constraint_lines_render_as_math_not_pass_fail():
    given, c1, c2, c3, c4 = render_parsed([
        {"type": "given"},
        {"type": "constraint", "expr": "x <= 5"},
        {"type": "constraint", "expr": "alpha^2 >= 1"},
        {"type": "constraint", "expr": "a != b"},
        {"type": "constraint", "expr": "x^2 + y^2 == 4 & <b>"},
    ])
    assert "mc-given" in given and ">Given<" in given
    # constraints render as KaTeX targets: the math is in data-tex as LaTeX, not as unicode text
    assert "mc-constraint" in c1 and "\\le" in c1 and "&lt;=" not in c1 and "PASS" not in c1 and "FAIL" not in c1
    assert "\\alpha" in c2 and "\\ge" in c2
    assert "\\ne" in c3
    assert "x^{2}\\,+\\,y^{2}\\,=\\,4" in c4 and "&amp;" in c4 and "<b>" not in c4          # user text is escaped


def test_help_markup_is_balanced():
    text = HTML.read_text(encoding="utf-8")
    help_start = text.index("Solve blocks &amp; optimization")
    graphing_h3 = text.index(">Graphing</h3>", help_start)
    section = text[text.rindex("<div>", 0, help_start): text.rindex("<div>", 0, graphing_h3)]
    for tag in ("div", "table", "tr", "td"):
        assert section.count(f"<{tag}") == section.count(f"</{tag}>"), tag
    assert "Differential equations (ODEs)" in section and "dimensionless" in section


# --------------------------------------------------------------- one-line `name = expr`
def test_one_line_assignment_with_result_is_sent_as_two_blocks():
    out = simulate_evaluate(["k : 3", "y = k + 1"])
    assert out["types"] == ["variable", "array"]
    sent = out["sent"]
    assert [(b["id"], b["type"]) for b in sent] == [("b0_0", "variable"), ("b1_0", "variable"), ("b1_1", "result")]
    assert sent[1]["name"] == "y" and sent[1]["expr"] == "k + 1" and sent[2]["name"] == "y"


def test_results_are_mapped_back_per_part_for_array_lines():
    results = {"b0_0": {"status": "ok", "n": 0}, "b1_0": {"status": "ok", "n": 1}, "b1_1": {"status": "ok", "n": 2}}
    out = simulate_evaluate(["k : 3", "y = k + 1"], results)
    assert out["results"][0] == {"status": "ok", "n": 0}                          # plain lines stay objects
    assert out["results"][1] == [{"status": "ok", "n": 1}, {"status": "ok", "n": 2}]


def test_one_line_solver_call_closes_the_group():
    out = simulate_evaluate(["Given", "x == 1", "sol = find(x)", "x == 2"])
    assert out["types"] == ["given", "constraint", "array", "check"]


def test_one_line_assignment_round_trips_through_the_real_backend():
    from fastapi.testclient import TestClient
    from calcbook.api.app import app
    out = simulate_evaluate(["k : 3", "y = k + 1", "x : 1", "Given", "x^2 == 9", "sol = find(x)"])
    r = TestClient(app).post("/api/evaluate", json={"worksheet": {"title": "t", "blocks": out["sent"]}})
    assert r.status_code == 200 and r.json()["errors"] == []
    res = r.json()["results"]
    assert res["b1_1"]["display"]["display"] == "4"
    assert res["b5_1"]["display"]["display"] == "3"


# --------------------------------------------------------------- grid paste -> matrix
@pytest.mark.parametrize("text, expected", [
    ("1\t2\n3\t4", "[[1, 2], [3, 4]]"),
    ("1\t2\r\n3\t4\r\n", "[[1, 2], [3, 4]]"),                       # Excel: CRLF and a trailing newline
    ("1.5\t-2e3\n.5\t+4", "[[1.5, -2e3], [.5, +4]]"),
    (" 1 \t 2 ", "[[1, 2]]"),                                            # a single row
    ("1,2,3\n4,5,6", "[[1, 2, 3], [4, 5, 6]]"),                          # CSV over several lines
    ("1\t2\t3\n4\t5\t6\n7\t8\t9", "[[1, 2, 3], [4, 5, 6], [7, 8, 9]]"),
])
def test_numeric_grids_become_matrix_literals(text, expected):
    assert grid_to_matrix([text]) == [expected]


@pytest.mark.parametrize("text", [
    "", "1,2,3", "1\n2\n3", "1\t2\n3", "a\tb\n1\t2", "x : 1\ny : 2", "1\t\n3\t4", "1\t2\n\n3\t4",
    "1,000\t2", "f(1,2)", "1 2\n3 4",
])
def test_everything_else_is_left_to_smart_paste(text):
    assert grid_to_matrix([text]) == [None]


def test_grid_matrix_is_a_valid_engine_matrix():
    from helpers import evaluate
    (matrix,) = grid_to_matrix(["1\t2\n3\t4"])
    r = evaluate(f"A : {matrix}", "d : det(A)")
    assert r.num("d") == -2


def test_grid_check_runs_before_smart_paste_splits_lines():
    src = HTML.read_text(encoding="utf-8")
    handler = src[src.index("ta.addEventListener('paste'"):]
    assert handler.index("gridToMatrixText(pastedText)") < handler.index("pastedText.includes(")


# --------------------------------------------------------------- SciPy source tagging hooks (modal-independent parts)
def test_scipy_tag_hooks_are_wired():
    src = HTML.read_text(encoding="utf-8")
    assert ".line.from-scipy::after" in src and 'attr(data-src)' in src
    assert "line.classList.add('from-scipy');" in src
    listener = src[src.index("ta.addEventListener('input'"):]
    listener = listener[:listener.index("ta.addEventListener('blur'")]
    assert "line.classList.remove('from-scipy');" in listener
    assert "b.source = null;" not in listener          # source is kept on edit, for provenance
    assert "source" not in src[src.index("function parseRaw("):src.index("function renderParsed")]   # API payload never carries it


# --------------------------------------------------------------- ƒx formulas modal (notes: openFormulas / insertFormula)
def formula_script(setup: str, body: str) -> dict:
    src = HTML.read_text(encoding="utf-8")
    from frontend_extract import grab
    funcs = [grab(src, n) for n in ("splitTopLevelArgs", "_unquote", "parsePlotCall", "parseRaw",
                                    "closeFormulas", "insertFormula")]
    funcs.append(grab(src, "openFormulas", "async function"))
    stubs = """
const window = {_editingEnabled: true};   // pushUndo() refuses mutations in read-only mode
const elements = {'formulas-modal': {classList: {add() { elements.opened = true; }, remove() { elements.opened = false; }}},
                  'formulas-search': {value: 'x', focus() {}}};
let ACTIVE_ID = null;
const document = {
  getElementById: (id) => elements[id],
  // `.line.editing .raw` is the active line's textarea: pushUndo() -> commitActiveEdit() reads its value
  // back into the block, so it must hold the block's own text
  querySelector: (sel) => ACTIVE_ID === null ? null
    : (sel === '.line.editing' ? {} : {value: (blocks.find(b => b.id === ACTIVE_ID) || {}).raw,
                                      closest: () => ({dataset: {id: ACTIVE_ID}})}),
};
let rendered = 0, evaluated = 0;
function render() { rendered++; } function evaluate() { evaluated++; }
let formulaLibrary = {items: []};
function renderFormulaList() {} function setFormulaStatus() {}
const API = {};
"""
    script = (line_const("const PLOT_OPTION_KEYS") + "\n" + stubs + "\n".join(funcs) + "\n" + setup +
              "\n(async () => {\n" + body + "\n})();")
    return json.loads(run_node(script))


# a library item carries its own id and source; the page tags the inserted blocks from them
ITEM = {"id": "codata.c_0", "source": "scipy", "title": "Speed of light in vacuum",
        "equation": "c_0 : 299792458.0 m/s"}
BLOCKS = "let blocks = ['a', 'b', 'c', 'd'].map(n => ({id: n, raw: n + ' : 1', parsed: null, result: null, editing: false}));"
SUMMARY = "console.log(JSON.stringify({ids: blocks.map(b => b.id), sources: blocks.map(b => b.source || null), " \
          "editing: blocks.map(b => b.editing), types: blocks.map(b => b.parsed && b.parsed.type), idx: window.formulaInsertIndex === undefined ? 'undef' : window.formulaInsertIndex, " \
          "rendered, evaluated, opened: elements.opened}));"


def test_insert_formula_at_the_line_control_position_tags_only_the_formula_blocks():
    out = formula_script(BLOCKS, f"window.formulaInsertIndex = 2; insertFormula({json.dumps(ITEM)}); {SUMMARY}")
    assert len(out["ids"]) == 7 and out["ids"][:2] == ["a", "b"] and out["ids"][5:] == ["c", "d"]
    assert out["sources"] == [None, None, "scipy", "scipy", None, None, None]      # the blank line is not tagged
    assert out["editing"][4] is True and out["types"][2] == "prose" and out["types"][3] == "variable"   # insertFormula titles are `' title` lines: prose
    assert out["idx"] is None and out["rendered"] == 1 and out["evaluated"] == 1 and out["opened"] is False
    assert len(set(out["ids"])) == 7


def test_opening_from_the_toolbar_clears_a_stale_position_but_line_controls_keep_theirs():
    out = formula_script(BLOCKS, f"window.formulaInsertIndex = 3; await openFormulas(true); {SUMMARY}")
    assert out["idx"] is None and out["opened"] is True
    out = formula_script(BLOCKS, f"window.formulaInsertIndex = 3; await openFormulas(false); {SUMMARY}")
    assert out["idx"] == 3


def test_toolbar_insert_goes_after_the_active_line_else_at_the_end():
    out = formula_script(BLOCKS, f"ACTIVE_ID = 'b'; insertFormula({json.dumps(ITEM)}); {SUMMARY}")
    assert out["sources"] == [None, None, "scipy", "scipy", None, None, None]
    out = formula_script(BLOCKS, f"insertFormula({json.dumps(ITEM)}); {SUMMARY}")
    assert out["ids"][:4] == ["a", "b", "c", "d"] and out["sources"][4:6] == ["scipy", "scipy"]


def test_a_stale_position_is_not_reused_for_the_next_insert():
    out = formula_script(BLOCKS, f"window.formulaInsertIndex = 1; insertFormula({json.dumps(ITEM)}); "
                                 f"insertFormula({json.dumps(ITEM)}); {SUMMARY}")
    assert out["sources"][1:3] == ["scipy", "scipy"] and out["sources"].count("scipy") == 4
    assert out["ids"][0] == "a" and out["sources"][-3:] == ["scipy", "scipy", None]   # second insert appended at the end


def test_closing_the_modal_forgets_the_position():
    out = formula_script(BLOCKS, f"window.formulaInsertIndex = 2; closeFormulas(); {SUMMARY}")
    assert out["idx"] is None and out["opened"] is False


def test_formula_entry_points_and_modal_are_present():
    src = HTML.read_text(encoding="utf-8")
    assert 'id="btn-formulas"' in src and 'onclick="openFormulas(true)"' in src
    assert 'id="formulas-modal"' in src and 'id="formulas-list"' in src and 'id="formulas-search"' in src
    assert 'data-act="formula"' in src and "window.formulaInsertIndex = actualIndex + 1;" in src
    assert 'API_BASE + "/api/formulas"' in src
    assert src.count("source: item.source || null, formula_id:") == 2


def test_formula_list_is_built_with_text_nodes_not_innerhtml():
    src = HTML.read_text(encoding="utf-8")
    body = src[src.index("function renderFormulaList"):src.index("function insertFormula")]
    assert "innerHTML" not in body and "textContent" in body


def test_odesolve_closes_a_given_group_and_solver_results_are_plotted_by_name():
    out = simulate_evaluate(["Given", "y'(t) == -y(t)", "y(0) == 1", "Y : odesolve(t, 2)", "x == 2"])
    assert out["types"] == ["given", "constraint", "constraint", "variable", "check"]
    out = simulate_evaluate(["Given", "y'(t) == -y(t)", "y(0) == 1", "stiffsolve(t, 1)", "x == 2"])
    src = HTML.read_text(encoding="utf-8")
    assert "!SOLVER_CALL.test(vp.expr) && !ODE_TABLE_CALL.test(vp.expr)" in src


# --------------------------------------------------------------- References (APA-7 citations)
def references_script(body: str) -> dict:
    """Run buildReferenceBlock() against a controlled blocks array."""
    from frontend_extract import grab
    src = HTML.read_text(encoding="utf-8")
    funcs = [grab(src, "buildReferenceBlock", "function")]
    stubs = """
let formulaLibrary = null;
const window = {};
"""
    script = (line_const("const REFERENCES") + "\n" + stubs + "\n".join(funcs) + "\n" + body)
    return json.loads(run_node(script))


def test_references_one_entry_per_distinct_source_no_duplicates():
    # SciPy constant, SymPy-derived entry, curated entry, hand-typed variable.
    # Two SciPy uses collapse to one entity. The second evaluate() must not
    # duplicate anything.
    body = """
let blocks = [
  {id: 'a', source: 'scipy', formula_id: 'codata.c', transient: false},
  {id: 'b', source: 'sympy', formula_id: 'beam.simple_support', transient: false},
  {id: 'c', source: 'worksheet', formula_id: 'thermo.curated_ideal_gas', transient: false},
  {id: 'd', raw: 'x : 1', transient: false},
  {id: 'e', source: 'scipy', formula_id: 'codata.h', transient: false},
];
const first = buildReferenceBlock();
blocks = blocks.filter(b => !b.transient);
const second = buildReferenceBlock();
console.log(JSON.stringify({
  first: first && first.parsed.entries,
  second: second && second.parsed.entries,
  firstRaw: first && first.raw,
  transient: first && first.transient,
}));
"""
    out = references_script(body)
    entries = out["first"]
    entities = [e["entity"] for e in entries]

    # Exactly three References entries: LaMaTH curated, SciPy, SymPy.
    # No LaMaTH self-citation is emitted.
    # Exactly three References entries, sorted by first-author surname:
    # LaMaTH curated (no author, sorted by title), Meurer (SymPy),
    # Virtanen (SciPy). No LaMaTH self-citation is emitted.
    assert entities == ["LaMaTH curated", "SymPy", "SciPy"], entities
    # Hand-typed block contributes nothing.
    assert len(entries) == 3 and "x : 1" not in json.dumps(entries)

    # SciPy appears exactly once despite two uses.
    assert sum(1 for e in entries if e["entity"] == "SciPy") == 1

    # Curated entry is a provenance line, not an APA reference.
    curated = next(e for e in entries if e["entity"] == "LaMaTH curated")
    assert curated["apa"] is None
    assert any("curated_ideal_gas" in p for p in curated["provenance"])

    # No LaMaTH software citation anywhere.
    assert "LaMaTH: Linear Algebra" not in out["firstRaw"]
    assert not any("Campbell" in (e.get("apa") or "") for e in entries)

    # Second evaluate() is byte-identical.
    assert out["second"] == out["first"]
    assert out["transient"] is True
    assert out["firstRaw"].startswith("### References")


def test_references_absent_when_no_block_carries_a_source():
    out = references_script("""
let blocks = [{id: 'a', raw: 'x : 1'}, {id: 'b', raw: 'y : 2'}];
const r = buildReferenceBlock();
console.log(JSON.stringify({r}));
""")
    assert out["r"] is None


def test_references_ordering_is_input_order_independent():
    body = """
function build(list) {
  blocks = list;
  return JSON.stringify(buildReferenceBlock().parsed.entries);
}
const a = {source: 'scipy', formula_id: 'b'};
const b = {source: 'scipy', formula_id: 'a'};
const c = {source: 'sympy', formula_id: 'z'};
const first  = build([a, b, c]);
const second = build([c, b, a]);
console.log(JSON.stringify({first, second}));
"""
    out = references_script(body)
    assert out["first"] == out["second"]
