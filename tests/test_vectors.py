"""Vector maths (dot / cross / norm) and the ``kind="vector"`` plot.

Engine-level: no HTTP client, so these run without the API layer.
"""
import math

import pytest

from calcbook.engine.blocks import Block
from calcbook.engine.evaluator import evaluate_worksheet, _eval_node, _parse_expression
from calcbook.engine.units import ureg
from calcbook.api import plotkinds
from calcbook.api.plotkinds import PlotError, render_kind, OUTPUT_FORMAT, PLOT_OPTION_KEYS, plot_key_manifest


def run(*pairs):
    blocks = [Block(id=f"b{i}", type="variable", name=n, expr=e) for i, (n, e) in enumerate(pairs)]
    per_block, scope = evaluate_worksheet(blocks)
    return per_block, scope, blocks


def last(*pairs):
    pb, sc, bl = run(*pairs)
    b = bl[-1]
    return pb[b.id], sc.get(b.name)


# ------------------------------------------------------------------ engine
def test_dot_cross_norm_basic():
    r, v = last(("a", "[1,2,3]"), ("b", "[4,5,6]"), ("d", "dot(a,b)"))
    assert r.status == "ok" and float(v.magnitude) == pytest.approx(32)
    r, v = last(("a", "[1,0,0]"), ("b", "[0,1,0]"), ("c", "cross(a,b)"))
    assert r.status == "ok" and list(v) == [0, 0, 1]
    r, v = last(("a", "[3,4]"), ("n", "norm(a)"))
    assert float(v.magnitude) == pytest.approx(5)


def test_norm_keeps_the_vector_unit_and_dot_multiplies_units():
    r, v = last(("a", "[3,4]*m"), ("n", "norm(a)"))
    assert v.units == ureg.meter and float(v.magnitude) == pytest.approx(5)
    r, v = last(("a", "[1,2,3]*m"), ("b", "[4,5,6]*N"), ("d", "dot(a,b)"))
    assert v.units == ureg.meter * ureg.newton and float(v.magnitude) == pytest.approx(32)


def test_norm_of_a_complex_vector_is_the_hermitian_length():
    r, v = last(("a", "[1+2j, 3]"), ("n", "norm(a)"))
    assert r.status == "ok", r.error
    assert float(v.magnitude) == pytest.approx(math.sqrt(1 + 4 + 9))


def test_dot_of_mismatched_lengths_says_so():
    r, _ = last(("a", "[1,2,3]"), ("b", "[4,5]"), ("d", "dot(a,b)"))
    assert r.status == "error" and "same length" in r.error and "3x1" in r.error and "2x1" in r.error


def test_dot_rejects_a_matrix_operand():
    r, _ = last(("a", "[[1,2],[3,4]]"), ("b", "[1,2]"), ("d", "dot(a,b)"))
    assert r.status == "error" and "same length" in r.error


def test_cross_needs_three_vectors():
    r, _ = last(("a", "[1,2]"), ("b", "[3,4]"), ("c", "cross(a,b)"))
    assert r.status == "error" and "3-vectors" in r.error


# ------------------------------------------------------------------ plot kind
def vplot(pairs, exprs, **options):
    _, scope, _ = run(*pairs)
    return render_kind("vector", {"kind": "vector", "exprs": list(exprs), "options": options},
                       scope, eval_node=_eval_node, parse_fn=_parse_expression)


def test_vector_is_a_registered_kind_with_a_manifest_entry():
    assert "vector" in plotkinds.KINDS
    assert "mode" in PLOT_OPTION_KEYS
    m = plot_key_manifest()
    assert "mode" in m["option"] and "mode" in m["quoted"]


@pytest.mark.parametrize("pairs, exprs, opts", [
    ((("a", "[3,4]"), ("b", "[1,-2]")), ["a", "b"], {}),                                    # 2-D arrows
    ((("a", "[1,2,3]"), ("b", "[3,0,1]")), ["a", "b", "[1,1,1]"], {}),                      # 3-D arrows
    ((("a", "[1,2]"), ("b", "[3,0,1]")), ["a", "b"], {}),                                   # mixed 2/3 lifts to 3-D
    ((("a", "[3,4]"), ("b", "[5,0]")), ["a", "b"], {"mode": "dot"}),                        # 2-D projection
    ((("a", "[1,2,3]"), ("b", "[3,0,1]")), ["a", "b"], {"mode": "dot"}),                    # 3-D projection
    ((("a", "[1,0,0]"), ("b", "[0,2,0]")), ["a", "b"], {"mode": "cross"}),                  # right-hand rule
    ((("a", "[1,0]"), ("b", "[0,2]")), ["a", "b"], {"mode": "cross"}),                      # 2-D lifted to z = 0
    ((("a", "[1,2,3]"), ("b", "[2,4,6]")), ["a", "b"], {"mode": "cross"}),                  # parallel: zero cross
    ((("a", "[3,4]*m"), ("b", "[500,0]*mm")), ["a", "b"], {"mode": "dot", "labels": "F|d"}),  # units, custom labels
    ((("a", "[3,4]"), ("b", "[-3,-4]")), ["a", "b"], {"mode": "dot"}),                      # antiparallel (angle = 180 deg)
])
def test_vector_plots_render(pairs, exprs, opts):
    out = vplot(pairs, exprs, **opts)
    assert out["status"] == "ok" and out["kind"] == "vector"
    assert out["image"].startswith("data:image/svg+xml;base64,") and len(out["image"]) > 2000


def test_dot_statistics_are_reported():
    out = vplot((("a", "[3,4]"), ("b", "[5,0]")), ["a", "b"], mode="dot")
    assert out["vector"]["dot"] == pytest.approx(15)
    assert out["vector"]["angle_deg"] == pytest.approx(math.degrees(math.atan2(4, 3)))
    assert out["vector"]["proj_scalar"] == pytest.approx(3)


def test_unit_conversion_between_compatible_units():
    out = vplot((("a", "[3,4]*m"), ("b", "[500,0]*mm")), ["a", "b"], mode="dot")
    assert out["vector"]["dot"] == pytest.approx(3 * 0.5)      # b converted to metres


def test_cross_statistics_follow_the_right_hand_rule():
    out = vplot((("a", "[1,0,0]"), ("b", "[0,2,0]")), ["a", "b"], mode="cross")
    assert out["vector"]["cross"] == pytest.approx([0, 0, 2])
    assert out["vector"]["area"] == pytest.approx(2)


@pytest.mark.parametrize("fmt, magic", [("svg", b"<?xml"), ("pdf", b"%PDF"), ("png", b"\x89PNG")])
def test_vector_plot_exports_in_every_format(fmt, magic):
    import base64
    token = OUTPUT_FORMAT.set(fmt)
    try:
        out = vplot((("a", "[1,2,3]"), ("b", "[3,0,1]")), ["a", "b"], mode="cross")
    finally:
        OUTPUT_FORMAT.reset(token)
    raw = base64.b64decode(out["image"].split(",", 1)[1])
    assert magic in raw[:100]


def test_vector_plot_is_deterministic():
    a = vplot((("a", "[1,2]"), ("b", "[3,1]")), ["a", "b"], mode="dot")["image"]
    b = vplot((("a", "[1,2]"), ("b", "[3,1]")), ["a", "b"], mode="dot")["image"]
    assert a == b


@pytest.mark.parametrize("pairs, exprs, opts, match", [
    ((("a", "[1,2]"),), ["a"], {"mode": "spin"}, "mode must be"),
    ((("a", "[1,2]"),), ["a"], {"mode": "dot"}, "exactly two"),
    ((("a", "[1,2]"), ("b", "[1,2,3]")), ["a", "b"], {"mode": "dot"}, "same number of components"),
    ((("a", "[0,0]"), ("b", "[1,2]")), ["a", "b"], {"mode": "dot"}, "non-zero"),
    ((("a", "[1,2,3,4]"),), ["a"], {}, "2 or 3"),
    ((("a", "[[1,2],[3,4]]"),), ["a"], {}, "matrix"),
    ((("a", "[1,2]*m"), ("b", "[1,2]")), ["a", "b"], {}, "both have units"),
    ((("a", "[1,2]*m"), ("b", "[1,2]*kg")), ["a", "b"], {}, "cannot be converted"),
    ((("a", "[1+2j, 3]"),), ["a"], {}, "real numeric"),
    ((("k", "5"),), ["k"], {}, "not a vector"),
    ((("a", "[1,2]"),), ["nope(1)"], {}, "Could not evaluate"),
    ((("a", "[1,2]"),), [], {}, "at least one"),
])
def test_invalid_vector_plots_raise_plot_errors(pairs, exprs, opts, match):
    with pytest.raises(PlotError, match=match):
        vplot(pairs, exprs, **opts)


def test_label_text_cannot_inject_mathtext():
    out = vplot((("a", "[1,2]"),), ["a"], labels="$\\frac{1}{0}$ bad")
    assert out["status"] == "ok"


def test_at_most_eight_arrows():
    pairs = tuple((f"v{i}", "[1,1]") for i in range(9))
    with pytest.raises(PlotError, match="At most"):
        vplot(pairs, [n for n, _ in pairs])


# ------------------------------------------------------------------ chart spec / persistence
def test_vector_plot_round_trips_through_the_chart_spec_and_plot_line():
    from calcbook.api import charts
    req = {"kind": "vector", "exprs": ["a", "b"], "options": {"mode": "dot", "labels": "F|d", "style": "publication"}}
    spec = charts.spec_from_request(req)
    assert spec["kind"] == "vector" and spec["extra"] == {"mode": "dot"}
    assert charts.normalize_spec(spec) == spec
    line = charts.plot_line(spec)
    assert line == 'plot(a, b, kind="vector", mode="dot", style="publication", labels="F|d")'
    back = charts.request_from_spec(spec)
    assert back["kind"] == "vector" and back["options"]["mode"] == "dot"


def test_mode_is_quoted_by_every_serialiser():
    from calcbook.api import charts
    assert "mode" in charts._QUOTED and "mode" in plotkinds.PLOT_QUOTED_KEYS


# ------------------------------------------------------------------ * between vectors
def test_star_between_two_column_vectors_points_to_dot_and_cross():
    r, _ = last(("a", "[1,2,3]"), ("b", "[4,5,6]"), ("p", "a*b"))
    assert r.status == "error" and r.error_type == "EvaluationError"
    assert "size mismatch" in r.error.lower()                      # existing contract (tests/test_matrix.py)
    assert "3x1" in r.error and "dot(a, b)" in r.error and "cross(a, b)" in r.error


def test_star_is_still_the_matrix_product_when_the_shapes_allow_it():
    r, v = last(("a", "[[1,2,3]]"), ("b", "[4,5,6]"), ("p", "a*b"))          # 1x3 * 3x1
    assert r.status == "ok" and float(v[0, 0]) == 32
    r, v = last(("a", "[[1,2],[3,4]]"), ("b", "[[1,0],[0,1]]"), ("p", "a*b"))
    assert r.status == "ok" and v.tolist() == [[1, 2], [3, 4]]
