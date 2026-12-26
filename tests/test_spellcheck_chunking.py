"""The browser must never send more words than the server accepts (Phase 1c).

worksheet.html queued every unseen word and posted them in one request. A long document
exceeds the server's per-request cap (_SPELL_MAX_WORDS = 500) and the route answers HTTP 422,
so spell checking silently failed (and was retried on every keystroke).
"""
import json

import pytest

from calcbook.api.app import _SPELL_MAX_WORDS
from frontend_extract import HTML, NODE, grab, run_node

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def _simulate(n_words: int) -> dict:
    src = HTML.read_text(encoding="utf-8")
    script = f"""
const SPELL_PENDING = new Set(), SPELL_BATCH_QUEUE = new Set(), SPELL_CACHE = new Map();
let SPELL_DISABLED = false, SPELL_NOTICED = false, SPELL_FAIL_LOGGED = false, _spellVer = 0;
let SPELL_BATCH_TIMER = null;
const API_BASE = "";
const sizes = [];
async function fetch(url, opts) {{
  sizes.push(JSON.parse(opts.body).words.length);
  return {{ ok: true, status: 200, json: async () => ({{ available: true, results: {{}} }}) }};
}}
function toast() {{}} function applySpellcheckToAllProse() {{}}
{grab(src, "flushSpellBatch", "async function")}
(async () => {{
  for (let i = 0; i < {n_words}; i++) SPELL_BATCH_QUEUE.add("word" + i);
  await flushSpellBatch();
  await new Promise(r => setTimeout(r, 200));
  console.log(JSON.stringify({{ sizes, left: SPELL_BATCH_QUEUE.size, cached: SPELL_CACHE.size }}));
}})();
"""
    return json.loads(run_node(script))


def test_a_long_document_is_sent_in_chunks_under_the_server_cap():
    out = _simulate(1300)
    assert out["sizes"] and max(out["sizes"]) <= _SPELL_MAX_WORDS, out
    assert sum(out["sizes"]) == 1300 and out["left"] == 0 and out["cached"] == 1300, out


def test_a_short_document_is_still_one_request():
    assert _simulate(30)["sizes"] == [30]
