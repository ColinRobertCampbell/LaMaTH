"""calcbook/static/cfd-core.js (the shared CFD renderer) and its use by worksheet.html.

The drawing itself needs a canvas, so it is checked in a browser by hand; everything that decides
WHAT is drawn (colours, ranges, contour lines, point location, caption rows, the stored bundle)
is pure and runs here under Node.
"""
import json
import pathlib

import pytest

from frontend_extract import HTML, NODE, _run_script, js_source, run_node

pytestmark = [pytest.mark.cfd, pytest.mark.skipif(NODE is None, reason="node is not installed")]

CORE = pathlib.Path(__file__).resolve().parents[1] / "calcbook" / "static" / "cfd-core.js"

SQUARE = ("const nodes = [[0,0],[1,0],[0,1],[1,1]], tris = [[0,1,2],[1,3,2]];\n")


def core(js: str):
    out = _run_script(CORE.read_text(encoding="utf-8") + "\n" + js)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_colour_map_ends_and_clamping():
    r = core("console.log(JSON.stringify([cfdCore.colour(0), cfdCore.colour(1), cfdCore.colour(-5), cfdCore.colour(9), cfdCore.colour(NaN)]))")
    assert r[0] == "rgb(68,1,84)" and r[1] == "rgb(253,231,37)" and r[2] == r[0] and r[3] == r[1] and r[4] == r[0]


def test_number_and_unit_formatting():
    r = core("console.log(JSON.stringify([cfdCore.fmt(0), cfdCore.fmt(1234.5678), cfdCore.fmt(0.5), cfdCore.fmt(1e6), cfdCore.fmt(null), "
             "cfdCore.prettyUnit('m**3/s'), cfdCore.prettyUnit('(K)*m**3/s'), cfdCore.prettyUnit('m**2/s'), cfdCore.prettyUnit('N')]))")
    assert r == ["0", "1235", "0.5", "1e6", "\u2013", "m\u00b3/s", "(K)\u00b7m\u00b3/s", "m\u00b2/s", "N"]


def test_a_uniform_field_gets_a_usable_legend_range():
    r = core("console.log(JSON.stringify([cfdCore.valueRange([3,3,3]), cfdCore.valueRange([0,0,0]), cfdCore.valueRange([1,2,5]), cfdCore.valueRange([])]))")
    assert r[0]["flat"] and r[0]["lo"] < 3 < r[0]["hi"] and r[0]["value"] == 3
    assert r[1]["flat"] and r[1]["hi"] > r[1]["lo"]
    assert r[2] == {"lo": 1, "hi": 5, "flat": False}
    assert r[3]["flat"]


def test_stored_bundle_drops_the_duplicate_mesh_and_round_trips():
    r = core("""
const bundle = {payload: {mesh: {nodes: [[0,0],[1,0],[0,1]], elements: [[0,1,2]]}, kind: 'stokes'},
  result: {status: 'ok', nodes: [[0,0],[1,0],[0,1]], elements: [[0,1,2]], speed: [0.123456789, 1/3, NaN], units: {speed: 'm/s'}},
  view: {field: 'speed'}, ui: {poly: [[0,0],[1,0],[0,1]]}};
const c = cfdCore.compactBundle(bundle), h = cfdCore.hydrate(JSON.parse(JSON.stringify(c)));
console.log(JSON.stringify({engine: c.engine, hasNodes: 'nodes' in c.result, hasElements: 'elements' in c.result, speed: c.result.speed,
  smaller: JSON.stringify(c).length < JSON.stringify(bundle).length, nodes: h.result.nodes, elements: h.result.elements, view: h.view, ui: h.ui}))""")
    assert r["engine"] == "cfd" and not r["hasNodes"] and not r["hasElements"] and r["smaller"]
    assert r["speed"] == [0.123457, 0.333333, None]                       # six significant digits; NaN -> null
    assert r["nodes"] == [[0, 0], [1, 0], [0, 1]] and r["elements"] == [[0, 1, 2]]   # restored from payload.mesh
    assert r["view"] == {"field": "speed"} and r["ui"]["poly"] == [[0, 0], [1, 0], [0, 1]]


def test_boundary_edges_are_those_used_by_one_triangle():
    r = core(SQUARE + "console.log(JSON.stringify(cfdCore.boundaryEdges(tris).map(e => e.slice().sort().join('-')).sort()))")
    assert r == ["0-1", "0-2", "1-3", "2-3"]                               # the shared diagonal 1-2 is interior


def test_contour_lines_of_a_linear_field_are_straight_and_carry_the_flow_direction():
    # psi = x: contour at 0.5 is the line x = 0.5, and u = (psi_y, -psi_x) = (0, -1)
    r = core(SQUARE + "console.log(JSON.stringify(cfdCore.contourSegments(nodes, tris, nodes.map(p => p[0]), [0.5, 2.0])))")
    segs, none = r
    assert len(segs) == 2 and none == []                                    # a level outside the range gives nothing
    assert all(abs(s[0] - 0.5) < 1e-12 and abs(s[2] - 0.5) < 1e-12 for s in segs)
    assert sum(abs(s[1] - s[3]) for s in segs) == pytest.approx(1.0)       # together they span y = 0..1
    assert all(s[4] == 0 and s[5] == -1 for s in segs)


def test_point_location_and_interpolation():
    r = core(SQUARE + """
const loc = cfdCore.buildLocator(nodes, tris), vals = nodes.map(p => p[0] + 2 * p[1]);
console.log(JSON.stringify({inside: cfdCore.valueAt(loc, tris, vals, 0.25, 0.25), corner: cfdCore.valueAt(loc, tris, vals, 1, 1),
  outside: cfdCore.valueAt(loc, tris, vals, 1.5, 0.5), below: cfdCore.valueAt(loc, tris, vals, 0.5, -0.1)}))""")
    assert r["inside"] == pytest.approx(0.75) and r["corner"] == pytest.approx(3.0)
    assert r["outside"] is None and r["below"] is None                      # outside the flow domain


def test_caption_rows_carry_the_numbers_the_sheet_shows():
    r = core("""
const payload = {kind: 'navier_stokes', mesh: {nodes: [[0,0],[1,0],[0,1]], elements: [[0,1,2]]}, fluid: {density: '1000 kg/m^3', viscosity: '1 Pa*s'},
  bc: {inlet: [{facets: [1]}], wall: [{facets: [2,3]}], outlet: [{facets: [4]}]}};
const result = {kind: 'navier_stokes', status: 'ok', convergence: {converged: true, method: 'picard', iterations: 7, residual: 3.2e-9, tolerance: 1e-8},
  reynolds: {value: 10, velocity_ms: 0.01, length_m: 1, length_source: 'stated'}, depth_m: 1,
  inlets: [{group: 0, nominal_flow: 0.01, delivered_flow: 0.0099}],
  integrals: {dp: {value: 0.48, unit: 'Pa'}, q_out: {value: 0.01, unit: 'm**3/s'}, cd: {value: 5.5, unit: 'N', coefficient: 5.57}},
  warnings: ['Re = 150 exceeds the stated limit 100'], nodes: [[0,0],[1,0],[0,1]], elements: [[0,1,2]]};
console.log(JSON.stringify([cfdCore.captionRows(payload, result, null), cfdCore.captionRows(payload, Object.assign({}, result, {convergence: {converged: false, method: 'picard', iterations: 100}}), null)[1]]))""")
    rows, bad = r
    by = {x["label"]: x for x in rows}
    assert "converged: picard, 7 iteration(s)" in by["Convergence"]["text"] and by["Convergence"]["cls"] == "ok"
    assert by["Reynolds number"]["text"].startswith("Re = 10") and "length stated" in by["Reynolds number"]["text"]
    assert by["dp"]["text"] == "0.48 Pa" and by["q_out"]["text"] == "0.01 m\u00b3/s"
    assert "coefficient 5.57" in by["cd"]["text"]
    assert by["Warning"]["cls"] == "warn" and "exceeds" in by["Warning"]["text"]
    assert "nominal 0.01" in by["Inlet flow 0"]["text"] and "delivered 0.0099" in by["Inlet flow 0"]["text"]
    assert "inlet: 1 facet" in by["Boundaries"]["text"] and "wall: 2 facets" in by["Boundaries"]["text"]
    for needed in ("Scope", "Units", "Disclaimer"):                          # the limits are stated in every caption
        assert needed in by
    assert "laminar" in by["Scope"]["text"] and "No turbulence model" in by["Scope"]["text"]
    assert bad["cls"] == "bad" and bad["text"].startswith("NOT converged")


# ---- worksheet.html: the cfd(...) block ---------------------------------------------------
def _bundle(**extra):
    b = {"payload": {"kind": "stokes", "mesh": {"nodes": [[0, 0], [1, 0], [0, 1]], "elements": [[0, 1, 2]]},
                     "fluid": {"density": 1, "viscosity": 1}, "bc": {"wall": [{"facets": [1]}]}},
         "result": {"status": "ok", "kind": "stokes", "speed": [0, 1, 0], "convergence": {"converged": True, "method": "direct", "iterations": 1},
                    "reynolds": {"value": 1, "velocity_ms": 1, "length_m": 1, "length_source": "stated"}, "integrals": {}, "warnings": []}}
    b.update(extra)
    return b


def parse(raw: str) -> dict:
    return json.loads(run_node(js_source("parseRaw") + f"\nconsole.log(JSON.stringify(parseRaw({json.dumps(raw)})));"))


def test_a_cfd_line_parses_to_the_fea_block_type_with_the_engine_set():
    raw = "cfd(" + json.dumps(_bundle()) + ")"
    p = parse(raw)
    assert p["type"] == "fea" and p["bundle"]["engine"] == "cfd" and "malformed" not in p
    named = parse("flow1 : " + raw)
    assert named["type"] == "fea" and named["name"] == "flow1" and named["bundle"]["engine"] == "cfd"


def test_a_fea_line_is_still_a_fea_block_and_cfd_functions_are_not_blocks():
    fea = parse("fea(" + json.dumps(_bundle()) + ")")
    # parseFeaBundle() defaults a bundle with no engine to "fea"; only "cfd" selects the CFD renderer
    assert fea["type"] == "fea" and fea["bundle"].get("engine") == "fea"
    # cfd_value / cfd_at are worksheet functions, not result blocks
    assert parse('x : cfd_value("{}")').get("type") != "fea"
    assert parse('u(x, y) : cfd_at("{}", "ux", x, y)').get("type") != "fea"


def test_bad_and_unfinished_cfd_lines_are_flagged_not_crashed():
    assert parse("cfd({not json})")["malformed"] is True
    assert parse("cfd(")["incomplete"] is True


def render(part: int, raw_bundle: dict | None = None, load_core: bool = True) -> str:
    bundle = raw_bundle or _bundle()
    bundle["engine"] = "cfd"
    parsed = {"type": "fea", "part": part, "bundle": bundle, "json": json.dumps(bundle)}
    script = (CORE.read_text(encoding="utf-8") if load_core else "") + "\n" + js_source("renderParsed") + \
        f"\nconsole.log(JSON.stringify(renderParsed({json.dumps(parsed)}, null)));"
    return json.loads(run_node(script))


def test_the_caption_half_is_a_fea_meta_table_with_escaped_text():
    b = _bundle()
    b["result"]["warnings"] = ["<script>alert(1)</script>"]
    html = render(1, b)
    assert html.startswith('<table class="fea-meta">') and "Bundle JSON" in html
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
    assert "<th>Scope</th>" in html and "<th>Disclaimer</th>" in html


def test_a_missing_renderer_is_reported_in_the_sheet_not_thrown():
    html = render(0, load_core=False)
    assert "cfd-core.js is not loaded" in html


def test_the_page_is_wired_to_launch_the_cfd_editor_safely():
    src = HTML.read_text(encoding="utf-8")
    assert 'id="btn-open-cfd"' in src and 'id="cfd-modal"' in src and 'id="cfd-frame"' in src
    assert '<script src="/cfd-core.js"></script>' in src
    # messages are accepted only from the editor's own iframe and this origin
    handler = src[src.index('window.addEventListener("message"'):]
    handler = handler[:handler.index('document.getElementById("btn-open-cfd")')]
    assert "e.source !== frame.contentWindow" in handler and "e.origin !== location.origin" in handler
    # the paginator's fragments must carry the stored JSON text, or the render cache (keyed on it) never hits
    frag = src[src.index("function _makeFeaFragment"):]
    frag = frag[:frag.index("\n}\n")]
    assert "json: b.parsed && b.parsed.json" in frag
