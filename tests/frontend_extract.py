"""Pull plain functions out of worksheet.html and run them in node (no browser needed)."""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import tempfile

HTML = pathlib.Path(__file__).resolve().parents[1] / "calcbook" / "static" / "worksheet.html"
NODE = shutil.which("node")


def _match_brace(src: str, j: int) -> int:
    """Index just past the `}` matching the `{` at src[j].

    A JavaScript-aware scan: braces inside strings, template literals (including `${...}`), regular
    expression literals and comments do not count. The page's LaTeX and regex code is full of them.
    """
    n = len(src)
    depth = 0
    i = j
    prev = ""            # last significant character, to tell a regex `/` from a division
    while i < n:
        c = src[i]
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            i = src.find("\n", i)
            i = n if i < 0 else i
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            i = src.index("*/", i + 2) + 2
            continue
        if c in "'\"":
            q = c
            i += 1
            while src[i] != q:
                i += 2 if src[i] == "\\" else 1
            i += 1
            prev = q
            continue
        if c == "`":
            i += 1
            while True:
                if src[i] == "\\":
                    i += 2
                elif src[i] == "`":
                    i += 1
                    break
                elif src[i] == "$" and src[i + 1] == "{":
                    i = _match_brace(src, i + 1)   # nested expression
                else:
                    i += 1
            prev = "`"
            continue
        if c == "/" and (prev == "" or prev in "(,=:[!&|?{};+-*%<>~^" or src[max(0, i - 6):i].rstrip().endswith("return")):
            i += 1
            in_class = False
            while src[i] != "/" or in_class:
                if src[i] == "\\":
                    i += 1
                elif src[i] == "[":
                    in_class = True
                elif src[i] == "]":
                    in_class = False
                i += 1
            i += 1
            while i < n and src[i].isalpha():
                i += 1
            prev = "/"
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        if not c.isspace():
            prev = c
        i += 1
    raise ValueError("unbalanced braces")


def grab(src: str, name: str, kw: str = "function") -> str:
    i = src.index(f"{kw} {name}(")
    j = src.index("{", src.index(")", i))   # the body brace, after the parameter list
    try:
        return src[i:_match_brace(src, j)]
    except ValueError:
        raise ValueError(name) from None


def _run_script(source: str) -> "subprocess.CompletedProcess[str]":
    """Run JavaScript from a temp file, decoding output as UTF-8.

    Not `node -e`: the extracted page functions can exceed the ~32K-character Windows command-line
    limit (WinError 206), and subprocess's default decoding is cp1252 on Windows, which fails on the
    page's non-ASCII text and leaves stderr as None.
    """
    with tempfile.NamedTemporaryFile(mode="w", suffix=".js", delete=False, encoding="utf-8") as f:
        f.write(source)
        path = f.name
    try:
        return subprocess.run([NODE, path], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60)
    finally:
        os.unlink(path)


def run_node(script: str) -> str:
    return run_node_resolving(script)


def js_source(*functions: str, consts: tuple[str, ...] = ()) -> str:
    src = HTML.read_text(encoding="utf-8")
    parts = [c for c in consts]
    for name in functions:
        parts.append(grab(src, name))
    return "\n".join(parts)


def line_const(prefix: str) -> str:
    """The page's declaration that starts with `prefix` (e.g. "const SOLVER_CALL").

    The page may since have turned the constant into `let` or a multi-line array/object (as happened to
    PLOT_OPTION_KEYS, which is now filled from /api/plot/option-keys), so a name request such as
    "const NAME" is resolved to whatever top-level declaration of NAME the page has now, in full.
    """
    import re

    src = HTML.read_text(encoding="utf-8")
    for line in src.splitlines():
        if line.startswith(prefix) and line.rstrip().endswith(";"):
            return line
    m = re.match(r"(?:const|let|var)\s+(\w+)", prefix)
    if m:
        found = _declaration(src, m.group(1))
        if found:
            return found
    return next(line for line in src.splitlines() if line.startswith(prefix))


def simulate_evaluate(lines: list[str], results: dict | None = None) -> dict:
    """Run the real tagSolveGroups() + evaluate() on `lines` with the DOM and API stubbed out.

    `results` is what the stubbed API returns as `results`. Returns {"sent": blocks posted to
    /api/evaluate, "types": parsed type of every line, "results": b.result of every line}.
    """
    src = HTML.read_text(encoding="utf-8")
    parts = [decl_block("let PLOT_OPTION_KEYS = ["), line_const("const SOLVER_CALL"), line_const("const ODE_TABLE_CALL")]
    parts += [grab(src, n) for n in ("splitTopLevelArgs", "_unquote", "parsePlotCall", "parseRaw",
                                     "resolvePlotExpr", "tagSolveGroups")]
    parts.append(grab(src, "evaluate", "async function"))
    stubs = "const RESULTS = " + json.dumps(results or {}) + ";\n" + """
let sent = null; const doc = {title: 't', blocks: []};
const API = { evaluate: async (d) => { sent = JSON.parse(JSON.stringify(d.blocks)); return {results: RESULTS, errors: []}; },
              plot: async () => ({}) };
const document = { querySelectorAll: () => [], querySelector: () => null };
function setStatus() {} function toast() {} function render() {} function updateResults() {}
"""
    run = "let blocks = " + json.dumps(lines) + """.map((raw, i) => ({id: 'k' + i, raw, parsed: parseRaw(raw), result: null}));
(async () => { await evaluate();
  console.log(JSON.stringify({sent, results: blocks.map(b => b.result),
    types: blocks.map(b => Array.isArray(b.parsed) ? 'array' : (b.parsed && b.parsed.type))})); })();
"""
    return json.loads(run_node_resolving(stubs + "\n".join(parts) + run))


def decl_block(prefix: str) -> str:
    """A multi-line top-level `let NAME = [ ... ];` array declaration."""
    src = HTML.read_text(encoding="utf-8")
    i = src.index(prefix)
    return src[i:src.index("\n];", i) + 3]


def _declaration(src: str, name: str) -> str | None:
    """The page's own top-level declaration of `name`, or None when it has none."""
    import re

    m = re.search(rf"^(async )?function {re.escape(name)}\(", src, re.M)
    if m:
        return grab(src, name, "async function" if m.group(1) else "function")
    m = re.search(rf"^(let|const|var) {re.escape(name)}\b", src, re.M)
    if m:
        end = src.index(";\n", m.start()) + 1
        # a multi-line array/object initialiser ends with a line that is just `];` or `};`
        j = src.find("\n", m.start())
        if src[m.start():j].rstrip().endswith(("[", "{")):
            closer = "\n];" if src[m.start():j].rstrip().endswith("[") else "\n};"
            end = src.index(closer, m.start()) + len(closer)
        return src[m.start():end]
    return None


_BROWSER_STUBS = {
    "window": "const window = globalThis;",
    "requestAnimationFrame": "function requestAnimationFrame(f) { setTimeout(() => f(0), 0); return 0; }",
    "cancelAnimationFrame": "function cancelAnimationFrame() {}",
    "localStorage": "const localStorage = {getItem() { return null; }, setItem() {}, removeItem() {}};",
}


def run_node_resolving(script: str, max_rounds: int = 80) -> str:
    """Run `script` in Node. Whenever Node reports `X is not defined`, add the page's own top-level
    declaration of X (or an inert browser stand-in, or `let X = null`) and retry.

    The page's functions reach for many page globals. Extracting them by a fixed list breaks every time
    the page gains one; resolving them on demand does not. evaluate() wraps its body in try/catch and
    only logs, so a missing global can also appear on stderr of a run that still exits 0.
    """
    import re

    src = HTML.read_text(encoding="utf-8")
    added: list[str] = []
    seen: set[str] = set()
    for _ in range(max_rounds):
        # the page refuses mutations unless editing is enabled (read-only by default); tests that
        # exercise read-only mode set window._editingEnabled = false themselves
        out = _run_script("globalThis._editingEnabled = true;\n" + "\n".join(added) + "\n" + script)
        m = re.search(r"ReferenceError: (\w+) is not defined", out.stderr)
        tdz = re.search(r"Cannot access '(\w+)' before initialization", out.stderr)
        if out.returncode == 0 and not m and not tdz:
            return out.stdout
        if tdz:
            # A `const` we pulled in uses another one we pulled in later: declare that one first.
            name = tdz.group(1)
            decl = next((d for d in added if re.match(rf"\s*(const|let|var) {name}\b", d)), None)
            if decl is None or added[0] == decl:
                raise AssertionError(out.stderr)
            added.remove(decl)
            added.insert(0, decl)
            continue
        if not m or m.group(1) in seen:
            raise AssertionError(out.stderr)
        name = m.group(1)
        seen.add(name)
        added.append(_declaration(src, name) or _BROWSER_STUBS.get(name) or f"let {name} = null;")
    raise AssertionError("could not resolve the page globals the test needs")


def const_block(prefix: str) -> str:
    """A top-level `const NAME = {...};` (or `[...]`) declaration, whatever its inner formatting.

    The end is found by matching the opening brace with a JavaScript-aware scan, not by searching for
    the first "\\n};", which also appears inside nested literals and function bodies.
    """
    src = HTML.read_text(encoding="utf-8")
    i = src.index(prefix)
    j = src.index("{", i)
    end = _match_brace(src, j)
    if src[end:end + 1] == ";":
        end += 1
    return src[i:end]


def render_parsed(parsed_items: list[dict]) -> list[str]:
    """Run the real renderParsed() for each parsed block (no results)."""
    src = HTML.read_text(encoding="utf-8")
    parts = [const_block("const GREEK_MAP")] + [grab(src, n) for n in ("escapeHtmlAttr", "replaceGreek", "renderParsed")]
    run = f"\nfor (const p of {json.dumps(parsed_items)}) console.log(JSON.stringify(renderParsed(p, null)));"
    return [json.loads(l) for l in run_node("\n".join(parts) + run).strip().splitlines()]


def grid_to_matrix(texts: list[str]) -> list:
    """Run the real gridToMatrixText() on each text."""
    script = js_source("gridToMatrixText", consts=(line_const("const GRID_NUMBER"),))
    script += f"\nfor (const t of {json.dumps(texts)}) console.log(JSON.stringify(gridToMatrixText(t)));"
    return [json.loads(l) for l in run_node(script).strip().splitlines()]
