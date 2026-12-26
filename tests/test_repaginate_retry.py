"""_tryRepaginate() must not record a layout as 'done' until a pass has actually run.

The layout signature lets an unchanged layout skip repagination. It used to be recorded BEFORE the pass,
so a pass that was deferred (mid-scroll) or abandoned (a block not yet measurable) left the signature
behind, and the retry it had just scheduled saw "unchanged" and returned: the sheet stayed stale until
something unrelated changed the signature.
"""
import json

import pytest

from frontend_extract import HTML, NODE, grab, run_node

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def run(scenario: str) -> dict:
    src = HTML.read_text(encoding="utf-8")
    fns = grab(src, "_tryRepaginate", "async function") + "\n" + grab(src, "_scheduleRepaginate")
    stubs = """
let _lastLayoutSig = null, _lastPageSig = null, _lastPages = null, _repaginateTimer = null, _scrollQuiet = true;
let sigValue = 'A', computeResult = null, computes = 0, renders = 0, pendingFocusId = null;
const PAGES = [[{source: {id: 'a'}, part: 0}], [{source: {id: 'b'}, part: 0}]];
function _layoutSig() { return sigValue; }
function _computePageAssignment() { computes++; return computeResult; }
function render() { renders++; }
function _warnIfOversized() {}
const document = {activeElement: null};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
"""
    body = f"(async () => {{ {scenario}\n console.log(JSON.stringify({{renders, computes}})); }})();"
    return json.loads(run_node(stubs + fns + "\n" + body))


def test_a_pass_deferred_by_scrolling_runs_once_the_scroll_settles():
    r = run("computeResult = PAGES; _scrollQuiet = false; await _tryRepaginate(); "
            "_scrollQuiet = true; await sleep(350);")
    assert r["renders"] == 1


def test_a_pass_that_could_not_measure_is_retried_on_the_next_trigger():
    r = run("computeResult = null; await _tryRepaginate();"          # a block is not in the DOM yet
            "computeResult = PAGES; await _tryRepaginate();")        # same layout, now measurable
    assert r["renders"] == 1 and r["computes"] == 2


def test_an_unchanged_layout_still_skips_the_work():
    r = run("computeResult = PAGES; await _tryRepaginate(); await _tryRepaginate(); await _tryRepaginate();")
    assert r["renders"] == 1 and r["computes"] == 1                  # the optimisation is kept


def test_a_changed_layout_repaginates_again():
    r = run("computeResult = PAGES; await _tryRepaginate(); sigValue = 'B'; "
            "computeResult = [[{source: {id: 'a'}, part: 0}, {source: {id: 'c'}, part: 0}]]; await _tryRepaginate();")
    assert r["renders"] == 2


def test_an_unchanged_assignment_does_not_rerender():
    r = run("computeResult = PAGES; await _tryRepaginate(); sigValue = 'B'; await _tryRepaginate();")
    assert r["renders"] == 1 and r["computes"] == 2                  # recomputed, but identical pages: no render
