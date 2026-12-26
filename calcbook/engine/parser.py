"""Safe expression parser.

Design (04_expression_engine_requirements.md sections 2-3):
  - Parse with Python's `ast` module -- `ast.parse` builds an AST but does
    NOT execute anything.
  - Preprocess two worksheet-style affordances that Python does not have:
        x^2          ->  x**2              (power)
        250 MPa      ->  250 * MPa          (implicit multiplication)
    These are pure source transformations. They do not introduce new AST
    node types, so the evaluation whitelist below is unchanged.
  - The evaluator (in evaluator.py) walks the AST and only handles a fixed
    set of node types. Any other node raises EvaluationError. This is the
    allowlist from 04 section 3: no attribute access, subscripts only for matrix element access (A[i, j]; the evaluator
    indexes matrices and rejects anything else), no
    lambdas, no comprehension, no import, no exec, no eval.
"""
from __future__ import annotations

import ast
import re

from functools import lru_cache
from .errors import ParseError

# ---------------------------------------------------------------------------
# Greek letters -> ASCII names
#
# A worksheet identity is its ASCII name ("sigma"); Unicode Greek is display only.
# A pasted or typed sigma would otherwise be a different, undefined identifier and,
# because an undefined name is a free symbol, quietly produce a symbolic result.
# Every Greek letter is replaced by its ASCII name, outside string literals, so
# "σ", "sigma" and "σ_x"/"sigma_x" resolve to the same variable. The inverse of
# the frontend's GREEK_MAP (worksheet.html); variants keep distinct names.
# ---------------------------------------------------------------------------
_GREEK_NAMES = {
    "α": "alpha", "β": "beta", "γ": "gamma", "δ": "delta", "ε": "epsilon", "ϵ": "varepsilon",
    "ζ": "zeta", "η": "eta", "θ": "theta", "ϑ": "vartheta", "ι": "iota", "κ": "kappa",
    "λ": "lambda", "μ": "mu", "µ": "mu", "ν": "nu", "ξ": "xi", "ο": "omicron", "π": "pi",
    "ρ": "rho", "ϱ": "varrho", "σ": "sigma", "ς": "varsigma", "τ": "tau", "υ": "upsilon",
    "φ": "phi", "ϕ": "varphi", "χ": "chi", "ψ": "psi", "ω": "omega",
    "Α": "Alpha", "Β": "Beta", "Γ": "Gamma", "Δ": "Delta", "Ε": "Epsilon", "Ζ": "Zeta",
    "Η": "Eta", "Θ": "Theta", "Ι": "Iota", "Κ": "Kappa", "Λ": "Lambda", "Μ": "Mu",
    "Ν": "Nu", "Ξ": "Xi", "Ο": "Omicron", "Π": "Pi", "Ρ": "Rho", "Σ": "Sigma", "Τ": "Tau",
    "Υ": "Upsilon", "Φ": "Phi", "Χ": "Chi", "Ψ": "Psi", "Ω": "Omega",
}
_GREEK_RE = re.compile("[" + "".join(_GREEK_NAMES) + "]")


def has_greek(text: str | None) -> bool:
    return text is not None and _GREEK_RE.search(text) is not None


def canonicalise_greek(src: str) -> str:
    """Replace Greek letters by their ASCII names, leaving string literals untouched."""
    if not src or not _GREEK_RE.search(src):
        return src
    parts = _STRING_SPLIT.split(src)
    for i in range(0, len(parts), 2):
        parts[i] = _GREEK_RE.sub(lambda m: _GREEK_NAMES[m.group(0)], parts[i])
    return "".join(parts)


MAX_SOURCE_LEN = 20_000
MAX_AST_NODES  = 2_000


# ---------------------------------------------------------------------------
# Selector-function registry
#
# Some library functions take a *name* as an argument, e.g. the CoolProp
# property lookups H("Water", T, P). The evaluator registers those function
# names with `register_selector_functions`; the parser then permits a string
# literal only as a direct positional argument of a registered call.
#
# Everywhere else — standalone, in arithmetic, as a keyword argument, as an
# argument to a user-defined function — a string literal is a ParseError. So
# worksheet source can never construct, concatenate, slice, or compare strings
# except by passing a bare literal to a function the evaluator registered.
# ---------------------------------------------------------------------------
SELECTOR_FUNCS: set[str] = set()


def register_selector_functions(names) -> None:
    """Whitelist function names whose string-literal arguments are allowed."""
    SELECTOR_FUNCS.update(names)


# --- Source preprocessing ---------------------------------------------------

# x^2 -> x**2 (but leave `**` alone)
_CARET = re.compile(r"(?<!\*)\^(?!\*)")

# Implicit multiplication: NUMBER followed by IDENT or OPEN PAREN.
# The negative lookbehind prevents matching digits inside identifiers,
# and the alternation `[eE][+-]?\d+` handles scientific notation as one unit
# (so `2e-3 MPa` becomes `2e-3 * MPa`, never `2*e-3 MPa`).
_IMP_NUM = re.compile(
    r"(?<![A-Za-z0-9_.])"
    r"(\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)"
    r"(?![eE][+-]?\d)"     # never split inside an exponent: 2e-3, 4e18 stay one number
    r"(?![jJ](?![A-Za-z0-9_]))"   # never split a complex literal: 3j, 1j stay one number
    r"(\s*)"
    r"([A-Za-z_(])"
)

# Implicit multiplication: CLOSE PAREN followed by NUMBER, IDENT, or OPEN.
_IMP_PAREN = re.compile(r"(\))(\s*)([0-9A-Za-z_(])")


# Derivative notation: y'(t) -> y__d1(t), y''(t) -> y__d2(t) (an identifier the AST allowlist accepts)
_DERIV = re.compile(r"\b([A-Za-z_]\w*)('+)(?=\s*\()")


# --- check(<predicate>) -> check("{\"conds\": [<predicate>]}") ------------
# A goal predicate is one of the shapes the evaluator's eval_goal_cond()
# accepts. This preprocessor lets the user write it as a nested call rather
# than as a JSON string. It rewrites the *argument* of check(...) only, and
# only when the argument is a single call expression of a known predicate
# name. Everything else is left alone, so a genuine `check(x < 5)` check
# block is unaffected.
_GOAL_PREDICATES = {
    "eqlen", "ne", "perp", "par", "angleeq", "online",
    "between", "same", "drawn", "or",
}

def _rewrite_check_calls(src: str) -> str:
    """Rewrite check(pred(...)) to check('{"conds": [[...]]}').

    Only the outermost check(...) whose argument is a single nested call is
    rewritten. Whitespace between tokens is preserved because the argument
    tokens are re-emitted verbatim. Strings inside the argument are left
    alone: the caller is expected to pass bare identifiers or numbers.
    """
    out = []
    i = 0
    n = len(src)
    while i < n:
        # Find the next `check` identifier at a token boundary.
        m = re.compile(r"\bcheck\s*\(").search(src, i)
        if not m:
            out.append(src[i:])
            break
        out.append(src[i:m.start()])
        # Locate the matching close paren of check(...).
        depth = 1
        j = m.end()
        while j < n and depth > 0:
            if src[j] == "(":
                depth += 1
            elif src[j] == ")":
                depth -= 1
            j += 1
        if depth != 0:
            # Unbalanced: leave the source alone; the parser will report it.
            out.append(src[m.start():])
            break
        arg = src[m.end():j - 1].strip()
        # Does the argument look like `predname(...)` with a known predicate?
        pm = re.match(r"^([A-Za-z_]\w*)\s*\(([\s\S]*)\)$", arg)
        if pm and pm.group(1).lower() in _GOAL_PREDICATES:
            name = pm.group(1).lower()
            inner = pm.group(2)
            # Split top-level commas, keeping quoted segments intact.
            parts, buf, d, q = [], [], 0, None
            for ch in inner:
                if q:
                    buf.append(ch)
                    if ch == q:
                        q = None
                elif ch in ('"', "'"):
                    q = ch
                    buf.append(ch)
                elif ch in "([{":
                    d += 1
                    buf.append(ch)
                elif ch in ")]}":
                    d -= 1
                    buf.append(ch)
                elif ch == "," and d == 0:
                    parts.append("".join(buf).strip())
                    buf = []
                else:
                    buf.append(ch)
            if buf:
                parts.append("".join(buf).strip())
            # Each part must be a bare identifier, a number, or a quoted
            # string. Anything else (a nested call, an operator) is left
            # for the caller to express as a full JSON goal.
            arg_kinds = []
            ok = True
            for p in parts:
                if re.match(r"^[A-Za-z_]\w*$", p) or re.match(r"^-?\d+(?:\.\d+)?$", p):
                    arg_kinds.append(p)
                elif p and p[0] in ('"', "'") and p[-1] == p[0]:
                    arg_kinds.append(p)
                else:
                    ok = False
                    break
            if ok:
                import json as _json
                payload = _json.dumps({"conds": [[name] + arg_kinds]})
                # The payload is JSON, so the inner double quotes must be
                # escaped for the Python source the parser is about to read.
                escaped = payload.replace('"', '\\"')
                out.append('check("' + escaped + '")')
                i = j
                continue
        out.append(src[m.start():j])
        i = j
    return "".join(out)


# String literal, single- or double-quoted, honouring backslash escapes.
# Used to keep every substitution below out of string literals.
#
# Double-quoted strings are always protected, empty allowed: "..." is
# unambiguously a string literal in LaMaTH.
#
# Single-quoted strings are protected only when the content is non-empty
# AND the first character is not `(`. That rule exists because `y''(t)` is
# the second-derivative rewrite in LaMaTH, and `x1'(t) == y_2'(t)` contains
# two derivatives whose flanking quotes would otherwise be paired as a
# string. A real LaMaTH selector argument like `H('Water', T, P)` starts
# with an alphanumeric and is still protected.
# NOTE: the outer ( ) is a capturing group. re.split() returns captured
# matches in its output; without it the string literals are consumed and
# dropped, which makes H("Water", T, P) disappear before ast.parse sees it.
_STRING_SPLIT = re.compile(
    r'("(?:[^"\\]|\\.)*"'         # double-quoted: any content, empty allowed
    r"|"
    r"'[^'(\\][^'\\]*')"          # single-quoted: non-empty, first char not ( or '
)


_FBD_BARE_JSON = re.compile(r"\bfbd\s*\(\s*(\{[\s\S]*\})\s*\)")

@lru_cache(maxsize=4096)
def _preprocess(src: str) -> str:
    """Apply worksheet-to-Python source rewrites to the code, but never inside strings."""
    parts = _STRING_SPLIT.split(src)
    # parts alternates: code, string, code, string, ..., code (all even indices are code)
    for i in range(0, len(parts), 2):
        s = _GREEK_RE.sub(lambda m: _GREEK_NAMES[m.group(0)], parts[i])
        s = _DERIV.sub(lambda m: f"{m.group(1)}__d{len(m.group(2))}", s)
        s = _CARET.sub("**", s)
        s = _IMP_NUM.sub(r"\1*\2\3", s)
        s = _IMP_PAREN.sub(r"\1*\2\3", s)
        # fbd({...}) -> fbd("{...}"): the FBD editor stores its diagram as a
        # JSON object, and a bare brace expression is not valid Python. Quote
        # it here so ast.parse sees a string literal; the selector gate in
        # _check_string_literals still applies once `fbd` is registered.
        s = _FBD_BARE_JSON.sub(lambda m: 'fbd("' + m.group(1) + '")', s)
        # check(eqlen(A, B, C, D)) -> check('{"conds": [["eqlen","A","B","C","D"]]}')
        s = _rewrite_check_calls(s)
        parts[i] = s
    return "".join(parts)


def _check_string_literals(tree: ast.AST) -> None:
    """String literals allowed only as direct positional args of a selector call.

    Builds a parent map, then checks every string Constant. A string is
    accepted only when its parent is an ast.Call whose func is a Name that
    was registered via `register_selector_functions`, and the string is one
    of that call's positional args (not a keyword value).
    """
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant):
            continue
        if isinstance(node.value, bytes):
            raise ParseError("Byte literals are not allowed in worksheet expressions")
        if not isinstance(node.value, str):
            continue

        parent = parents.get(node)
        if not isinstance(parent, ast.Call):
            raise ParseError(
                f"String literal {node.value!r} is not allowed here; strings "
                f"are accepted only as arguments of registered selector "
                f"functions (e.g. H(\"Water\", T, P))")
        if not (isinstance(parent.func, ast.Name) and parent.func.id in SELECTOR_FUNCS):
            fname = parent.func.id if isinstance(parent.func, ast.Name) else "this function"
            raise ParseError(
                f"String literal {node.value!r} is not allowed as an argument "
                f"to {fname!r}; only registered selector functions accept strings")
        if node not in parent.args:
            raise ParseError(
                f"String literal {node.value!r} must be passed as a positional "
                f"argument, not as a keyword argument")


# --- Public entry point -----------------------------------------------------

def parse(src: str) -> ast.Expression:
    """Parse a worksheet expression. Returns a validated AST."""
    if src is None:
        raise ParseError("Empty expression")
    src = src.strip()
    if not src:
        raise ParseError("Empty expression")
    if len(src) > MAX_SOURCE_LEN:
        raise ParseError(f"Expression too long ({len(src)} chars, max {MAX_SOURCE_LEN})")

    preprocessed = _preprocess(src)

    try:
        tree = ast.parse(preprocessed, mode="eval")
    except SyntaxError as exc:
        msg = exc.msg or "syntax error"
        col = exc.offset if exc.offset is not None else 0
        raise ParseError(f"{msg} (column {col})") from None

    n_nodes = sum(1 for _ in ast.walk(tree))
    if n_nodes > MAX_AST_NODES:
        raise ParseError(
            f"Expression too complex ({n_nodes} AST nodes, max {MAX_AST_NODES})"
        )

    # Basic structural validation -- reject obviously disallowed top-level
    # nodes early, before the evaluator sees them. The evaluator still
    # rejects anything not in its own whitelist; this is a fast-fail.
    for node in ast.walk(tree):
        if isinstance(node, (ast.Attribute, ast.Lambda,
                             ast.ListComp, ast.SetComp, ast.DictComp,
                             ast.GeneratorExp, ast.NamedExpr,
                             ast.Starred, ast.Import, ast.ImportFrom,
                             ast.JoinedStr, ast.FormattedValue)):
            raise ParseError(
                f"'{type(node).__name__}' is not allowed in worksheet expressions"
            )

    _check_string_literals(tree)
    return tree


def collect_names(tree: ast.AST) -> set[str]:
    """Return every free identifier in the expression (function names included).

    The evaluator filters function names out; the resolver filters unit
    symbols out. Everything that remains must be a Variable block.
    """
    return {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}


def collect_variable_refs(tree: ast.AST) -> set[str]:
    """Return the identifiers that must be resolved as variables.

    Excludes the names used in Call position (those are function names,
    resolved via the function allowlist, not the scope).
    """
    called = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            called.add(node.func.id)
    return collect_names(tree) - called