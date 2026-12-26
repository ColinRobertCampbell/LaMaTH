"""Chart component: styling, annotations, publication theme, JSON spec/schema, SVG/PDF export."""
import json

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pytest
from fastapi.testclient import TestClient

from calcbook.api import charts
from calcbook.api.app import app, _split_plot_request
from calcbook.api.plotkinds import PLOT_OPTION_KEYS, PlotError

client = TestClient(app)


def ws(*pairs):
    return {"title": "t", "blocks": [{"id": f"b{i}", "type": "variable", "name": n, "expr": e}
                                     for i, (n, e) in enumerate(pairs)]}


def plot(exprs, options=None, pairs=(("k", "2"),), **extra):
    options = dict(options or {})
    kind = options.pop("kind", None)                 # the UI sends kind beside options
    body = {"exprs": exprs, "options": options, "worksheet": ws(*pairs), **extra}
    if kind:
        body["kind"] = kind
    return client.post("/api/plot", json=body).json()


# ----------------------------------------------------------------- option parsing
def test_new_option_keys_are_registered():
    assert charts.CHART_OPTION_KEYS <= PLOT_OPTION_KEYS


def test_parse_style_per_series_lists_with_blanks():
    cs = charts.parse_style({"colors": "red||#00ff00", "linestyles": "--|:", "linewidths": "2",
                             "markers": "o", "labels": "A|B"})
    assert cs.series[0].color == "#ff0000" and cs.series[0].linestyle == "--" and cs.series[0].linewidth == 2.0
    assert cs.series[0].marker == "o" and cs.series[0].label == "A"
    assert cs.series[1].linestyle == ":" and cs.series[1].label == "B" and cs.series[1].color is None
    assert cs.series[2].color == "#00ff00"


@pytest.mark.parametrize("opts, match", [
    ({"style": "fancy"}, "style"),
    ({"size": "huge"}, "size"),
    ({"size": "50x2"}, "outside"),
    ({"xscale": "sqrt"}, "xscale"),
    ({"colors": "notacolour"}, "colour"),
    ({"linestyles": "zigzag"}, "linestyle"),
    ({"linewidths": "-1"}, "linewidth"),
    ({"linewidths": "abc"}, "number"),
    ({"markers": "Q"}, "marker"),
    ({"labels": 'say "hi"'}, "may not contain"),
    ({"annotate": "circle:1:2"}, "Unknown annotation"),
    ({"annotate": "point:1"}, "point needs"),
    ({"annotate": "hline"}, "needs a value"),
    ({"annotate": "hline:nan"}, "finite"),
])
def test_invalid_options_raise_plot_errors(opts, match):
    with pytest.raises(PlotError, match=match):
        charts.parse_style(opts)


def test_annotation_text_may_contain_colons():
    (a,) = charts.parse_annotations("point:1:2:t = 3:00")
    assert (a.x, a.y, a.text) == (1.0, 2.0, "t = 3:00")


def test_annotation_cap():
    with pytest.raises(PlotError, match="At most"):
        charts.parse_annotations(";".join(f"vline:{i}" for i in range(charts.MAX_ANNOTATIONS + 1)))


# ----------------------------------------------------------------- crossings / drawing
def test_crossx_finds_both_roots_of_a_parabola():
    xs = np.linspace(-3, 3, 601)
    pts = charts._crossings_x(xs, xs ** 2 - 4, 0.0)
    assert sorted(round(p[0], 6) for p in pts) == [-2.0, 2.0]


def test_crossy_is_the_value_at_x_and_none_out_of_range():
    xs = np.linspace(0, 4, 5)
    assert charts._value_at(xs, xs ** 2, 3.0) == pytest.approx(9.0)
    assert charts._value_at(xs, xs ** 2, 9.0) is None


def test_annotations_draw_reference_lines_markers_and_text():
    xs = np.linspace(-3, 3, 301)
    fig, ax = plt.subplots()
    ax.plot(xs, xs ** 2 - 4)
    cs = charts.parse_style({"annotate": "hline:0:Zero; vline:1:Mid; point:0:-4:Min; crossx; crossy:0"})
    n_lines = len(ax.lines)
    charts.finish_axes(ax, cs, [("f", xs, xs ** 2 - 4)], 1)
    texts = {t.get_text() for t in ax.texts}
    assert {"Zero", "Mid"} <= texts and "Min" in {t.get_text() for t in ax.texts} | {a.get_text() for a in ax.texts}
    assert any(t.startswith("x = ") for t in texts) and any(t.startswith("y = ") for t in texts)
    assert len(ax.lines) > n_lines
    plt.close(fig)


def test_extra_style_entries_produce_a_warning():
    fig, ax = plt.subplots()
    cs = charts.parse_style({"colors": "red|blue|green"})
    assert "ignored" in charts.finish_axes(ax, cs, [], 1)[0]
    plt.close(fig)


# ----------------------------------------------------------------- spec round trip
SPEC = {
    "schemaVersion": 1, "kind": "xy", "exprs": ["k*x^2", "x"],
    "title": "Demo", "axes": {"x": {"label": "x [m]", "min": 0.0, "max": 3.0},
                              "y": {"label": "y", "scale": "log"}},
    "grid": "on", "legend": "off", "style": "publication", "size": "double",
    "series": [{"color": "#1d4ed8", "linewidth": 1.5, "label": "Quad"}, {"linestyle": "--", "marker": "o"}],
    "annotations": [{"type": "point", "x": 1.0, "y": 2.0, "text": "P"}, {"type": "hline", "y": 5.0},
                    {"type": "vline", "x": 2.5, "text": "V"}, {"type": "crossx", "level": 0.0},
                    {"type": "crossy", "level": 1.0, "text": "at 1"}],
    "fit": {"model": "poly", "degree": 3},
    "extra": {"samples": "200"},
}


def test_normalize_is_idempotent_and_json_safe():
    n1 = charts.normalize_spec(SPEC)
    assert charts.normalize_spec(n1) == n1
    assert json.loads(json.dumps(n1)) == n1


def test_spec_round_trips_through_the_plot_line():
    spec = charts.normalize_spec(SPEC)
    line = charts.plot_line(spec)
    assert line.startswith("plot(k*x^2, x, ")
    inner = line[len("plot("):-1]
    back = charts.spec_from_request(_split_plot_request(inner))
    assert back == spec


def test_plot_line_survives_quotes_and_backslashes_in_titles():
    spec = charts.normalize_spec({"schemaVersion": 1, "kind": "xy", "exprs": ["x"],
                                  "title": 'He said "hi" \\ bye'})
    back = charts.spec_from_request(_split_plot_request(charts.plot_line(spec)[len("plot("):-1]))
    assert back["title"] == 'He said "hi" \\ bye'


def test_non_xy_kinds_keep_their_options_in_extra():
    req = {"kind": "contour", "exprs": ["x^2+y^2"], "options": {"nlevels": "8", "cmap": "magma", "style": "publication"}}
    spec = charts.spec_from_request(req)
    assert spec["extra"] == {"cmap": "magma", "nlevels": "8"} and spec["style"] == "publication"
    assert charts.request_from_spec(spec)["options"]["nlevels"] == "8"


@pytest.mark.parametrize("bad, match", [
    ({"schemaVersion": 2, "kind": "xy", "exprs": []}, "schemaVersion"),
    ({"schemaVersion": 1, "kind": "bar", "exprs": []}, "Unknown kind"),
    ({"schemaVersion": 1, "kind": "xy", "exprs": [], "bogus": 1}, "Unknown key"),
    ({"schemaVersion": 1, "kind": "xy", "exprs": [1]}, "exprs"),
    ({"schemaVersion": 1, "kind": "xy", "exprs": [], "series": [{"colour": "red"}]}, "series\\[0\\]"),
    ({"schemaVersion": 1, "kind": "xy", "exprs": [], "annotations": [{"type": "point", "x": 1}]}, "needs y"),
    ({"schemaVersion": 1, "kind": "xy", "exprs": [], "axes": {"z": {}}}, "axes"),
    ({"schemaVersion": 1, "kind": "xy", "exprs": [], "fit": {"model": "cubic"}}, "fit"),
    ({"schemaVersion": 1, "kind": "xy", "exprs": [], "extra": {"title": "x"}}, "duplicates"),
])
def test_invalid_specs_are_rejected(bad, match):
    with pytest.raises(PlotError, match=match):
        charts.request_from_spec(bad)


def test_the_json_schema_accepts_normalised_specs_and_rejects_junk():
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.Draft202012Validator.check_schema(charts.CHART_SCHEMA)
    v = jsonschema.Draft202012Validator(charts.CHART_SCHEMA)
    assert not list(v.iter_errors(charts.normalize_spec(SPEC)))
    assert list(v.iter_errors({**charts.normalize_spec(SPEC), "bogus": 1}))
    assert list(v.iter_errors({"schemaVersion": 1, "kind": "xy", "exprs": [], "style": "neon"}))


# ----------------------------------------------------------------- API: render
def test_styled_plot_renders():
    out = plot(["k*x^2", "k*x"], {"colors": "red|#00aa00", "linestyles": "--|:", "labels": "Quad|Lin",
                                  "annotate": "hline:4:Limit; crossx; point:1:2:P", "grid": "on"})
    assert out["status"] == "ok" and out["image"].startswith("data:image/svg+xml;base64,")


def test_table_series_take_per_series_style_and_fit_still_works():
    pairs = (("S", "[[0,1,2],[1,3,5],[2,5,9],[3,7,13]]"),)
    out = plot(["S"], {"colors": "red|blue", "labels": "a|b"}, pairs)
    assert out["status"] == "ok"
    out = plot(["S"], {"fit": "linear", "annotate": "crossx:3:three"}, pairs)
    assert out["status"] == "ok" and out["fit"]["model"] == "linear"


def test_log_axes_and_publication_style_render():
    out = plot(["exp(x)"], {"yscale": "log", "style": "publication", "size": "single", "xmin": "0", "xmax": "5"})
    assert out["status"] == "ok"


def test_other_kinds_accept_the_publication_theme():
    for kind, expr, extra in (("polar", "1+cos(x)", {}), ("contour", "x^2+y^2", {}), ("surface", "x*y", {"samples": "30"})):
        out = plot([expr], {"kind": kind, "style": "publication", **extra})
        assert out["status"] == "ok", (kind, out)


def test_bad_style_options_are_reported_not_raised():
    out = plot(["x"], {"colors": "nope"})
    assert out["status"] == "error" and "colour" in out["error"]
    out = plot(["x"], {"kind": "polar", "style": "neon"})
    assert out["status"] == "error"


def test_spec_can_be_rendered_directly():
    out = client.post("/api/plot", json={"spec": SPEC | {"exprs": ["k*x^2"], "fit": None, "series": [SPEC["series"][0]]},
                                         "worksheet": ws(("k", "2"))}).json()
    assert out["status"] == "ok", out


# ----------------------------------------------------------------- API: export
def export(fmt, exprs=("k*x^2",), options=None, **extra):
    options = dict(options or {})
    kind = options.pop("kind", None)
    body = {"exprs": list(exprs), "options": options, "worksheet": ws(("k", "2")), "format": fmt, **extra}
    if kind:
        body["kind"] = kind
    return client.post("/api/plot/export", json=body)


def test_svg_export_is_vector_with_live_text():
    r = export("svg", options={"title": "Parabola", "style": "publication"}, filename="fig 1/../x")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    body = r.text
    assert "<svg" in body and "Parabola" in body                   # text stays text
    assert 'filename="fig_1_.._x.svg"' in r.headers["content-disposition"] or "fig_1" in r.headers["content-disposition"]
    assert "/" not in r.headers["content-disposition"].split("filename=")[1]


def test_pdf_export_has_a_pdf_header_and_png_still_works():
    r = export("pdf", options={"style": "publication"})
    assert r.status_code == 200 and r.content.startswith(b"%PDF") and r.headers["content-type"] == "application/pdf"
    r = export("png")
    assert r.content.startswith(b"\x89PNG")


@pytest.mark.parametrize("kind, expr, extra", [("polar", "1+cos(x)", {}), ("contour", "x^2+y^2", {}),
                                               ("surface", "x*y", {"samples": "30"})])
def test_every_kind_exports_svg_and_pdf(kind, expr, extra):
    for fmt, magic in (("svg", b"<?xml"), ("pdf", b"%PDF")):
        r = export(fmt, exprs=[expr], options={"kind": kind, **extra})
        assert r.status_code == 200 and magic in r.content[:100], (kind, fmt)


def test_line3d_exports():
    body = {"exprs": ["P"], "kind": "line3d", "options": {}, "format": "svg",
            "worksheet": ws(("P", "[[0,0,0],[1,1,1],[2,0,3]]"))}
    r = client.post("/api/plot/export", json=body)
    assert r.status_code == 200 and b"<svg" in r.content


def test_export_errors_are_json_400():
    r = export("gif")
    assert r.status_code == 400 and "Unknown export format" in r.json()["error"]
    r = client.post("/api/plot/export", json={"exprs": ["nope(x)"], "format": "svg", "worksheet": ws()})
    assert r.status_code == 400 and r.json()["status"] == "error"


def test_export_is_deterministic_and_does_not_leak_the_format():
    a = export("svg").content
    b = export("svg").content
    assert a == b
    assert plot(["x"])["image"].startswith("data:image/svg+xml")      # default format restored


# ----------------------------------------------------------------- API: chart helpers
def test_schema_validate_and_from_plot_endpoints():
    assert client.get("/api/chart/schema").json()["title"] == "LaMaTH chart"
    out = client.post("/api/chart/validate", json={"spec": SPEC}).json()
    assert out["status"] == "ok" and out["plot"].startswith("plot(")
    out2 = client.post("/api/chart/from-plot", json={"raw": out["plot"]}).json()
    assert out2["status"] == "ok" and out2["spec"] == out["spec"]
    bad = client.post("/api/chart/validate", json={"spec": {"schemaVersion": 1, "kind": "xy", "exprs": [], "style": "x"}}).json()
    assert bad["status"] == "error"
    assert client.post("/api/chart/from-plot", json={"raw": "notaplot"}).json()["status"] == "error"

def test_plot_option_keys_endpoint_matches_the_module():
    from calcbook.api.plotkinds import (
        PLOT_OPTION_KEYS, PLOT_QUOTED_KEYS, PLOT_EXPR_KEYS,
    )
    body = client.get("/api/plot/option-keys").json()
    assert set(body["option"]) == set(PLOT_OPTION_KEYS)
    assert set(body["quoted"]) == set(PLOT_QUOTED_KEYS)
    assert set(body["expr"])   == set(PLOT_EXPR_KEYS)


def test_chart_component_keys_are_plot_options():
    """The ten chart-component keys must be accepted as plot options."""
    body = client.get("/api/plot/option-keys").json()
    missing = charts.CHART_OPTION_KEYS - set(body["option"])
    assert not missing, f"chart-component keys not served as plot options: {sorted(missing)}"

def test_fit_over_two_vectors():
    """plot(xs, ys, fit='linear') must compute a scatter+fit across the two
    vectors, not reject the pair as 'not a table'."""
    blocks = [
        {"id": "a", "type": "variable", "name": "xs", "expr": "[1, 2, 3, 4, 5]"},
        {"id": "b", "type": "variable", "name": "ys", "expr": "[2.1, 3.9, 6.2, 8.1, 9.9]"},
    ]
    r = client.post("/api/plot", json={
        "exprs": ["xs", "ys"],
        "options": {"fit": "linear"},
        "worksheet": {"title": "t", "blocks": blocks},
    })
    assert r.status_code == 200
    out = r.json()
    assert out["status"] == "ok", out
    assert out.get("fit", {}).get("model") == "linear"
    assert 0.9 < out["fit"]["r2"] <= 1.0