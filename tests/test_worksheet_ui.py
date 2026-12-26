"""Browser regression tests for worksheet.html.

1. Wide math (fractions, roots, calls, checks, wide matrices) must stay inside the
   page margin on screen and in the exported PDF.
2. Editing a text block must show the final typography at full width: no split
   between a source pane and a rendered pane, and the look follows what is typed.

Needs playwright + a Chromium build. Skipped otherwise.
Environment:
  LAMATH_WORKSHEET_HTML  path to worksheet.html (default: ./worksheet.html)
  KATEX_DIST             optional local katex@0.16.9 dist/ directory (else the CDN is used)
  PLAYWRIGHT_BROWSERS_PATH  as usual
The page is served from a fake origin; /api/evaluate is answered by the real engine.
"""
import json
import os
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")

from calcbook.engine.blocks import Block
from calcbook.engine.evaluator import evaluate_worksheet

HTML = Path(os.environ.get("LAMATH_WORKSHEET_HTML", "worksheet.html"))
KATEX = os.environ.get("KATEX_DIST")
ORIGIN = "http://lamath.test"

pytestmark = pytest.mark.skipif(not HTML.exists(), reason=f"{HTML} not found")


# --------------------------------------------------------------------------- harness
def _serialize(r):
    out = {"status": r.status}
    if r.status == "error":
        out.update(error=r.error, error_type=r.error_type)
        return out
    if r.pass_ is not None:
        out.update({"pass": r.pass_, "lhs": r.lhs, "rhs": r.rhs, "op": r.op})
        if r.check_status:
            out["check_status"] = r.check_status
    if r.display is not None:
        out["display"] = r.display
    if r.deps:
        out["deps"] = r.deps
    return out


def _evaluate(route):
    ws = json.loads(route.request.post_data)["worksheet"]
    blocks = [Block(id=b["id"], type=b["type"], name=b.get("name"), expr=b.get("expr"), unit=b.get("unit"),
                    label=b.get("label"), params=b.get("params") or []) for b in ws["blocks"]]
    per_block, _ = evaluate_worksheet(blocks)
    route.fulfill(json={"results": {k: _serialize(v) for k, v in per_block.items()}, "errors": []})


def _spell(route):
    from calcbook.api import spelling
    words = json.loads(route.request.post_data)["words"]
    route.fulfill(json={"status": "ok", "available": spelling.available(), "results": spelling.check_words(words)})


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:                                    # no browser installed
            pytest.skip(f"Chromium unavailable: {exc}")
        yield b
        b.close()


@pytest.fixture()
def page(browser):
    ctx = browser.new_context(viewport={"width": 1400, "height": 1000})
    pg = ctx.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    # Playwright tries routes newest-first, so register the broadest rule first.
    pg.route("**/*", lambda r: r.abort())                                  # nothing else leaves the machine
    pg.route(f"{ORIGIN}/api/**", lambda r: r.fulfill(status=404, json={}))
    if KATEX:
        def katex(route):
            f = Path(KATEX) / route.request.url.split("/dist/")[1].split("?")[0]
            route.fulfill(path=str(f)) if f.exists() else route.abort()
        pg.route("**/cdn.jsdelivr.net/npm/katex@0.16.9/dist/**", katex)
    else:
        pg.route("**/cdn.jsdelivr.net/npm/katex@0.16.9/dist/**", lambda r: r.continue_())
    pg.route(f"{ORIGIN}/api/evaluate", _evaluate)
    if not getattr(pg, "_no_spell_route", False):
        pg.route(f"{ORIGIN}/api/spellcheck", _spell)
    pg.route(f"{ORIGIN}/api/plot/option-keys", lambda r: r.fulfill(json={"option": ["title", "kind", "mode", "labels"],
                                                                          "quoted": ["title", "kind", "mode", "labels"], "expr": []}))
    pg.route(f"{ORIGIN}/api/formulas", lambda r: r.fulfill(json={"units": ["m", "mm", "s", "kN", "N", "kg"], "formulas": []}))
    pg.route(f"{ORIGIN}/", lambda r: r.fulfill(path=str(HTML), content_type="text/html"))
    pg.goto(ORIGIN + "/")
    pg.wait_for_selector("#lamath-license-accept")
    pg.click("#lamath-license-accept")
    yield pg
    ctx.close()
    assert not errors, errors


def seed(pg, raws):
    pg.evaluate("""(raws) => {
        window._editingEnabled = true; blocks.length = 0;
        raws.forEach((raw, i) => blocks.push({id: 'b' + i, raw, parsed: parseRaw(raw), result: null, editing: false}));
        render(); }""", raws)
    pg.evaluate("evaluate()")
    settle(pg)


def settle(pg, quiet_ms=500, timeout_ms=15000):
    """Wait until evaluation has finished painting: the rendered math and line
    geometry are unchanged for `quiet_ms` (a fixed sleep is racy on a loaded machine)."""
    sig_js = "() => document.querySelectorAll('.katex').length + ':' + document.querySelector('#pages-container').scrollHeight"
    waited, last, stable = 0, None, 0
    while waited < timeout_ms:
        sig = pg.evaluate(sig_js)
        stable = stable + 100 if sig == last else 0
        if stable >= quiet_ms and sig.split(":")[0] != "0":
            return
        last = sig
        pg.wait_for_timeout(100)
        waited += 100
    raise AssertionError("worksheet never settled after evaluation")


# --------------------------------------------------------------------------- overflow
NUM = " + ".join(f"a{i}^2" for i in range(1, 17))
DEN = " + ".join(f"a{i}" for i in range(1, 17))
ARGS = ", ".join(f"a{i}" for i in range(1, 17))
DEFS = [f"a{i} : {i}.25" for i in range(1, 17)]
NUM40 = " + ".join(f"a{i}^2" for i in range(1, 41))
DEN40 = " + ".join(f"a{i}" for i in range(1, 41))
DEFS40 = [f"a{i} : {i}.25" for i in range(1, 41)]
WIDE = {
    "fraction": DEFS + [f"F : ({NUM}) / ({DEN})"],
    "wide_fraction": DEFS40 + [f"F : ({NUM40}) / ({DEN40})"],       # still wider than the page once stacked
    "sqrt": DEFS + [f"S : sqrt({NUM})"],
    "call": DEFS + [f"G : max({ARGS}) + min({ARGS})"],
    "check": DEFS + [f"C : check({NUM} < 100000)"],
    "matrix": ["M : [[" + ", ".join(str(1000 + i * 37.5) for i in range(1, 21)) + "]]", "M ="],
}

OVERFLOW_JS = """() => {
  const bad = [];
  document.querySelectorAll('.worksheet-canvas').forEach(cv => {
    const cs = getComputedStyle(cv), r = cv.getBoundingClientRect();
    const limit = r.right - parseFloat(cs.paddingRight);
    cv.querySelectorAll('.rendered').forEach(row => {
      row.querySelectorAll('.katex-html, .mc-eval, .mc-def').forEach(e => {
        const rr = e.getBoundingClientRect();
        if (rr.width && rr.right > limit + 1) bad.push({text: row.textContent.slice(0, 40), over: Math.round(rr.right - limit)});
      });
    });
  });
  return bad; }"""


@pytest.mark.parametrize("name", list(WIDE))
def test_wide_math_stays_inside_the_margin_on_screen(page, name):
    seed(page, WIDE[name])
    assert page.evaluate(OVERFLOW_JS) == []
    if name not in ("call", "fraction"):                             # these fit by themselves (wrap / stacked fraction)
        assert page.locator("[data-math-fit]").count() >= 1         # it was actually scaled, not luckily narrow


def test_math_that_already_fits_is_left_alone(page):
    seed(page, ["x : 3 m", "y : x * 2", "y ="])
    assert page.locator("[data-math-fit]").count() == 0
    assert page.evaluate("[...document.querySelectorAll('.rendered')].every(r => !r.style.transform)")


def test_a_top_level_sum_still_wraps_instead_of_shrinking(page):
    seed(page, [f"t{i} : {i}.5 m" for i in range(1, 15)] + ["L : " + " + ".join(f"t{i}" for i in range(1, 15))])
    assert page.evaluate(OVERFLOW_JS) == []


def _pdf_body_right_edge(page, raws):
    fitz = pytest.importorskip("fitz")
    seed(page, raws)
    page.emulate_media(media="print")
    page.evaluate("window.dispatchEvent(new Event('beforeprint'))")
    page.wait_for_timeout(300)
    pdf = page.pdf(prefer_css_page_size=True, print_background=True)
    page.emulate_media(media="screen")
    doc = fitz.open(stream=pdf, filetype="pdf")
    pg = doc[0]
    pad_right = page.evaluate("PAGE.padRight") * 0.75               # px -> pt
    words = [w for w in pg.get_text("words") if 40 < w[1] < pg.rect.height - 45]   # below the title block (y<~35pt), above the footer
    return max((w[2] for w in words), default=None), pg.rect.width - pad_right, len(words)


@pytest.mark.parametrize("name", ["fraction", "matrix"])
def test_wide_math_stays_inside_the_margin_in_the_exported_pdf(page, name):
    right, limit, n = _pdf_body_right_edge(page, WIDE[name])
    assert n > 0, "no body text found in the PDF (the check itself is not measuring anything)"
    assert right <= limit + 1, f"text reaches x={right:.1f}pt, limit {limit:.1f}pt"


# --------------------------------------------------------------------------- text-block editing
PARA = ("This is a long explanatory paragraph that has to wrap over several lines of the worksheet so that the "
        "editing view and the finished view can be compared for width, wrapping and height with no markers at all.")


def _start_editing(pg, raw):
    seed(pg, ["x : 1", raw])
    line = pg.locator(".line").nth(1)
    rendered_h = line.evaluate("l => l.getBoundingClientRect().height")
    look = line.evaluate("""l => { const e = l.querySelector('.mc-prose,.mc-heading,.mc-assumption,.mc-reference');
                                   const c = getComputedStyle(e); return [c.fontFamily, c.fontSize, c.color, c.fontWeight]; }""")
    line.locator(".rendered").click()
    pg.wait_for_timeout(250)
    return rendered_h, look


EDIT_JS = """() => { const l = document.querySelector('.line.editing'); const ta = l.querySelector('.raw');
  const c = getComputedStyle(ta), r = l.querySelector('.rendered');
  return {look: [c.fontFamily, c.fontSize, c.color, c.fontWeight], h: l.getBoundingClientRect().height,
          taw: ta.offsetWidth, linew: l.clientWidth, renderedShown: r ? getComputedStyle(r).display !== 'none' : false}; }"""


def test_editing_prose_has_no_split_and_wraps_like_the_final_block(page):
    rendered_h, look = _start_editing(page, PARA)
    e = page.evaluate(EDIT_JS)
    assert e["renderedShown"] is False                                   # no second pane
    assert e["taw"] == e["linew"]                                        # editor uses the whole row
    assert e["look"] == look                                             # same face, size, colour, weight
    assert e["h"] == rendered_h                                          # wraps to the same number of lines


@pytest.mark.parametrize("raw", ["# A fairly long first level heading that wraps", "## Section heading",
                                 "### Small heading", "> The beam is simply supported.", "< Roark, Table 8.1"])
def test_editing_headings_assumptions_and_references_match_the_final_look(page, raw):
    rendered_h, look = _start_editing(page, raw)
    e = page.evaluate(EDIT_JS)
    assert e["renderedShown"] is False and e["taw"] == e["linew"]
    assert e["look"] == look and e["h"] == rendered_h


def test_the_look_follows_what_is_typed_and_commit_keeps_the_raw_text(page):
    _start_editing(page, PARA)
    cls = "[...document.querySelector('.line.editing').classList].filter(c => c.startsWith('edit-'))"
    assert page.evaluate(cls) == ["edit-prose"]
    page.keyboard.press("Control+Home")
    page.keyboard.type("## ")
    assert page.evaluate(cls) == ["edit-h2"]
    assert page.evaluate("getComputedStyle(document.querySelector('.line.editing .raw')).fontWeight") == "700"
    page.keyboard.press("Backspace"); page.keyboard.press("Backspace"); page.keyboard.press("Backspace")
    assert page.evaluate(cls) == ["edit-prose"]
    page.keyboard.type("## ")
    page.mouse.click(5, 5)
    page.wait_for_timeout(500)
    assert page.evaluate("blocks[1].raw") == "## " + PARA                # JSON-visible text unchanged by the editor
    assert page.evaluate("blocks[1].parsed.type") == "heading"


def test_non_text_blocks_are_unaffected_by_the_edit_look(page):
    seed(page, ["x : 3 m"])
    page.locator(".line").first.locator(".rendered").click()
    page.wait_for_timeout(250)
    assert page.evaluate("[...document.querySelector('.line.editing').classList].filter(c => c.startsWith('edit-'))") == []


# --------------------------------------------------------------------------- spell check
MISSPELT = "The beam has a large defleciton under load."


def test_a_misspelled_word_in_a_text_block_is_underlined(page):
    pytest.importorskip("spellchecker")
    seed(page, ["x : 1", MISSPELT])
    page.wait_for_selector(".mc-prose .spell-error", timeout=5000)
    assert page.locator(".mc-prose .spell-error").all_inner_texts() == ["defleciton"]


def test_spell_check_says_so_when_the_package_is_missing(page, monkeypatch):
    from calcbook.api import spelling
    monkeypatch.setattr(spelling, "_checker", lambda: None)
    seed(page, ["x : 1", MISSPELT])
    page.wait_for_function("document.getElementById('toast').textContent.includes('pyspellchecker')", timeout=5000)
    assert page.locator(".mc-prose .spell-error").count() == 0


def test_spell_check_says_so_when_the_route_is_missing(page):
    page.unroute(f"{ORIGIN}/api/spellcheck")                      # falls back to the 404 catch-all
    seed(page, ["x : 1", MISSPELT])
    page.wait_for_function("document.getElementById('toast').textContent.includes('/api/spellcheck')", timeout=5000)


# --------------------------------------------------------------------------- symbols in displayed input
TEX = {                                   # typed -> LaTeX shown
    "sqrt(x^2 + 1)": r"\sqrt{x^{2}\,+\,1}",
    "abs(x - 2)": r"\left|x\,-\,2\right|",
    "x / (y + 1)": r"\frac{x}{y\,+\,1}",
    "(a+b)/(c+d)": r"\frac{a+b}{c+d}",
    "a/b/c": r"\frac{\frac{a}{b}}{c}",
    "exp(-x)": r"{e^{-x}}",
    "exp(x)^2": r"{e^{x}}^{2}",
    "dot(a, b)": r"a\cdot b",
    "cross(a, b)": r"a\times b",
    "2*dot(a, b)": r"2\cdot \left(a\cdot b\right)",
    "norm(a)": r"\left\lVert a\right\rVert",
    "transpose(M)": r"{M^{\mathsf{T}}}",
    "inv(M)": r"{M^{-1}}",
    "det(M)": r"\det\left(M\right)",
    "atan(y/x)": r"\arctan\left(\frac{y}{x}\right)",
    "[1, 2, 3]": r"\begin{bmatrix}1 \\ 2 \\ 3\end{bmatrix}",
    "[[1,2],[3,4]]": r"\begin{bmatrix}1 & 2 \\ 3 & 4\end{bmatrix}",
}
UNCHANGED = {                              # must keep the previous (as-typed) form
    "5 m/s": r"5\,\textcolor{#1d4ed8}{\mathrm{m}}/\textcolor{#1d4ed8}{\mathrm{s}}",    # unit ratios stay inline
    "A[i, j]": r"A\left[i,\,\,j\right]",                                                  # element access is not a matrix
    "sqrt(a, b)": r"\mathrm{sqrt}\left(a,\,\,b\right)",                                    # wrong arity: shown as typed
    "max(a, b)": r"\mathrm{max}\left(a,\,\,b\right)",                                      # no special notation
}


@pytest.mark.parametrize("typed, tex", list(TEX.items()) + list(UNCHANGED.items()))
def test_input_lines_show_symbols_not_function_names(page, typed, tex):
    assert page.evaluate("t => exprToLatex(t)", typed) == tex


def test_every_displayed_form_is_valid_katex(page):
    bad = page.evaluate("""cases => cases.map(c => { try { katex.renderToString(exprToLatex(c), {throwOnError: true}); return null; }
                                                   catch (e) { return c + ': ' + e.message; } }).filter(Boolean)""",
                        list(TEX) + list(UNCHANGED) + ["1e-3/2", "-x/y", "a / -b", "f(x)/g(x)", "[y[1], -4*y[0]]", "x^(1/2)"])
    assert bad == []


def test_a_vector_sheet_renders_symbols_and_still_evaluates(page):
    seed(page, ["a : [1,2,3]", "b : [4,5,6]", "d : dot(a, b)", "c : cross(a, b)", "n : norm(a)", "d =", "c ="])
    tex = page.evaluate("[...document.querySelectorAll('.katex annotation')].map(a => a.textContent)")
    joined = "\n".join(tex)
    assert "a\\cdot b" in joined and "a\\times b" in joined and "\\lVert" in joined and "bmatrix" in joined
    assert "dot" not in joined.replace("\\cdot", "") and "cross" not in joined       # no function names left in the display


def test_palette_has_dot_and_cross_buttons_that_insert_the_calls(page):
    seed(page, ["x : 1"])
    page.locator(".line").first.locator(".rendered").click()
    for label, expected in (("a·b", "dot("), ("a×b", "cross("), ("‖a‖", "norm(")):
        btn = page.locator(".pal-btn", has_text=label)
        assert btn.count() == 1 and expected in btn.get_attribute("data-insert")
    page.locator('.pal-btn[data-insert="cross("]').click()
    assert "cross(" in page.evaluate("document.querySelector('.line.editing .raw').value")
