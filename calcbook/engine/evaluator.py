"""Dependency resolution + AST evaluation."""
from __future__ import annotations
from dataclasses import replace
from .parser import canonicalise_greek
import ast
import math
from pathlib import Path
from typing import Any, Iterable
import numpy as np
import pint
import re as _re
from .blocks import Block, BlockResult
from .errors import ParseError, EvaluationError, DimensionalError, CycleError
from .parser import parse, collect_variable_refs, collect_names, register_selector_functions
from .units import UNIT_PREFIX, mark_units
from .units import ureg, UNIT_SYMBOLS, CONSTANTS, format_quantity, apply_unit
from .solvers import SOLVER_STUBS, group_solve_blocks, resolve_solve
from .odes import ODE_FUNCS
from .native import NativeFunction
from .solvers import solver_call
from .units import register_custom_unit
from .analysis import APPROVED_ANALYSIS
import sympy as sp
from sympy.matrices.exceptions import ShapeError
from sympy.parsing.sympy_parser import parse_expr
_TEMPLATE_REGISTRY: dict | None = None

def _get_template_registry():
    global _TEMPLATE_REGISTRY
    if _TEMPLATE_REGISTRY is not None:
        return _TEMPLATE_REGISTRY
    from ..templates.registry import discover_templates
    from importlib.resources import files as _pkg_files
    try:
        _templates_dir = Path(str(_pkg_files('calcbook.templates')))
    except Exception:
        _templates_dir = Path(__file__).resolve().parent.parent / 'templates'
    _TEMPLATE_REGISTRY = discover_templates(_templates_dir)
    return _TEMPLATE_REGISTRY

def _wrap_fluids_function(name, fn, param_units, result_unit):
    """Wrap a plain-Python `fluids` function so it accepts and returns
    pint.Quantity. The ƒx library generates `Reynolds(...)`, `Blasius(...)`,
    etc. as worksheet calls; without this wrapper the evaluator's
    APPROVED_FUNCS has no `Reynolds` and the call raises
    `Unknown function: Reynolds`."""

    def call(*args):
        if len(args) != len(param_units):
            raise EvaluationError(f'{name} expects {len(param_units)} argument(s), got {len(args)}')
        raw = []
        for i, (a, u) in enumerate(zip(args, param_units)):
            if isinstance(a, pint.Quantity):
                if u is None:
                    if not a.dimensionless:
                        raise EvaluationError(f'{name}(): argument {i + 1} must be dimensionless, got {a.units}')
                    raw.append(float(a.magnitude))
                else:
                    try:
                        raw.append(float(a.to(u).magnitude))
                    except pint.DimensionalityError as exc:
                        raise EvaluationError(f"{name}(): argument {i + 1} has units {(exc.units2 if hasattr(exc, 'units2') else a.units)} but expects {u}") from None
            else:
                raw.append(float(a))
        try:
            out = fn(*raw)
        except Exception as exc:
            raise EvaluationError(f'{name}(): {exc}') from None
        if result_unit is not None:
            return ureg.Quantity(float(out), result_unit)
        return ureg.Quantity(float(out))
    call.__name__ = name
    return call

class FBDSpec:
    """A parsed free-body diagram.

    Wraps the dict a `fbd(...)` block carries (v, bodies, forces, moments,
    supports, dims) so a worksheet can store it under a name. The `check_fbd`
    builtin is the only consumer. It is intentionally not iterable, numeric,
    or printable: a diagram is a diagram, not a value.
    """
    __slots__ = ('spec', 'name')

    def __init__(self, spec: dict, name: str=''):
        self.spec = spec
        self.name = name

    def __repr__(self) -> str:
        n_objects = sum((len(self.spec.get(k, []) or []) for k in ('bodies', 'forces', 'moments', 'supports', 'dims')))
        label = self.name or '<unnamed>'
        return f'FBDSpec({label}, {n_objects} object(s))'

    def _no(self, op: str):
        raise EvaluationError(f"Cannot apply {op} to a free-body diagram ({self.name or 'unnamed'}). An FBD has no arithmetic; use check_fbd(<name>) for its equilibrium residual.")

    def __add__(self, other):
        self._no('+')

    def __radd__(self, other):
        self._no('+')

    def __sub__(self, other):
        self._no('-')

    def __rsub__(self, other):
        self._no('-')

    def __mul__(self, other):
        self._no('*')

    def __rmul__(self, other):
        self._no('*')

    def __truediv__(self, other):
        self._no('/')

    def __rtruediv__(self, other):
        self._no('/')

    def __pow__(self, other):
        self._no('**')

    def __neg__(self):
        self._no('unary -')

    def __lt__(self, other):
        self._no('<')

    def __le__(self, other):
        self._no('<=')

    def __gt__(self, other):
        self._no('>')

    def __ge__(self, other):
        self._no('>=')
FLUIDS_STATUS: dict[str, Any] = {'available': False, 'reason': 'not attempted', 'failed': {}}
FUNCTION_CITATIONS: dict[str, dict] = {}
_FLUIDS_NAMES: set[str] = set()
_FLUIDS_REGISTERED: bool = False

def get_function_citation(name: str):
    """Citation record for an imported library function, or None."""
    return FUNCTION_CITATIONS.get(name)

def _ensure_fluids_registered() -> None:
    """Run `_register_fluids_natives()` at most once, on first use.

    Called from two places: the built-in dispatch in `_eval_node` (when a
    name is not in APPROVED_FUNCS) and `_unknown_function_message` (so the
    error text can say whether the missing function belongs to fluids).
    Idempotent; the flag is set before the call so a failure inside
    `_register_fluids_natives` cannot cause an infinite loop through the
    dispatch path.
    """
    global _FLUIDS_REGISTERED
    if _FLUIDS_REGISTERED:
        return
    _FLUIDS_REGISTERED = True
    _register_fluids_natives()

def _unknown_function_message(name: str) -> str:
    """'Unknown function: X', plus the reason when X belongs to the fluids library."""
    if not _FLUIDS_REGISTERED:
        _ensure_fluids_registered()
    if name in _FLUIDS_NAMES:
        why = FLUIDS_STATUS['failed'].get(name) or FLUIDS_STATUS['reason'] or 'it failed to register'
        return f"Unknown function: {name} (provided by the 'fluids' library, which is unavailable: {why})"
    return f'Unknown function: {name}'

def _register_fluids_natives():
    """Pull every fluids function the ƒx library exposes, wrap it as a pint-aware
    callable, and put it in APPROVED_FUNCS with its citation. A missing optional
    dependency does not stop the evaluator, but the reason is recorded in
    FLUIDS_STATUS, logged, and shown in the 'Unknown function' error."""
    global _FLUIDS_REGISTERED
    _FLUIDS_REGISTERED = True
    import logging
    log = logging.getLogger(__name__)
    FLUIDS_STATUS.update(available=False, reason=None, failed={})
    try:
        from .formulas import FLUIDS_FUNCTIONS, fluids_citation
    except Exception as exc:
        FLUIDS_STATUS['reason'] = f'the formulas module could not be imported ({exc!r})'
        log.warning('fluids functions not registered: %s', FLUIDS_STATUS['reason'])
        return
    _FLUIDS_NAMES.update((n for _m, n, _p, _c in FLUIDS_FUNCTIONS))
    try:
        import importlib
        import fluids
        from fluids.units import parse_numpydoc_variables_units
    except Exception as exc:
        FLUIDS_STATUS['reason'] = f'not installed or failed to import ({exc!r}); run: pip install fluids'
        log.warning('fluids functions not registered: %s', FLUIDS_STATUS['reason'])
        return
    for mod_name, fn_name, params, _category in FLUIDS_FUNCTIONS:
        if fn_name in APPROVED_FUNCS:
            continue
        try:
            module = importlib.import_module(mod_name)
            fn = getattr(module, fn_name)
            doc = parse_numpydoc_variables_units(fn)
            doc_units = dict(zip(doc['Parameters']['vars'], doc['Parameters']['units']))
            param_units = []
            for p in params:
                u = doc_units.get(p, '')
                param_units.append(None if u in ('', '-', 'dimensionless') else ureg.Unit(u.replace('^', '**')))
            ru = doc['Returns']['units'][0] if doc['Returns']['units'] else ''
            result_unit = None if ru in ('', '-', 'dimensionless') else ureg.Unit(ru.replace('^', '**'))
            wrapped = _wrap_fluids_function(fn_name, fn, param_units, result_unit)
            cite = fluids_citation(fn, mod_name, fn_name)
            wrapped.citation = cite
            FUNCTION_CITATIONS[fn_name] = cite
            APPROVED_FUNCS[fn_name] = wrapped
        except Exception as exc:
            FLUIDS_STATUS['failed'][fn_name] = repr(exc)
            log.warning('fluids function %s not registered: %r', fn_name, exc)
    FLUIDS_STATUS['available'] = True

def _clean_complex(c: complex) -> complex:
    """Snap a cmath residue to the nearest exact value.

    cmath computes exp(0.5 * log(z)) for z**0.5, so sqrt(-1) returns
    6.123e-17+1j instead of 1j: the real part is not bit-exact zero.
    Snap a component whose magnitude is below 1e-12 * max(1, |c|) to 0.0
    so downstream code (re, im, arg) sees an exact zero.
    """
    if not isinstance(c, complex):
        return c
    scale = max(1.0, abs(c))
    re_ = c.real if abs(c.real) > 1e-12 * scale else 0.0
    im_ = c.imag if abs(c.imag) > 1e-12 * scale else 0.0
    return complex(re_, im_)

def _f_sqrt(x):
    """Square root. A negative real or a complex argument returns a complex
    quantity; cmath's result has an exact-zero real part where it should,
    unlike pint's float-pow fallback (which leaks ~6e-17 into the real part
    of sqrt(-1))."""
    if isinstance(x, pint.Quantity):
        m = x.magnitude
        if isinstance(m, complex):
            c = _clean_complex(m ** 0.5)
            return ureg.Quantity(c, x.units ** 0.5) if x.units != ureg.dimensionless else ureg.Quantity(c)
        if m < 0:
            c = _clean_complex(complex(m) ** 0.5)
            return ureg.Quantity(c) if x.units == ureg.dimensionless else ureg.Quantity(c, x.units ** 0.5)
        if x.units == ureg.dimensionless:
            return ureg.Quantity(math.sqrt(m))
        return ureg.Quantity(math.sqrt(m), x.units ** 0.5)
    if isinstance(x, complex):
        return ureg.Quantity(x ** 0.5)
    if x < 0:
        return ureg.Quantity(complex(x) ** 0.5)
    return ureg.Quantity(math.sqrt(x))

def _f_abs(x):
    if isinstance(x, pint.Quantity):
        mag = x.magnitude
        if isinstance(mag, complex):
            return ureg.Quantity(float(abs(complex(mag))), x.units)
        if isinstance(mag, sp.Basic):
            raise EvaluationError(f'abs(): cannot take the magnitude of a symbolic value ({mag!r}); the operand is not a plain number')
    return abs(x)

def _angle_to_rad(x):
    if not isinstance(x, pint.Quantity):
        return float(x)
    if x.dimensionless:
        return float(x.to('radian').magnitude)
    raise EvaluationError(f'Trig function expects an angle or dimensionless, got {x.units}')

def _f_sin(x):
    return ureg.Quantity(math.sin(_angle_to_rad(x)))

def _f_cos(x):
    return ureg.Quantity(math.cos(_angle_to_rad(x)))

def _f_tan(x):
    return ureg.Quantity(math.tan(_angle_to_rad(x)))

def _require_dimensionless(x, fn_name):
    if not isinstance(x, pint.Quantity):
        return float(x)
    if not x.dimensionless:
        raise EvaluationError(f'{fn_name} requires a dimensionless argument, got {x.units}')
    return float(x.magnitude)

def _f_log(x):
    return ureg.Quantity(math.log10(_require_dimensionless(x, 'log')))

def _f_ln(x):
    return ureg.Quantity(math.log(_require_dimensionless(x, 'ln')))

def _f_exp(x):
    return ureg.Quantity(math.exp(_require_dimensionless(x, 'exp')))

def _f_min(*args):
    if not args:
        raise EvaluationError('min needs args')
    return min(args)

def _f_max(*args):
    if not args:
        raise EvaluationError('max needs args')
    return max(args)

def _f_iterate(init_val, expr, count):
    """Runs a loop 'count' times, updating the variable in the expression."""
    import sympy as sp
    if not isinstance(expr, sp.Expr):
        return init_val
    syms = list(expr.free_symbols)
    if not syms:
        return init_val
    var = syms[0]
    val = init_val
    if isinstance(val, pint.Quantity):
        val = float(val.magnitude)
    for _ in range(int(count)):
        val = float(expr.subs(var, val))
    return ureg.Quantity(val)

def _f_nsolve(eq, var, guess):
    return sp.nsolve(eq, var, guess)
APPROVED_FUNCS: dict[str, Any] = {'sqrt': _f_sqrt, 'abs': _f_abs, 'sin': _f_sin, 'cos': _f_cos, 'tan': _f_tan, 'log': _f_log, 'ln': _f_ln, 'exp': _f_exp, 'min': _f_min, 'max': _f_max, 'iterate': _f_iterate, 'diff': lambda expr, var: sp.diff(expr, var), 'integrate': lambda expr, var: sp.integrate(expr, var), 'simplify': lambda expr: sp.simplify(expr), 'solve': lambda eq, var: sp.solve(eq, var), 'nsolve': _f_nsolve, 'limit': lambda expr, var, point: sp.limit(expr, var, point), 'expand': lambda expr: sp.expand(expr), 'factor': lambda expr: sp.factor(expr)}

class UserFunction:

    def __init__(self, name: str, params: list[str], ast_body: ast.AST, raw_str: str, scope=None):
        self.name = name
        self.params = params
        self.ast_body = ast_body
        self.raw_str = raw_str
        self._scope = scope

    def __call__(self, *args, scope=None):
        if len(args) != len(self.params):
            raise EvaluationError(f'Function {self.name} expects {len(self.params)} argument(s), got {len(args)}')
        local = dict(self._scope if scope is None else scope)
        local.update(zip(self.params, args))
        try:
            return _eval_node(self.ast_body, local)
        except _ReturnSignal as sig:
            return sig.value

def _is_tagged(x) -> bool:
    return isinstance(x, pint.Quantity) and isinstance(x.magnitude, sp.MatrixBase)

def _scalarize(x):
    """sympy number -> pint Quantity(float). Matrices and symbolic expressions pass through."""
    if isinstance(x, sp.MatrixBase):
        return x
    if isinstance(x, sp.Basic) and x.is_number:
        return ureg.Quantity(float(x))
    return x

def _norm_q(x):
    """A dimensionless unit-tagged matrix collapses to a plain Matrix."""
    if _is_tagged(x) and x.dimensionless:
        return x.m_as('dimensionless')
    return x

def _untag(M):
    """(matrix, unit-or-None). Works for plain and unit-tagged matrices."""
    if _is_tagged(M):
        return (M.magnitude, M.units)
    return (M, None)

def _retag(val, unit):
    """Attach `unit` (or None) to a matrix / scalar result of a matrix function."""
    if unit is None:
        return _scalarize(val)
    if isinstance(val, sp.MatrixBase):
        return _norm_q(ureg.Quantity(val, unit))
    val = _scalarize(val)
    return _norm_q(val * unit) if isinstance(val, pint.Quantity) else val

def _unit_pow(u, n):
    return None if u is None else u ** n

def _unit_mul(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return a * b

def _require_finite_matrix(M):
    if M.has(sp.nan, sp.zoo, sp.oo, -sp.oo):
        raise EvaluationError('Non-finite matrix entry')

def _matrix_type_error(op, left, right, exc) -> str:
    """Friendly message for operations SymPy matrices do not support."""
    lm = isinstance(left, sp.MatrixBase) or _is_tagged(left)
    rm = isinstance(right, sp.MatrixBase) or _is_tagged(right)
    if not (lm or rm):
        return str(exc)
    if isinstance(op, ast.Div) and rm:
        return 'Cannot divide by a matrix; use A * inv(B) for matrix division'
    if isinstance(op, (ast.Add, ast.Sub)):
        return 'Cannot add or subtract a scalar and a matrix; both operands must be matrices of the same shape'
    return f'Unsupported matrix operation: {exc}'

def _eval_list_node(node: ast.List, scope: dict) -> 'sp.MatrixBase':
    """`[1, 2, 3]` → column vector; `[[1,2],[3,4]]` → 2×2 matrix."""
    elements = [_eval_node(e, scope) for e in node.elts]

    def _scalar(e):
        if isinstance(e, pint.Quantity):
            if e.dimensionless:
                val = e.magnitude
                if isinstance(val, float) and val.is_integer():
                    return int(val)
                return val
            raise EvaluationError(f'Matrix elements must be dimensionless (got {e}). Multiply the whole matrix by the unit instead, e.g. M * kg.')
        if isinstance(e, sp.MatrixBase):
            return e
        return e
    if elements and all((isinstance(e, sp.MatrixBase) for e in elements)):
        rows = []
        for e in elements:
            if e.rows == 1:
                rows.append([_scalar(e[0, j]) for j in range(e.cols)])
            elif e.cols == 1:
                rows.append([_scalar(e[i, 0]) for i in range(e.rows)])
            else:
                raise EvaluationError('Nested list must form a row or column')
        return sp.Matrix(rows)
    return sp.Matrix([_scalar(e) for e in elements])

def _mul(left, right):
    """Multiply two operands, constructing an offset-unit quantity when needed.

    ``500 * degC`` cannot be expressed as multiplication: degC and degF are
    offset units, so pint raises OffsetUnitCalculusError because the meaning
    is ambiguous (500 degrees on the Celsius scale, or 500 kelvin-sized
    steps?). In a worksheet, ``500 degC`` unambiguously means a temperature
    of 500 degrees Celsius, so build the quantity directly. Multiplicative
    units (m, Pa, J, ...) never reach this branch — they multiply normally.
    """
    try:
        return left * right
    except pint.errors.OffsetUnitCalculusError:
        if isinstance(right, pint.Unit) and isinstance(left, pint.Quantity) and left.dimensionless:
            return ureg.Quantity(float(left.magnitude), right)
        if isinstance(left, pint.Unit) and isinstance(right, pint.Quantity) and right.dimensionless:
            return ureg.Quantity(float(right.magnitude), left)
        raise
    except ShapeError:

        def shape(v):
            m = v.magnitude if isinstance(v, pint.Quantity) else v
            return f'{m.rows}x{m.cols}' if hasattr(m, 'rows') else 'scalar'
        raise EvaluationError(f'Matrix size mismatch: cannot multiply a {shape(left)} operand by a {shape(right)} operand. * is the matrix product, so the inner dimensions must match. For two vectors use dot(a, b) for the dot product or cross(a, b) for the cross product') from None

def _add(left, right):
    """Add two operands, translating the absolute-temperature case.

    ``300 degC + 200 degC`` is ambiguous: 200 degC is an absolute temperature,
    not a 200-degree difference, so pint raises OffsetUnitCalculusError rather
    than guess. A difference needs a delta unit (``200 delta_degC``). The
    subtraction of two absolutes yields a delta and is handled by pint
    directly, so it never reaches this function.
    """
    try:
        return left + right
    except pint.errors.OffsetUnitCalculusError:
        raise EvaluationError(f'Cannot add two absolute temperatures ({left} + {right}); use a delta temperature (e.g. 200 delta_degC) for the second operand') from None
_CALCULUS_FUNCS = {'diff', 'integrate', 'solve', 'nsolve', 'limit', 'expand', 'factor', 'simplify'}

def _inject_calculus_vars(node: ast.AST) -> set[str]:
    """NOTE: mutates `node` in place — it appends an implicit `, x` to
    diff/integrate calls. Call on freshly parsed trees only (never on a shared
    tree that another caller will reuse)."""
    'Add the implicit \', x\' to diff/integrate and return all formal variables.\n\n    For solve/nsolve/limit, only register the variable the caller named.\n    For expand/factor/simplify, register nothing: SymPy will infer symbols\n    from the expression it parses.\n\n    This must run before any scope substitution.  It fixes the old regex bug:\n        if "diff(" in expr_str and "," not in expr_str: ...\n    which was both too broad and too late.\n    '
    formal: set[str] = set()
    calls = [n for n in ast.walk(node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and (n.func.id in _CALCULUS_FUNCS)]
    for call in calls:
        fname = call.func.id # type: ignore[attr-defined]
        if fname in ('diff', 'integrate'):
            if len(call.args) == 1:
                call.args.append(ast.Name(id='x', ctx=ast.Load()))
            if len(call.args) != 2:
                raise EvaluationError(f'{fname}() expects {fname}(expr) or {fname}(expr, variable)')
            var = call.args[1]
            if not isinstance(var, ast.Name):
                raise EvaluationError(f'{fname}(): the variable must be a plain name, e.g. {fname}(x^2, x)')
            formal.add(var.id)
        elif fname == 'solve':
            if len(call.args) >= 2:
                var = call.args[1]
                if isinstance(var, ast.Name):
                    formal.add(var.id)
        elif fname == 'nsolve':
            if len(call.args) != 3:
                raise EvaluationError('nsolve(expr, var, guess) requires exactly 3 arguments')
            var = call.args[1]
            if not isinstance(var, ast.Name):
                raise EvaluationError('nsolve(): the second argument must be a plain variable name')
            formal.add(var.id)
        elif fname == 'limit':
            if len(call.args) != 3:
                raise EvaluationError('limit(expr, var, point) requires exactly 3 arguments')
            var = call.args[1]
            if not isinstance(var, ast.Name):
                raise EvaluationError('limit(): the second argument must be a plain variable name')
            formal.add(var.id)
    return formal

def _symbolic_local_dict(scope, formal_names, names):
    """Build a SymPy local_dict for a symbolic calculus expression.

    Formal variables always become Symbols.  Other worksheet names are
    substituted only if they are dimensionless; unit-carrying names are
    rejected rather than silently stripped.
    """
    local = {'diff': sp.diff, 'integrate': sp.integrate, 'limit': sp.limit, 'simplify': sp.simplify, 'expand': sp.expand, 'factor': sp.factor, 'solve': sp.solve, 'nsolve': sp.nsolve, 'iterate': _f_iterate, 'log10': lambda x: sp.log(x, 10), 'sin': sp.sin, 'cos': sp.cos, 'tan': sp.tan, 'exp': sp.exp, 'log': sp.log, 'sqrt': sp.sqrt, 'eye': sp.eye, 'zeros': sp.zeros, 'ones': sp.ones, 'det': lambda m: m.det(), 'inv': lambda m: m.inv(), 'transpose': lambda m: m.T, 'trace': lambda m: m.trace(), 'rank': lambda m: m.rank(), 'dot': lambda u, v: u.dot(v), 'cross': lambda u, v: u.cross(v), 'norm': lambda v: v.norm()}
    for s in ('E', 'I', 'N', 'O', 'Q', 'S'):
        local[s] = sp.Symbol(s)
    for name in names:
        if name in formal_names:
            local[name] = sp.Symbol(name)
            continue
        if name in scope:
            v = scope[name]
            if isinstance(v, pint.Quantity):
                if _is_tagged(v):
                    raise EvaluationError(f"Unit-tagged matrix '{name}' cannot be used in a symbolic diff/integrate expression; divide by its unit first")
                if not v.dimensionless:
                    raise EvaluationError(f"Cannot use unit-carrying variable '{name}' ({v}) as a coefficient in a symbolic diff/integrate expression; divide by its unit first, e.g. {name}/<unit>")
                local[name] = float(v.magnitude)
            elif isinstance(v, (int, float)):
                local[name] = v
            elif isinstance(v, sp.Basic):
                local[name] = v
            elif isinstance(v, sp.MatrixBase):
                local[name] = v
            elif isinstance(v, UserFunction):
                local[name] = v
        elif name.startswith(UNIT_PREFIX):
            raise EvaluationError(f"Unit-carrying literal '{name[len(UNIT_PREFIX):]}' cannot be used in a symbolic diff/integrate expression; use a dimensionless coefficient")
    return local

def _parse_calculus_expr(body: ast.AST, scope: dict, formal_names: set[str]) -> sp.Expr:
    for node in ast.walk(body):
        if isinstance(node, ast.Name) and node.id.startswith(UNIT_PREFIX):
            unit_name = node.id[len(UNIT_PREFIX):]
            raise EvaluationError(f"Unit-carrying literal '{unit_name}' cannot be used in a symbolic diff/integrate expression; use a dimensionless coefficient")
    names = collect_names(body)
    local = _symbolic_local_dict(scope, formal_names, names)
    return parse_expr(ast.unparse(body), local_dict=local)

def _eval_node(node: ast.AST, scope: dict[str, Any]) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, scope)
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise EvaluationError('Only simple function calls are allowed')
        name = node.func.id
        if name in scope and isinstance(scope[name], UserFunction):
            fn = scope[name]
            if len(node.args) != len(fn.params):
                raise EvaluationError(f'Function {name} expects {len(fn.params)} argument(s), got {len(node.args)}')
            args = [_eval_node(a, scope) for a in node.args]
            return fn(*args, scope=scope)
        if name in scope and isinstance(scope[name], NativeFunction):
            return scope[name](*[_eval_node(a, scope) for a in node.args])
        if name == '_if_':
            if len(node.args) != 3:
                raise EvaluationError('if(cond, a, b) requires exactly 3 arguments')
            cond = _eval_node(node.args[0], scope)
            branch = node.args[1] if _is_truthy(cond) else node.args[2]
            return _eval_node(branch, scope)
        if name == '_for_':
            if len(node.args) not in (4, 5):
                raise EvaluationError('for(var, start, end, body) or for(var, start, end, step, body)')
            if not isinstance(node.args[0], ast.Name):
                raise EvaluationError('for(): loop variable must be a plain name')
            var_name = node.args[0].id
            start = _as_float(_eval_node(node.args[1], scope))
            end = _as_float(_eval_node(node.args[2], scope))
            if len(node.args) == 5:
                step = _as_float(_eval_node(node.args[3], scope))
                body = node.args[4]
            else:
                step = 1.0
                body = node.args[3]
            if step == 0:
                raise EvaluationError('for(): step must be nonzero')
            local = dict(scope)
            results = []
            i = start
            iterations = 0
            eps = 1e-12 * max(1.0, abs(end - start))
            if step > 0:
                while i <= end + eps:
                    iterations += 1
                    if iterations > 999:
                        raise EvaluationError('for(): exceeded 999 iterations — check start/end/step')
                    local[var_name] = ureg.Quantity(i)
                    results.append(_eval_node(body, local))
                    i += step
            else:
                while i >= end - eps:
                    iterations += 1
                    if iterations > 999:
                        raise EvaluationError('for(): exceeded 999 iterations — check start/end/step')
                    local[var_name] = ureg.Quantity(i)
                    results.append(_eval_node(body, local))
                    i += step
            return _stack_values(results)
        if name == '_while_':
            if len(node.args) != 4:
                raise EvaluationError('while(var, init, cond, body) requires 4 arguments')
            if not isinstance(node.args[0], ast.Name):
                raise EvaluationError('while(): loop variable must be a plain name')
            var_name = node.args[0].id
            value = _eval_node(node.args[1], scope)
            cond = node.args[2]
            body = node.args[3]
            iterations = 0
            while True:
                local = dict(scope)
                local[var_name] = value
                if not _is_truthy(_eval_node(cond, local)):
                    break
                iterations += 1
                if iterations > 999:
                    raise EvaluationError('while(): exceeded 999 iterations — condition never falsified')
                value = _eval_node(body, local)
            return value
        if name == '_return_':
            if len(node.args) != 1:
                raise EvaluationError('return(x) requires exactly 1 argument')
            raise _ReturnSignal(_eval_node(node.args[0], scope))
        if name in _CALCULUS_FUNCS:
            formal_names = _inject_calculus_vars(node)
            sym_expr = _parse_calculus_expr(node.args[0], scope, formal_names)
            if name == 'diff':
                var = sp.Symbol(node.args[1].id) # type: ignore[attr-defined]
                return sp.diff(sym_expr, var)
            if name == 'integrate':
                var = sp.Symbol(node.args[1].id) # type: ignore[attr-defined]
                return sp.integrate(sym_expr, var)
            if name == 'simplify':
                return sp.simplify(sym_expr)
            if name == 'expand':
                return sp.expand(sym_expr)
            if name == 'factor':
                return sp.factor(sym_expr)
            if name == 'solve':
                if len(node.args) >= 2 and isinstance(node.args[1], ast.Name):
                    var = sp.Symbol(node.args[1].id)
                else:
                    free = sym_expr.free_symbols
                    if len(free) != 1:
                        raise EvaluationError(f'solve({ast.unparse(node.args[0])}) has {len(free)} free variables; give an explicit variable')
                    var = next(iter(free))
                return sp.solve(sym_expr, var)
            if name == 'nsolve':
                var = sp.Symbol(node.args[1].id) # type: ignore[attr-defined]
                guess = _eval_node(node.args[2], scope)
                if isinstance(guess, pint.Quantity):
                    if not guess.dimensionless:
                        raise EvaluationError('nsolve(): the initial guess must be dimensionless')
                    guess = float(guess.magnitude)
                return sp.nsolve(sym_expr, var, float(guess))
            if name == 'limit':
                var = sp.Symbol(node.args[1].id) # type: ignore[attr-defined]
                point = _eval_node(node.args[2], scope)
                if isinstance(point, pint.Quantity):
                    point = float(point.magnitude)
                return sp.limit(sym_expr, var, point)
            raise EvaluationError(f'Unhandled symbolic function: {name}')
        fn = APPROVED_FUNCS.get(name)
        if fn is None:
            _ensure_fluids_registered()
            fn = APPROVED_FUNCS.get(name)
        if fn is None:
            raise EvaluationError(_unknown_function_message(name))
        args = [_eval_node(a, scope) for a in node.args]
        return fn(*args)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool):
            return node.value
        if isinstance(node.value, int):
            return ureg.Quantity(node.value)
        if isinstance(node.value, float):
            return ureg.Quantity(node.value)
        if isinstance(node.value, complex):
            if node.value.imag == 0:
                return ureg.Quantity(float(node.value.real))
            return ureg.Quantity(complex(node.value.real, node.value.imag))
        if isinstance(node.value, str):
            return node.value
        raise EvaluationError(f'Unsupported literal: {node.value!r}')
    if isinstance(node, ast.Name):
        if node.id in scope:
            return scope[node.id]
        if node.id.startswith(UNIT_PREFIX) and node.id in UNIT_SYMBOLS:
            return UNIT_SYMBOLS[node.id]
        raise EvaluationError(f'Undefined variable: {node.id}')
    if isinstance(node, ast.UnaryOp):
        v = _eval_node(node.operand, scope)
        if isinstance(node.op, ast.USub):
            return -v if isinstance(v, (pint.Quantity, sp.Basic, sp.MatrixBase)) else -float(v)
        if isinstance(node.op, ast.UAdd):
            return v
        raise EvaluationError(f'Unsupported unary operator: {type(node.op).__name__}')
    if isinstance(node, ast.BinOp):
        left = _eval_node(node.left, scope)
        right = _eval_node(node.right, scope)
        if isinstance(left, sp.MatrixBase) and isinstance(right, pint.Quantity) and right.dimensionless:
            right = right.magnitude
        elif isinstance(right, sp.MatrixBase) and isinstance(left, pint.Quantity) and left.dimensionless:
            left = left.magnitude
        if isinstance(left, sp.MatrixBase) and isinstance(right, pint.Quantity):
            left = ureg.Quantity(left)
        try:
            if isinstance(node.op, ast.Add):
                result = _norm_q(_add(left, right))
            elif isinstance(node.op, ast.Sub):
                result = _norm_q(left - right)
            elif isinstance(node.op, ast.Mult):
                result = _norm_q(_mul(left, right))
            elif isinstance(node.op, ast.Div):
                result = _norm_q(left / right)
            elif isinstance(node.op, ast.Pow):
                if isinstance(right, pint.Quantity) and right.dimensionless:
                    right = right.magnitude
                result = _norm_q(left ** right)
            elif isinstance(node.op, ast.Mod):
                result = left % right
            else:
                raise EvaluationError(f'Unsupported binary operator: {type(node.op).__name__}')
        except pint.DimensionalityError as exc:
            raise DimensionalError(f'{exc.units1} and {exc.units2} are not compatible') from None
        except ZeroDivisionError:
            raise EvaluationError('Division by zero') from None
        except TypeError as exc:
            raise EvaluationError(_matrix_type_error(node.op, left, right, exc)) from None
        if isinstance(result, pint.Quantity) and (not _is_tagged(result)):
            mag = result.magnitude
            if isinstance(mag, complex):
                c = complex(mag)
                result = ureg.Quantity(float(c.real) if c.imag == 0 else c, result.units)
        return result
    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, scope)
        for op, comparator in zip(node.ops, node.comparators):
            right = _eval_node(comparator, scope)
            if not _compare_ok(op, left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            return all((_eval_node(v, scope) for v in node.values))
        if isinstance(node.op, ast.Or):
            return any((_eval_node(v, scope) for v in node.values))
        raise EvaluationError(f'Unsupported boolean operator: {type(node.op).__name__}')
    if isinstance(node, ast.List):
        return _eval_list_node(node, scope)
    if isinstance(node, ast.Subscript):
        container = _eval_node(node.value, scope)
        unit = None
        if _is_tagged(container):
            container, unit = (container.magnitude, container.units)
        try:
            if isinstance(node.slice, ast.Tuple):
                idx = tuple((_eval_index_value(_eval_node(e, scope)) for e in node.slice.elts))
            else:
                idx = _eval_index_value(_eval_node(node.slice, scope)) # type: ignore[assignment]
            elem = container[idx]
        except (IndexError, TypeError, ValueError, KeyError) as exc:
            raise EvaluationError(f'Cannot index with [...]: {exc}') from None
        return _retag(elem, unit)
    raise EvaluationError(f'Unsupported AST node: {type(node).__name__}')

def _compare_ok(op: ast.cmpop, a, b) -> bool:
    try:
        if isinstance(op, ast.Lt):
            return a < b
        if isinstance(op, ast.LtE):
            return a <= b
        if isinstance(op, ast.Gt):
            return a > b
        if isinstance(op, ast.GtE):
            return a >= b
        if isinstance(op, ast.Eq):
            return a == b
        if isinstance(op, ast.NotEq):
            return a != b
    except pint.DimensionalityError as exc:
        raise DimensionalError(f'Cannot compare {exc.units1} and {exc.units2}') from None
    raise EvaluationError(f'Unsupported comparison: {type(op).__name__}')
import numpy as _np
GOAL_TOL_LEN = 0.0001
GOAL_TOL_ANG = 0.0001

def _gpt(bind, name):
    p = bind.get(name)
    if p is None:
        raise EvaluationError(f"Unknown point '{name}' in goal predicate")
    arr = _np.asarray(p, dtype=float).ravel()
    if arr.size != 2:
        raise EvaluationError(f"Point '{name}' is not 2-D (got {arr.size} components)")
    return arr

def _gdist(a, b) -> float:
    return float(_np.linalg.norm(a - b))

def _gcross(a, b, q) -> float:
    return float((b[0] - a[0]) * (q[1] - a[1]) - (b[1] - a[1]) * (q[0] - a[0]))

def _gd2l(p, a, b) -> float:
    denom = _gdist(a, b)
    if denom < 1e-12:
        return float('inf')
    return abs(_gcross(a, b, p)) / denom

def _gang(a, b, c) -> float:
    u = a - b
    v = c - b
    nu, nv = (_np.linalg.norm(u), _np.linalg.norm(v))
    if nu < 1e-12 or nv < 1e-12:
        return 0.0
    cs = float(_np.dot(u, v) / (nu * nv))
    sn = float(u[0] * v[1] - u[1] * v[0]) / (nu * nv)
    return float(_np.arctan2(abs(sn), cs))

def eval_goal_cond(cond, bind) -> bool:
    """Evaluate one goal predicate (see GOAL predicates above)."""
    if not isinstance(cond, (list, tuple)) or not cond:
        raise EvaluationError(f'Goal predicate must be a non-empty list, got {cond!r}')
    kind = str(cond[0]).lower()
    args = list(cond[1:])
    if kind == 'or':
        if len(args) != 1 or not isinstance(args[0], (list, tuple)):
            raise EvaluationError('"or" takes a list of alternative predicates')
        return any((eval_goal_cond(alt, bind) for alt in args[0]))
    if kind in ('eqlen', 'ne'):
        a, b, c, d = (_gpt(bind, x) for x in args)
        if kind == 'ne':
            return _gdist(a, b) > GOAL_TOL_LEN
        return abs(_gdist(a, b) - _gdist(c, d)) <= GOAL_TOL_LEN * max(1.0, _gdist(a, b), _gdist(c, d))
    if kind == 'perp':
        a, b, c, d = (_gpt(bind, x) for x in args)
        u, v = (b - a, d - c)
        nu, nv = (_np.linalg.norm(u), _np.linalg.norm(v))
        if nu < 1e-12 or nv < 1e-12:
            return False
        return abs(float(_np.dot(u, v)) / (nu * nv)) <= GOAL_TOL_ANG
    if kind == 'par':
        a, b, c, d = (_gpt(bind, x) for x in args)
        u, v = (b - a, d - c)
        nu, nv = (_np.linalg.norm(u), _np.linalg.norm(v))
        if nu < 1e-12 or nv < 1e-12:
            return False
        return abs(u[0] * v[1] - u[1] * v[0]) / (nu * nv) <= GOAL_TOL_ANG
    if kind == 'angleeq':
        a, b, c, d, e, f = (_gpt(bind, x) for x in args)
        ang1, ang2 = (_gang(a, b, c), _gang(d, e, f))
        if ang1 < 1e-09 or ang2 < 1e-09:
            return False
        return abs(ang1 - ang2) <= GOAL_TOL_ANG
    if kind == 'online':
        x, a, b = (_gpt(bind, n) for n in args)
        return _gd2l(x, a, b) < GOAL_TOL_LEN
    if kind == 'between':
        x, a, b = (_gpt(bind, n) for n in args)
        if _gd2l(x, a, b) >= GOAL_TOL_LEN:
            return False
        t = float(_np.dot(x - a, b - a)) / max(1e-12, _gdist(a, b) ** 2)
        return 1e-06 < t < 1 - 1e-06
    if kind == 'same':
        a, b, x, y = (_gpt(bind, n) for n in args)
        s1, s2 = (_gcross(a, b, x), _gcross(a, b, y))
        if abs(s1) < 1e-09 or abs(s2) < 1e-09:
            return False
        return s1 * s2 > 0
    if kind == 'drawn':
        a, b = (_gpt(bind, n) for n in args)
        drawn = bind.get('__drawn__')
        if drawn is None:
            return False
        return frozenset((args[0], args[1])) in drawn
    raise EvaluationError(f"Unknown goal predicate '{kind}'")

def eval_goal(goal, bind) -> bool:
    """Evaluate a full goal: {conds: [pred, ...]} -> all must hold."""
    if not isinstance(goal, dict) or 'conds' not in goal:
        raise EvaluationError('A goal is {conds: [...]} with at least one predicate')
    return all((eval_goal_cond(c, bind) for c in goal['conds']))

def robust_goal(goal, bind_fn, perturb=0.04, trials=4, rng_seed=12345) -> bool:
    """The Euclid-workbook anti-eyeball guard.

    `bind_fn(scale)` must return a name->2-vector map for the geometry at
    the given perturbation scale. The goal is called once at scale 0, then
    at `trials` random perturbations of magnitude `perturb`. If the goal
    holds at scale 0 but fails at any perturbation, the goal was satisfied
    by numerical coincidence and the check is rejected.

    This is intentionally simple: a *linear* perturbation is enough to
    catch the common failure (a point placed by eye, or a scalar that only
    happens to work at the default input). Nonlinear robustness (say, a
    solver that converges only for one seed) is out of scope.
    """
    rng = _np.random.RandomState(rng_seed)
    base = bind_fn(0.0)
    if not eval_goal(goal, base):
        return False
    for _ in range(trials):
        base = bind_fn(float(rng.uniform(-perturb, perturb)))
        if not eval_goal(goal, base):
            return False
    return True

def _f_check_goal(goal, bind=None):
    import json as _json
    if bind is None:
        bind = {}
    if isinstance(goal, str):
        try:
            goal = _json.loads(goal)
        except _json.JSONDecodeError as exc:
            raise EvaluationError(f'check(): the goal argument is not valid JSON ({exc.msg} at position {exc.pos}). It must be a JSON object, e.g. {{"conds": [["eqlen","A","B","C","D"]]}}') from None
    if not isinstance(goal, dict):
        raise EvaluationError("check(...) takes a JSON string or a dict with a 'conds' list; see the Help modal")
    return eval_goal(goal, bind)

def _f_check_fbd(fbd_spec, force_tol=0.001):
    """Check that an FBD's forces and moments sum to zero.

    `fbd_spec` is one of:
      * an FBDSpec, as produced by `FBD_1 : fbd({...})` and stored in the
        scope — the form a worksheet should use;
      * a JSON string, for a caller that has not yet named the diagram;
      * a dict, for a Python caller.

    Every force entry is {x, y, angle (deg), mag, var?}. Every moment entry
    is {x, y, angle (deg), mag, cw?, var?}. Magnitudes are taken from `var`
    when the worksheet defines one, else from `mag`.

    The check is a *residual*: sum(F) and sum(M about the centroid of the
    body's bounding box) must each be within `force_tol` of zero. This is a
    very weak equilibrium check — it does not verify that the *support*
    reactions are correct, only that the arrows you drew sum to zero. It is
    the FBD analogue of the Euclid workbook's "does the drawing survive a
    drag" test.
    """
    import json as _json
    if isinstance(fbd_spec, FBDSpec):
        fbd_spec = fbd_spec.spec
    elif isinstance(fbd_spec, str):
        try:
            fbd_spec = _json.loads(fbd_spec)
        except _json.JSONDecodeError as exc:
            raise EvaluationError(f'check_fbd(): the spec is not valid JSON ({exc.msg} at position {exc.pos})') from None
    if not isinstance(fbd_spec, dict):
        raise EvaluationError('check_fbd() takes an FBD name (from `FBD_1 : fbd({...})`), a JSON string, or a dict; got ' + type(fbd_spec).__name__)
    import math as _math
    forces = fbd_spec.get('forces') or []
    moments = fbd_spec.get('moments') or []
    bodies = fbd_spec.get('bodies') or []
    if bodies:
        xs = [b.get('x', 0.0) for b in bodies]
        ys = [b.get('y', 0.0) for b in bodies]
        cx = sum(xs) / len(xs)
        cy = sum(ys) / len(ys)
    else:
        cx = cy = 0.0
    fx = fy = 0.0
    for f in forces:
        mag = float(f.get('mag', 0.0) or 0.0)
        angle = _math.radians(float(f.get('angle', 0.0) or 0.0))
        fx += mag * _math.cos(angle)
        fy += mag * _math.sin(angle)
    mz = 0.0
    for f in forces:
        mag = float(f.get('mag', 0.0) or 0.0)
        angle = _math.radians(float(f.get('angle', 0.0) or 0.0))
        rx = float(f.get('x', 0.0)) - cx
        ry = float(f.get('y', 0.0)) - cy
        fxi = mag * _math.cos(angle)
        fyi = mag * _math.sin(angle)
        mz += rx * fyi - ry * fxi
    for m in moments:
        mag = float(m.get('mag', 0.0) or 0.0)
        mz += -mag if m.get('cw') else mag
    worst = max(abs(fx), abs(fy), abs(mz))
    return bool(worst <= force_tol)

def _base_scope() -> dict[str, Any]:
    scope = UNIT_SYMBOLS.copy() if hasattr(UNIT_SYMBOLS, 'copy') else dict(UNIT_SYMBOLS)
    scope.update(CONSTANTS)
    return scope

def _preprocess_matrix_syntax(expr: str) -> str:
    """Convert worksheet-style matrix sugar to SymPy-friendly Python."""
    if not expr:
        return expr
    expr = _re.sub('\\bI\\s*\\[\\s*\\]', 'eye(3)', expr)
    expr = _re.sub('\\bI\\s*\\[\\s*([^\\]]+?)\\s*\\]', 'eye(\\1)', expr)
    expr = _re.sub('\\b([A-Za-z_]\\w*)\\s*\\[\\s*\\]', '\\1', expr)
    return expr

def _preprocess_control_flow(expr: str) -> str:
    """Rewrite worksheet keywords (if/for/while/return) to safe function names.

    Python's AST rejects these as identifiers, so the parser would otherwise
    fail on `if(c, a, b)` before we ever see it. The substitution runs only
    outside string literals — a fluid name or plot title like `"if"` must not
    be rewritten.
    """
    if not expr:
        return expr
    parts = _re.split('("[^"]*")', expr)
    for i in range(0, len(parts), 2):
        parts[i] = _re.sub('\\b(if|for|while|return)\\s*\\(', '_\\1_(', parts[i])
    return ''.join(parts)

def _parse_expression(expr: str):
    return parse(mark_units(_preprocess_matrix_syntax(_preprocess_control_flow(expr))))

def _eval_index_value(v) -> int:
    if isinstance(v, pint.Quantity):
        return int(round(v.magnitude))
    return int(round(float(v)))

class _ReturnSignal(Exception):
    """Raised by return(expr) to unwind out of a function body."""

    def __init__(self, value):
        self.value = value
        super().__init__('return()')

def _as_float(v):
    """Coerce a Quantity or number to a bare float; reject units."""
    if isinstance(v, pint.Quantity):
        if not v.dimensionless:
            raise EvaluationError(f'Loop bounds must be dimensionless, got {v.units}')
        return float(v.magnitude)
    return float(v)

def _is_truthy(v) -> bool:
    """Truthiness for if(...) — bool stays bool, dimensionless Quantity unwraps,
    everything else is an error (never silently coerce a 5 m length into True)."""
    if isinstance(v, bool):
        return v
    if isinstance(v, pint.Quantity):
        if isinstance(v.magnitude, complex):
            raise EvaluationError('if() condition must be real; a complex value has no order')
        if v.dimensionless:
            return bool(float(v.magnitude))
        raise EvaluationError(f'if() condition must be boolean or dimensionless, got {v.units}')
    if isinstance(v, (int, float)):
        return bool(v)
    raise EvaluationError(f'if() condition must be boolean, got {type(v).__name__}')

def _stack_values(values: list) -> pint.Quantity | sp.MatrixBase:
    """Collapse a list of iteration results into one Quantity or Matrix.

    - All scalars → column vector Quantity (units taken from the first).
    - All vectors/matrices → stacked row-block (dimensionless unless tagged).
    Mixed scalar/vector or incompatible units → EvaluationError.
    """
    if not values:
        return ureg.Quantity(sp.zeros(0, 1))
    if all((isinstance(v, pint.Quantity) and (not _is_tagged(v)) for v in values)):
        first_u = values[0].units
        mags = []
        for v in values:
            try:
                mags.append(float(v.to(first_u).magnitude))
            except pint.DimensionalityError:
                raise EvaluationError(f'Loop body produced incompatible units: {v.units} vs {first_u}')
        return ureg.Quantity(sp.Matrix(mags), first_u)
    if all((isinstance(v, sp.MatrixBase) or _is_tagged(v) for v in values)):
        rows = []
        common_unit = None
        for v in values:
            if _is_tagged(v):
                m, u = (v.magnitude, v.units)
                if common_unit is None:
                    common_unit = u
                elif u != common_unit:
                    raise EvaluationError(f'Loop body produced matrices in {u} and {common_unit}')
            else:
                m = v
            if m.rows == 1:
                rows.append([m[0, j] for j in range(m.cols)])
            elif m.cols == 1:
                rows.append([m[i, 0] for i in range(m.rows)])
            else:
                raise EvaluationError('for(): nested 2D matrices are not supported; loop over rows individually')
        stacked = sp.Matrix(rows)
        return ureg.Quantity(stacked, common_unit) if common_unit else stacked
    raise EvaluationError(f'for(): body must produce consistent scalars or vectors; got {[type(v).__name__ for v in values]}')

def _bound_vars(tree: ast.AST) -> set[str]:
    """Loop variables that for/while bind locally — excluded from dependency sets."""
    bound: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            if n.func.id in ('_for_', '_while_') and n.args and isinstance(n.args[0], ast.Name):
                bound.add(n.args[0].id)
    return bound

def _to_matrix(M):
    if _is_tagged(M):
        raise EvaluationError('This function does not accept a unit-tagged matrix (e.g. A * N); divide by the unit first, e.g. A / N')
    if isinstance(M, sp.MatrixBase):
        return M
    if isinstance(M, (list, tuple)):
        return sp.Matrix(M)
    if isinstance(M, pint.Quantity) and M.dimensionless:
        return sp.Matrix([float(M.magnitude)])
    raise EvaluationError(f'Cannot convert {type(M).__name__} to matrix')

def _f_eye(n):
    return sp.eye(_eval_index_value(n))

def _f_zeros(m, n=None):
    m = _eval_index_value(m)
    return sp.zeros(m) if n is None else sp.zeros(m, _eval_index_value(n))

def _f_ones(m, n=None):
    m = _eval_index_value(m)
    return sp.ones(m) if n is None else sp.ones(m, _eval_index_value(n))

def _f_adj(M):
    m, u = _untag(M)
    m = _to_matrix(m)
    return _retag(m.adjugate(), _unit_pow(u, m.rows - 1))

def _f_det(M):
    m, u = _untag(M)
    m = _to_matrix(m)
    d = m.det()
    return _retag(d, _unit_pow(u, m.rows))

def _f_inv(M):
    m, u = _untag(M)
    m = _to_matrix(m)
    return _retag(m.inv(), _unit_pow(u, -1))

def _f_transpose(M):
    m, u = _untag(M)
    return _retag(_to_matrix(m).T, u)

def _f_trace(M):
    m, u = _untag(M)
    return _retag(_to_matrix(m).trace(), u)

def _f_rank(M):
    m, _ = _untag(M)
    return ureg.Quantity(float(_to_matrix(m).rank()))

def _as_col(m):
    return m.T if m.shape[0] == 1 else m

def _f_dot(a, b):
    (ma, ua), (mb, ub) = (_untag(a), _untag(b))
    u, v = (_as_col(_to_matrix(ma)), _as_col(_to_matrix(mb)))
    if u.shape[1] != 1 or v.shape[1] != 1 or u.shape[0] != v.shape[0]:
        raise EvaluationError(f'dot requires two vectors of the same length, got {u.shape[0]}x{u.shape[1]} and {v.shape[0]}x{v.shape[1]}')
    return _retag((u.T * v)[0, 0], _unit_mul(ua, ub))

def _f_cross(a, b):
    (ma, ua), (mb, ub) = (_untag(a), _untag(b))
    u, v = (_to_matrix(ma), _to_matrix(mb))
    if u.shape == (1, 3):
        u = u.T
    if v.shape == (1, 3):
        v = v.T
    if u.shape != (3, 1) or v.shape != (3, 1):
        raise EvaluationError(f'cross requires 3-vectors, got {u.shape} and {v.shape}')
    return _retag(sp.Matrix([u[1, 0] * v[2, 0] - u[2, 0] * v[1, 0], u[2, 0] * v[0, 0] - u[0, 0] * v[2, 0], u[0, 0] * v[1, 0] - u[1, 0] * v[0, 0]]), _unit_mul(ua, ub))

def _f_norm(a):
    m, u = _untag(a)
    v = _as_col(_to_matrix(m))
    return _retag(sp.sqrt(sum((sp.Abs(x) ** 2 for x in v))), u)

def _complex_mag(q, fname):
    """Reject a SymPy magnitude with a clear message instead of
    'cannot convert expression to float' from float(complex(expr))."""
    m = q.magnitude if isinstance(q, pint.Quantity) else q
    if isinstance(m, sp.Basic):
        raise EvaluationError(f'{fname}(): the operand is a symbolic expression ({m!r}); it must evaluate to a real or complex number')
    try:
        return complex(m)
    except TypeError:
        raise EvaluationError(f'{fname}(): cannot take the magnitude of {type(m).__name__}') from None

def _f_re(q):
    c = _complex_mag(q, 're')
    return ureg.Quantity(float(c.real), q.units if isinstance(q, pint.Quantity) else ureg.dimensionless)

def _f_im(q):
    c = _complex_mag(q, 'im')
    return ureg.Quantity(float(c.imag), q.units if isinstance(q, pint.Quantity) else ureg.dimensionless)

def _f_arg(q):
    c = _complex_mag(q, 'arg')
    return ureg.Quantity(float(np.angle(c)))

def _f_conj(q):
    if isinstance(q, pint.Quantity):
        c = complex(q.magnitude).conjugate()
        mag = float(c.real) if c.imag == 0 else c
        return ureg.Quantity(mag, q.units)
    c = complex(q).conjugate()
    return ureg.Quantity(float(c.real) if c.imag == 0 else c)
APPROVED_FUNCS.update({'re': _f_re, 'im': _f_im, 'arg': _f_arg, 'conj': _f_conj})
APPROVED_FUNCS.update({'eye': _f_eye, 'zeros': _f_zeros, 'ones': _f_ones, 'ADJ': _f_adj, 'adj': _f_adj, 'det': _f_det, 'inv': _f_inv, 'transpose': _f_transpose, 'trace': _f_trace, 'rank': _f_rank, 'dot': _f_dot, 'cross': _f_cross, 'norm': _f_norm})

def _stub_control_flow(*_a, **_k):
    raise EvaluationError('Internal: control-flow form reached regular dispatch')
APPROVED_FUNCS.update({'_if_': _stub_control_flow, '_for_': _stub_control_flow, '_while_': _stub_control_flow, '_return_': _stub_control_flow})

def _f_fbd(text):
    import json as _json
    if isinstance(text, FBDSpec):
        return text
    if isinstance(text, dict):
        return FBDSpec(text)
    if not isinstance(text, str):
        raise EvaluationError(f'fbd(...) takes a JSON object as text, got {type(text).__name__}')
    try:
        spec = _json.loads(text)
    except _json.JSONDecodeError as exc:
        raise EvaluationError(f'fbd(): the diagram is not valid JSON ({exc.msg} at position {exc.pos}). Click the line to open the visual editor, or fix the JSON by hand.') from None
    if not isinstance(spec, dict):
        raise EvaluationError('fbd(): the diagram must be a JSON object with keys "bodies", "forces", "moments", "supports", "dims"')
    return FBDSpec(spec)
APPROVED_FUNCS['fbd'] = _f_fbd
APPROVED_FUNCS.update(SOLVER_STUBS)
APPROVED_FUNCS.update(ODE_FUNCS)
APPROVED_FUNCS.update(APPROVED_ANALYSIS)
APPROVED_FUNCS['check'] = _f_check_goal
APPROVED_FUNCS['check_fbd'] = _f_check_fbd

def _f_fea_solve(payload_json: str) -> sp.Matrix:
    """Run solve_elasticity on a JSON string and return [x, displacement_mag].

    The payload is dimensionless; SI scaling is the caller's job. The first
    column is the node x-coordinate, the second column is the displacement
    magnitude. That order matches every other plot helper in the engine, so
    plot(fea_solve(...)) puts position on the horizontal axis and magnitude
    on the vertical axis without a transpose.
    """
    import json
    from .fea import solve_elasticity
    if not isinstance(payload_json, str):
        raise EvaluationError('fea_solve() expects a JSON string payload')
    try:
        payload = json.loads(payload_json)
    except json.JSONDecodeError as exc:
        raise EvaluationError(f'fea_solve(): invalid JSON ({exc.msg} at position {exc.pos})') from None
    result = solve_elasticity(payload)
    nodes = result.get('nodes') or []
    disp = result.get('displacement') or []
    rows = []
    for i, (ux, uy) in enumerate(disp):
        mag = math.hypot(float(ux), float(uy))
        x = float(nodes[i][0]) if i < len(nodes) else float(i)
        rows.append((x, mag))
    return sp.Matrix(rows) if rows else sp.zeros(0, 2)

def _f_conduction_solve(payload_json: str) -> sp.Matrix:
    """Run solve_conduction on a JSON string and return [x, temperature].

    The payload is dimensionless; SI scaling is the caller's job. The first
    column is the node x-coordinate, the second column is the temperature.
    That order matches every other plot helper in the engine, so
    plot(conduction_solve(...)) puts position on the horizontal axis and
    temperature on the vertical axis without a transpose.
    """
    import json
    from .fea import solve_conduction
    if not isinstance(payload_json, str):
        raise EvaluationError('conduction_solve() expects a JSON string payload')
    try:
        payload = json.loads(payload_json)
    except json.JSONDecodeError as exc:
        raise EvaluationError(f'conduction_solve(): invalid JSON ({exc.msg} at position {exc.pos})') from None
    result = solve_conduction(payload)
    nodes = result.get('nodes') or []
    temperature = result.get('temperature') or []
    rows = []
    for i, temp in enumerate(temperature):
        x = float(nodes[i][0]) if i < len(nodes) else float(i)
        rows.append((x, float(temp)))
    return sp.Matrix(rows) if rows else sp.zeros(0, 2)

def _fea_square_payload(kind: str, material: dict, dirichlet: dict, neumann: dict) -> str:
    """Build a fea_solve JSON payload for the 9-node / 8-triangle unit square.

    The mesh is the one every FEA test uses (MeshTri().refined(1) on the
    unit square). Node order and facet ids are fixed. Facet ids:
      1, 5     left   edge (x = 0)
      4, 8     right  edge (x = 1)
      0, 2     bottom edge (y = 0)
      3, 7     top    edge (y = 1)
    A facet id outside {0, 1, 2, 3, 4, 5, 7, 8} is not a boundary facet
    of this mesh and will raise, with the offending id in the message.
    """
    import json as _json
    nodes = [[0.0, 0.0], [1.0, 0.0], [0.0, 1.0], [1.0, 1.0], [0.5, 0.0], [0.0, 0.5], [0.5, 0.5], [1.0, 0.5], [0.5, 1.0]]
    elements = [[0, 4, 5], [1, 6, 7], [1, 4, 6], [2, 6, 8], [2, 5, 6], [3, 7, 8], [4, 5, 6], [6, 7, 8]]
    payload = {'kind': kind, 'mesh': {'nodes': nodes, 'elements': elements}, 'material': material, 'dirichlet': dirichlet, 'neumann': neumann}
    return _json.dumps(payload)

def _f_fea_tension(E=1000.0, nu=0.0, sigma=10.0):
    """Uniaxial tension on the unit square, right-edge traction sigma (x).

    Pin ux = 0 on the left edge (facets 1, 5), pin uy = 0 on the bottom
    edge (facets 0, 2). All other components are left free with null.
    Plane stress is assumed; pass plane='plane_strain' to change it.

    Returns the same [x, |u|] matrix that fea_solve returns, so
    plot(fea_tension()) plots the closed-form ramp u_x = (sigma/E) * x.
    """
    payload = _fea_square_payload('elasticity', {'E': float(E), 'nu': float(nu), 'plane': 'plane_stress'}, {'1': [0.0, None], '5': [0.0, None], '0': [None, 0.0], '2': [None, 0.0]}, {'4': [float(sigma), 0.0], '8': [float(sigma), 0.0]})
    return _f_fea_solve(payload)

def _f_conduction_ramp(k=1.0):
    """Steady conduction on the unit square, T = 0 left, T = 1 right.

    Left edge (facets 1, 5) is held at T = 0. Right edge (facets 4, 8)
    is held at T = 1. Top and bottom are insulated (no Neumann terms).

    Returns the same [x, T] matrix that conduction_solve returns, so
    plot(conduction_ramp()) plots the closed-form T(x) = x.
    """
    payload = _fea_square_payload('conduction', {'k': float(k)}, {'1': 0.0, '5': 0.0, '4': 1.0, '8': 1.0}, {})
    return _f_conduction_solve(payload)
APPROVED_FUNCS['fea_solve'] = _f_fea_solve
APPROVED_FUNCS['conduction_solve'] = _f_conduction_solve
APPROVED_FUNCS['fea_tension'] = _f_fea_tension
APPROVED_FUNCS['conduction_ramp'] = _f_conduction_ramp
register_selector_functions(['fit', 'fbd', 'check', 'check_fbd', 'fea_solve', 'conduction_solve'])
from .cfd_worksheet import register_cfd_functions
register_cfd_functions(APPROVED_FUNCS, register_selector_functions)
COOLPROP_FLUIDS = frozenset({'Water', 'R134a', 'R410A', 'R32', 'R22', 'R404A', 'R507A', 'R407C', 'Ammonia', 'CO2', 'Propane', 'Isobutane', 'n-Butane', 'Nitrogen', 'Air', 'Methane', 'Ethanol'})

def _coolprop_call(fn_name, func):
    """Run func(CoolProp.CoolProp), turning ImportError and CoolProp errors into EvaluationError."""
    try:
        import CoolProp.CoolProp as CP
    except ImportError:
        raise EvaluationError(f'{fn_name}: CoolProp is not installed (pip install CoolProp)') from None
    try:
        return func(CP)
    except EvaluationError:
        raise
    except Exception as exc:
        raise EvaluationError(f'{fn_name}: {exc}') from None

def _fluid(fluid: str) -> str:
    if not isinstance(fluid, str):
        raise EvaluationError(f'Fluid name must be a string literal, got {fluid!r}')
    if fluid not in COOLPROP_FLUIDS:
        raise EvaluationError(f"Unknown fluid {fluid!r}; supported: {', '.join(sorted(COOLPROP_FLUIDS))}")
    return fluid

def _cp_T(q) -> float:
    if isinstance(q, pint.Quantity):
        try:
            return float(q.to('kelvin').magnitude)
        except Exception:
            return float(q.magnitude)
    return float(q)

def _cp_P(q) -> float:
    if isinstance(q, pint.Quantity):
        try:
            return float(q.to('pascal').magnitude)
        except Exception:
            return float(q.magnitude)
    return float(q)

def _dimensionless(q) -> float:
    if isinstance(q, pint.Quantity):
        if not q.dimensionless:
            raise EvaluationError(f'Expected a dimensionless value, got {q.units}')
        return float(q.magnitude)
    return float(q)

def _props(prop_code, fluid, T, P, unit):
    """Shared body for the property selectors."""
    fluid = _fluid(fluid)
    return _coolprop_call(f'{prop_code}({fluid})', lambda CP: ureg.Quantity(float(CP.PropsSI(prop_code, 'T', _cp_T(T), 'P', _cp_P(P), fluid)), unit))

def _f_H(fluid, T, P):
    return _props('H', fluid, T, P, 'J/kg')

def _f_S(fluid, T, P):
    return _props('S', fluid, T, P, 'J/(kg*K)')

def _f_D(fluid, T, P):
    return _props('D', fluid, T, P, 'kg/m^3')

def _f_U(fluid, T, P):
    return _props('U', fluid, T, P, 'J/kg')

def _f_Cp(fluid, T, P):
    return _props('C', fluid, T, P, 'J/(kg*K)')

def _f_V_vis(fluid, T, P):
    return _props('V', fluid, T, P, 'Pa*s')

def _f_L_cond(fluid, T, P):
    return _props('L', fluid, T, P, 'W/(m*K)')

def _f_T_sat(fluid, P):
    fluid = _fluid(fluid)
    return _coolprop_call(f'cp_T_sat({fluid})', lambda CP: ureg.Quantity(float(CP.PropsSI('T', 'P', _cp_P(P), 'Q', 0, fluid)), 'kelvin'))

def _f_P_sat(fluid, T):
    fluid = _fluid(fluid)
    return _coolprop_call(f'cp_P_sat({fluid})', lambda CP: ureg.Quantity(float(CP.PropsSI('P', 'T', _cp_T(T), 'Q', 0, fluid)), 'pascal'))

def _f_eta_rankine(fluid, P_high, P_low, T_3, eta_t=0.9, eta_p=0.9):
    fluid = _fluid(fluid)

    def calc(CP):
        Ph, Pl = (_cp_P(P_high), _cp_P(P_low))
        T3 = _cp_T(T_3)
        et, ep = (_dimensionless(eta_t), _dimensionless(eta_p))
        h1 = CP.PropsSI('H', 'P', Pl, 'Q', 0, fluid)
        v1 = 1.0 / CP.PropsSI('D', 'P', Pl, 'Q', 0, fluid)
        h2 = h1 + v1 * (Ph - Pl) / ep
        h3 = CP.PropsSI('H', 'P', Ph, 'T', T3, fluid)
        s3 = CP.PropsSI('S', 'P', Ph, 'T', T3, fluid)
        s_f = CP.PropsSI('S', 'P', Pl, 'Q', 0, fluid)
        s_g = CP.PropsSI('S', 'P', Pl, 'Q', 1, fluid)
        if s_f <= s3 <= s_g:
            h_f = CP.PropsSI('H', 'P', Pl, 'Q', 0, fluid)
            h_g = CP.PropsSI('H', 'P', Pl, 'Q', 1, fluid)
            x = (s3 - s_f) / (s_g - s_f)
            h4s = h_f + x * (h_g - h_f)
        else:
            h4s = CP.PropsSI('H', 'P', Pl, 'S', s3, fluid)
        h4 = h3 - et * (h3 - h4s)
        w_net = h3 - h4 - (h2 - h1)
        q_in = h3 - h2
        if q_in <= 0:
            raise EvaluationError(f'cp_eta_rankine({fluid}): turbine-inlet temperature is below the compressor-outlet temperature; no heat addition')
        return ureg.Quantity(w_net / q_in)
    return _coolprop_call(f'cp_eta_rankine({fluid})', calc)

def _f_eta_brayton(P_ratio, T_3, T_1, eta_c=0.85, eta_t=0.9, gamma=1.4):
    """Air-standard Brayton, constant cp. No CoolProp needed."""
    rp = _dimensionless(P_ratio)
    T3, T1 = (_cp_T(T_3), _cp_T(T_1))
    g = _dimensionless(gamma)
    ec, et = (_dimensionless(eta_c), _dimensionless(eta_t))
    a = (g - 1) / g
    T2s = T1 * rp ** a
    T2 = T1 + (T2s - T1) / ec
    T4s = T3 / rp ** a
    T4 = T3 - et * (T3 - T4s)
    q_in = T3 - T2
    w_net = T3 - T4 - (T2 - T1)
    if q_in <= 0:
        raise EvaluationError('eta_brayton: turbine-inlet temperature is below the compressor-outlet temperature; no heat addition')
    return ureg.Quantity(w_net / q_in)

def _f_cop_vcr(fluid, T_evap, T_cond, eta_c=0.7):
    fluid = _fluid(fluid)

    def calc(CP):
        Te, Tc = (_cp_T(T_evap), _cp_T(T_cond))
        ec = _dimensionless(eta_c)
        Pc = CP.PropsSI('P', 'T', Tc, 'Q', 0, fluid)
        h1 = CP.PropsSI('H', 'T', Te, 'Q', 1, fluid)
        s1 = CP.PropsSI('S', 'T', Te, 'Q', 1, fluid)
        h2s = CP.PropsSI('H', 'P', Pc, 'S', s1, fluid)
        h2 = h1 + (h2s - h1) / ec
        h3 = CP.PropsSI('H', 'T', Tc, 'Q', 0, fluid)
        return ureg.Quantity((h1 - h3) / (h2 - h1))
    return _coolprop_call(f'cp_COP_vcr({fluid})', calc)
_COOLPROP_SELECTORS = {'cp_H': _f_H, 'cp_S': _f_S, 'cp_D': _f_D, 'cp_U': _f_U, 'cp_Cp': _f_Cp, 'cp_V_vis': _f_V_vis, 'cp_L_cond': _f_L_cond, 'cp_T_sat': _f_T_sat, 'cp_P_sat': _f_P_sat, 'cp_eta_rankine': _f_eta_rankine, 'cp_COP_vcr': _f_cop_vcr}
APPROVED_FUNCS.update(_COOLPROP_SELECTORS)
APPROVED_FUNCS['eta_brayton'] = _f_eta_brayton
register_selector_functions(_COOLPROP_SELECTORS.keys())

def _rename_calculus_calls(node: ast.AST) -> None:
    """Rewrite diff/integrate Call nodes to SymPy's Derivative/Integral for LaTeX.

    Operates on the AST, not text, so a string literal that happens to contain
    "diff(" is never touched. Only diff and integrate have unevaluated
    Derivative/Integral forms worth rendering on the LHS; expand, factor,
    solve, nsolve, and simplify are always shown as the computed result.
    """
    for n in ast.walk(node):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            if n.func.id == 'diff':
                n.func.id = 'Derivative'
            elif n.func.id == 'integrate':
                n.func.id = 'Integral'

def _calculus_unevaluated_latex(name, scope):
    """LaTeX for a diff/integrate result, e.g. int x^3 dx or d/dx x^2."""
    if not name or ('diff(' not in name and 'integrate(' not in name):
        return None
    try:
        tree = _parse_expression(name)
        formal_names = _inject_calculus_vars(tree.body)
        _rename_calculus_calls(tree.body)
        body_str = ast.unparse(tree.body)
        local = {}
        local['Integral'] = sp.Integral
        local['Derivative'] = sp.Derivative
        local['sin'] = sp.sin
        local['cos'] = sp.cos
        local['tan'] = sp.tan
        local['exp'] = sp.exp
        local['log'] = sp.log
        local['sqrt'] = sp.sqrt
        for s in ('E', 'I', 'N', 'O', 'Q', 'S'):
            local[s] = sp.Symbol(s)
        for fn in formal_names:
            local[fn] = sp.Symbol(fn)
        for var_name, val in scope.items():
            if var_name in formal_names:
                continue
            if isinstance(val, pint.Quantity) and (not _is_tagged(val)):
                if val.dimensionless:
                    pat = '\\b' + var_name + '\\b'
                    body_str = _re.sub(pat, str(val.magnitude), body_str)
            elif isinstance(val, (int, float)):
                pat = '\\b' + var_name + '\\b'
                body_str = _re.sub(pat, str(val), body_str)
        return sp.latex(parse_expr(body_str, local_dict=local))
    except Exception:
        return None

def _canonical_block(b: Block) -> Block:
    """A copy of `b` with Greek letters replaced by ASCII names (see parser.canonicalise_greek).

    Unit definitions are left alone: their names are unit symbols, not variables.
    """
    if b.type == 'unitdef':
        return b
    fields: dict[str, Any] = {'name': canonicalise_greek(b.name) if b.name else b.name, 'expr': canonicalise_greek(b.expr) if b.expr else b.expr, 'params': [canonicalise_greek(p) for p in b.params], 'constraints': [canonicalise_greek(c) for c in b.constraints]}
    if all((fields[k] == getattr(b, k) for k in fields)):
        return b
    return replace(b, **fields)

def evaluate_worksheet(blocks: Iterable[Block], profile: str='engineering-metric') -> tuple[dict[str, BlockResult], dict[str, Any]]:
    blocks = [_canonical_block(b) for b in blocks]
    per_block: dict[str, BlockResult] = {}
    unitdef_blocks = [b for b in blocks if b.type == 'unitdef']
    blocks = [b for b in blocks if b.type != 'unitdef']
    for b in unitdef_blocks:
        try:
            register_custom_unit(b.name or '', b.expr or '')
            per_block[b.id] = BlockResult.ok(value=b.name, display={'latex': f'\\mathrm{{{b.name}}}', 'display': b.name or ''})
        except Exception as exc:
            per_block[b.id] = BlockResult.err(EvaluationError(str(exc)))
    blocks, absorbed, group_errors = group_solve_blocks(blocks, _parse_expression)
    per_block.update({bid: BlockResult.err(exc) for bid, exc in group_errors.items()})
    for bid in absorbed:
        per_block[bid] = BlockResult.ok(display={'latex': '', 'display': ''})
    scope = _base_scope()
    resolvable = [b for b in blocks if b.type in ('variable', 'template', 'function', 'solve')]
    seen: dict[str, str] = {}
    for v in resolvable:
        if v.type not in ('variable', 'function', 'solve'):
            continue
        if not v.name:
            per_block[v.id] = BlockResult.err(EvaluationError(f'{v.type.capitalize()} block missing name'))
            continue
        key = v.name.strip()
        if key in seen:
            per_block[v.id] = BlockResult.err(EvaluationError(f'Duplicate name: {key}'))
        else:
            seen[key] = v.id
    minerr = [v for v in resolvable if v.type == 'solve' and v.name and ((solver_call(v.expr, _parse_expression) or ('', None))[0] == 'minerr')]
    err_owner = minerr[-1].id if minerr and 'ERR' not in seen else None
    user_names = frozenset(seen) | {f'{v.name.strip()}_ERR' for v in minerr} | ({'ERR'} if err_owner else set()) # type: ignore[union-attr]
    for n in user_names:
        scope.pop(n, None)
    pending = [b for b in resolvable if b.id not in per_block]
    failed_names: set[str] = set()
    max_rounds = len(pending) + 1
    for _ in range(max_rounds):
        if not pending:
            break
        next_pending: list[Block] = []
        for b in pending:
            if b.type == 'template':
                per_block, scope, resolved = _try_resolve_template(b, scope, per_block, profile=profile)
            elif b.type == 'function':
                per_block, scope, resolved = _try_resolve_function(b, scope, per_block, failed_names, user_names)
            elif b.type == 'solve':
                per_block, scope, resolved = _try_resolve_solve(b, scope, per_block, failed_names, user_names, err_owner, profile=profile)
            else:
                per_block, scope, resolved = _try_resolve_variable(b, scope, per_block, failed_names, user_names, profile=profile)
            if not resolved:
                next_pending.append(b)
        if len(next_pending) == len(pending):
            break
        pending = next_pending
    changed = True
    while changed:
        changed = False
        for p in pending:
            pname = p.name.strip() if p.name else ''
            if pname and pname not in failed_names and _waits_on(p, user_names) & failed_names:
                failed_names.add(pname)
                changed = True
    pending_functions = {p.name.strip() for p in pending if p.type == 'function' and p.name}
    for v in pending:
        if v.type == 'solve':
            try:
                missing = _solve_missing_names(v, scope, user_names)
            except Exception:
                missing = []
            bad = [m for m in missing if m in failed_names]
            if bad:
                msg = f"Depends on failed variable(s): {', '.join(bad)}"
            elif missing:
                msg = f"Unresolved reference(s): {', '.join(missing)}"
            else:
                msg = 'Solve block could not be resolved'
            per_block[v.id] = BlockResult.err(EvaluationError(msg))
            continue
        if v.type == 'function':
            try:
                free = collect_names(_parse_expression(v.expr or ''))
            except Exception:
                free = set()
            missing = sorted((n for n in free if n not in (v.params or []) and n not in scope and (n not in UNIT_SYMBOLS or n in user_names) and (n not in APPROVED_FUNCS or n in user_names)))
            failed = [n for n in missing if n in failed_names]
            if failed:
                msg = f"Depends on failed variable(s): {', '.join(failed)}"
            elif missing:
                msg = f"Undefined name(s) in the function body: {', '.join(missing)}"
            else:
                msg = 'Function block could not be resolved'
            per_block[v.id] = BlockResult.err(EvaluationError(msg))
            continue
        if v.type != 'variable':
            per_block[v.id] = BlockResult.err(EvaluationError(f'{v.type.capitalize()} block could not be resolved'))
            continue
        name = v.name.strip() if v.name else ''
        deps: set[str] = set()
        try:
            tree = _parse_expression(v.expr or '')
            deps = {d for d in collect_names(tree) if d not in UNIT_SYMBOLS and d not in CONSTANTS or d in user_names}
        except Exception:
            pass
        bad = deps & failed_names # type: ignore[assignment]
        if bad:
            per_block[v.id] = BlockResult.err(EvaluationError(f"Depends on failed variable(s): {', '.join(sorted(bad))}"))
        elif deps & pending_functions:
            per_block[v.id] = BlockResult.err(EvaluationError(f"Depends on function(s) that could not be resolved: {', '.join(sorted(deps & pending_functions))}"))
        elif _undefined_names(deps, scope, seen):
            per_block[v.id] = BlockResult.err(EvaluationError(f"Undefined name(s): {', '.join(_undefined_names(deps, scope, seen))}"))
        elif deps & set(seen):
            per_block[v.id] = BlockResult.err(CycleError(f"Circular dependency involving: {', '.join(sorted(deps & set(seen)))}"))
        else:
            per_block[v.id] = BlockResult.err(EvaluationError(f'Unresolved reference for {name}'))
    for b in blocks:
        if b.type != 'result':
            continue
        name = b.name.strip() if b.name else ''
        if not name:
            per_block[b.id] = BlockResult.err(EvaluationError('Result block missing name'))
            continue
        if name in scope:
            q = scope[name]
        else:
            try:
                tree = _parse_expression(name)
                q = _eval_node(tree, scope)
            except Exception as exc:
                per_block[b.id] = BlockResult.err(exc)
                continue
        if isinstance(q, NativeFunction):
            per_block[b.id] = BlockResult.ok(value=q, display=q.display())
        elif isinstance(q, sp.MatrixBase):
            per_block[b.id] = BlockResult.ok(value=q, display=format_quantity(q))
        elif isinstance(q, sp.Expr):
            substitutions = {}
            for sym in q.free_symbols:
                sym_name = str(sym)
                if sym_name in scope and isinstance(scope[sym_name], pint.Quantity):
                    substitutions[sym] = scope[sym_name].magnitude
                elif sym_name in scope and isinstance(scope[sym_name], (int, float)):
                    substitutions[sym] = scope[sym_name]
            try:
                evaluated = q.subs(substitutions)
                name_latex = _calculus_unevaluated_latex(name, scope)
                if evaluated.is_number:
                    val = float(evaluated)
                    display = {'latex': sp.latex(evaluated), 'display': str(val)}
                    if name_latex:
                        display['name_latex'] = name_latex
                    per_block[b.id] = BlockResult.ok(value=val, display=display)
                else:
                    display = {'latex': sp.latex(q), 'display': str(q)}
                    if name_latex:
                        display['name_latex'] = name_latex
                    per_block[b.id] = BlockResult.ok(value=str(q), display=display)
            except Exception as e:
                per_block[b.id] = BlockResult.err(EvaluationError(f'Cannot evaluate symbolic expression: {e}'))
        elif isinstance(q, pint.Quantity):
            preferred = b.unit or b.display_unit
            display = format_quantity(q, preferred, profile=profile, role=b.quantity_role)
            per_block[b.id] = BlockResult.ok(value=q, display=display)
        else:
            per_block[b.id] = BlockResult.ok(value=str(q), display={'latex': str(q), 'display': str(q)})
    for b in blocks:
        if b.type != 'check':
            continue
        if not b.expr:
            per_block[b.id] = BlockResult.err(EvaluationError('Check block missing expression'))
            continue
        try:
            tree = _parse_expression(b.expr)
            result = _eval_node(tree, scope)
            if not isinstance(result, bool):
                raise EvaluationError('Check expression must produce a boolean')
            lhs = rhs = op = None
            if isinstance(tree.body, ast.Compare) and len(tree.body.ops) == 1:
                try:
                    lhs = _eval_node(tree.body.left, scope)
                    rhs = _eval_node(tree.body.comparators[0], scope)
                    op = _op_symbol(tree.body.ops[0])
                except Exception:
                    pass

            def _fmt(v):
                if isinstance(v, sp.MatrixBase):
                    return {'latex': sp.latex(v), 'display': str(v)}
                if isinstance(v, pint.Quantity):
                    return format_quantity(v, profile=profile)
                return None
            if b.criterion:
                status = 'requirement_satisfied' if result else 'review_required'
            else:
                status = 'within_tolerance' if result else 'review_required'
            per_block[b.id] = BlockResult.check_ok(pass_=result, lhs=_fmt(lhs), rhs=_fmt(rhs), op=op, check_status=status)
        except Exception as exc:
            per_block[b.id] = BlockResult.err(exc)
    return (per_block, scope)

def _try_resolve_function(b: Block, scope, per_block, failed_names: set, user_names=frozenset()):
    name = b.name.strip() if b.name else ''
    params = b.params or []
    if not b.expr:
        per_block[b.id] = BlockResult.err(EvaluationError('Function block missing expression'))
        failed_names.add(name)
        return (per_block, scope, True)
    try:
        tree = _parse_expression(b.expr)
    except ParseError as exc:
        per_block[b.id] = BlockResult.err(exc)
        failed_names.add(name)
        return (per_block, scope, True)
    free_names = collect_names(tree)
    known_funcs = set(APPROVED_FUNCS.keys())
    unknown_vars = {v for v in free_names if v not in params and v not in scope and (v not in UNIT_SYMBOLS or v in user_names) and (v not in known_funcs or v in user_names)}
    if unknown_vars:
        return (per_block, scope, False)
    scope[name] = UserFunction(name, params, tree.body, b.expr, scope)
    latex = f"{name}({', '.join(params)}) = {b.expr}"
    per_block[b.id] = BlockResult.ok(display={'latex': latex}, deps=sorted(list(free_names)))
    return (per_block, scope, True)

def _undefined_names(deps, scope, defined) -> list[str]:
    """Names in `deps` that no worksheet block defines and that are neither a
    built-in function, unit nor constant."""
    return sorted((d for d in deps if d not in defined and d not in scope and (d not in APPROVED_FUNCS) and (d not in UNIT_SYMBOLS) and (d not in CONSTANTS)))

def _waits_on(v: Block, user_names) -> set[str]:
    """Names a still-pending block is waiting for (used to trace failures to their root)."""
    try:
        if v.type == 'solve':
            names: set[str] = set()
            for src in [v.expr or '', *v.constraints]:
                names |= collect_names(_parse_expression(src))
        else:
            names = collect_names(_parse_expression(v.expr or ''))
            if v.type == 'function':
                names -= set(v.params or [])
    except Exception:
        return set()
    return {d for d in names if d not in UNIT_SYMBOLS and d not in CONSTANTS or d in user_names}

def _called_names(tree: ast.AST) -> set[str]:
    """Names used in call position, e.g. f in f(2)."""
    return {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}

def _calls_numeric_only(tree: ast.AST, user_names=frozenset()) -> bool:
    """True for expressions that call an ODE solver or a data-analysis function
    (fit, fft, smooth, ...): a symbolic fallback would be meaningless, and for an
    undefined argument it would turn a clear "unresolved" into a confusing SymPy
    error. A user-defined function of the same name still wins."""
    numeric = (set(ODE_FUNCS) | set(APPROVED_ANALYSIS)) - set(user_names)
    return any((isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and (n.func.id in numeric) for n in ast.walk(tree)))

def _try_resolve_variable(v, scope, per_block, failed_names, user_names=frozenset(), *, profile='engineering-metric'):
    name = v.name.strip() if v.name else ''
    if not v.expr:
        per_block[v.id] = BlockResult.err(EvaluationError('Variable block missing expression'))
        failed_names.add(name)
        return (per_block, scope, True)
    try:
        tree = _parse_expression(v.expr)
    except ParseError as exc:
        per_block[v.id] = BlockResult.err(exc)
        failed_names.add(name)
        return (per_block, scope, True)
    try:
        deps = collect_variable_refs(tree)
    except Exception as exc:
        per_block[v.id] = BlockResult.err(exc)
        failed_names.add(name)
        return (per_block, scope, True)
    deps -= _bound_vars(tree)
    unresolved = {d for d in deps if d not in scope and (d not in UNIT_SYMBOLS or d in user_names) and (d not in APPROVED_FUNCS or d in user_names)}
    pending_calls = {c for c in _called_names(tree) if c in user_names and c not in scope}
    if unresolved & user_names or pending_calls:
        return (per_block, scope, False)
    is_sympy = bool(_called_names(tree) & (_CALCULUS_FUNCS | {'iterate'}))
    if (unresolved or is_sympy) and (not _calls_numeric_only(tree, user_names)):
        try:
            formal_names = _inject_calculus_vars(tree.body)
            if formal_names:
                sym_expr = _parse_calculus_expr(tree.body, scope, formal_names)
                scope[name] = sym_expr
                per_block[v.id] = BlockResult.ok(value=str(sym_expr), display={'latex': sp.latex(sym_expr)}, deps=[])
                return (per_block, scope, True)
            import re
            from sympy.parsing.sympy_parser import parse_expr
            expr_str = _preprocess_matrix_syntax(v.expr).replace('^', '**')
            for fname, func in scope.items():
                if isinstance(func, UserFunction):
                    pattern = re.compile('\\b' + fname + '\\((.*?)\\)')

                    def repl(match):
                        arg_str = match.group(1)
                        res = func.raw_str.replace('^', '**')
                        params = func.params
                        args = [a.strip() for a in arg_str.split(',')]
                        for p, a in zip(params, args):
                            res = re.sub('\\b' + p + '\\b', f'({a})', res)
                        return f'({res})'
                    expr_str = pattern.sub(repl, expr_str)
            for var_name, val in scope.items():
                if isinstance(val, pint.Quantity) and (not _is_tagged(val)):
                    expr_str = re.sub('\\b' + var_name + '\\b', str(val.magnitude), expr_str)
                elif isinstance(val, (int, float)):
                    expr_str = re.sub('\\b' + var_name + '\\b', str(val), expr_str)
            local_dict = {'diff': sp.diff, 'integrate': sp.integrate, 'limit': sp.limit, 'simplify': sp.simplify, 'expand': sp.expand, 'factor': sp.factor, 'solve': sp.solve, 'nsolve': sp.nsolve, 'iterate': _f_iterate, 'log10': lambda x: sp.log(x, 10), 'sin': sp.sin, 'cos': sp.cos, 'tan': sp.tan, 'exp': sp.exp, 'log': sp.log, 'sqrt': sp.sqrt, 'eye': sp.eye, 'zeros': sp.zeros, 'ones': sp.ones, 'det': lambda m: m.det(), 'inv': lambda m: m.inv(), 'transpose': lambda m: m.T, 'trace': lambda m: m.trace(), 'rank': lambda m: m.rank(), 'dot': lambda u, v: u.dot(v), 'cross': lambda u, v: u.cross(v), 'norm': lambda v: v.norm()}
            for _s in ['E', 'I', 'N', 'O', 'Q', 'S']:
                local_dict[_s] = sp.Symbol(_s)
            for _n, _v in scope.items():
                if isinstance(_v, sp.MatrixBase):
                    local_dict[_n] = _v
                elif _is_tagged(_v) and re.search('\\b' + re.escape(_n) + '\\b', expr_str):
                    raise EvaluationError(f"Unit-tagged matrix '{_n}' cannot be used in a symbolic expression (its units would be dropped); divide by its unit first")
            sym_expr = parse_expr(expr_str, local_dict=local_dict)
            scope[name] = sym_expr
            per_block[v.id] = BlockResult.ok(value=str(sym_expr), display={'latex': sp.latex(sym_expr)}, deps=[])
            return (per_block, scope, True)
        except Exception as exc:
            per_block[v.id] = BlockResult.err(EvaluationError(f'Symbolic error: {exc}'))
            failed_names.add(name)
            return (per_block, scope, True)
    if unresolved:
        return (per_block, scope, False)
    try:
        value = _norm_q(_eval_node(tree, scope))
        if isinstance(value, bool):
            raise EvaluationError('Variable expression produced a boolean')
        if v.unit:
            base = value if isinstance(value, pint.Quantity) else ureg.Quantity(value)
            value = _norm_q(apply_unit(base, v.unit))
        if isinstance(value, FBDSpec):
            pass
        elif isinstance(value, sp.MatrixBase) or _is_tagged(value):
            raw = value.magnitude if _is_tagged(value) else value
            if isinstance(raw, (sp.MatPow, sp.MatAdd, sp.MatMul, sp.MatrixExpr)):
                raise EvaluationError('Matrix expression is unevaluated (fractional matrix powers and symbolic matrix expressions are not numeric results). Use a positive integer exponent.')
            _require_finite_matrix(raw)
        else:
            if not isinstance(value, pint.Quantity):
                value = ureg.Quantity(value)
            mag = value.magnitude
            if isinstance(mag, sp.Basic) and (not isinstance(mag, sp.MatrixBase)):
                raise EvaluationError(f'Variable evaluated to a symbolic magnitude ({type(mag).__name__}: {mag!r}); the expression produced a SymPy value where a number was expected')
            if isinstance(mag, complex):
                if not (math.isfinite(mag.real) and math.isfinite(mag.imag)):
                    raise EvaluationError(f'Non-finite result: {value}')
            elif not math.isfinite(float(mag)):
                raise EvaluationError(f'Non-finite result: {value}')
    except _ReturnSignal:
        per_block[v.id] = BlockResult.err(EvaluationError('return() can only be used inside a function body'))
        failed_names.add(name)
        return (per_block, scope, True)
    except Exception as exc:
        per_block[v.id] = BlockResult.err(exc)
        failed_names.add(name)
        return (per_block, scope, True)
    if isinstance(value, FBDSpec):
        value.name = name
        n_objects = sum((len(value.spec.get(k, []) or []) for k in ('bodies', 'forces', 'moments', 'supports', 'dims')))
        scope[name] = value
        per_block[v.id] = BlockResult.ok(value=value, display={'latex': f'\\text{{\\{name} (free-body diagram, {n_objects} object(s))}}', 'display': f'{name} (free-body diagram, {n_objects} object(s))'}, deps=sorted(deps))
        return (per_block, scope, True)
    scope[name] = value
    preferred = v.display_unit or v.unit
    per_block[v.id] = BlockResult.ok(value=value, display=format_quantity(value, preferred, profile=profile, role=v.quantity_role), deps=sorted(deps))
    return (per_block, scope, True)

def _solve_missing_names(b: Block, scope, user_names=frozenset()) -> list[str]:
    """Names a solve block needs that are not defined yet (the unknowns' guesses included)."""
    need: set[str] = set()
    sources = [('Solver call', b.expr or '')] + [(f'Constraint {k}', c) for k, c in enumerate(b.constraints, 1)]
    call = solver_call(b.expr, _parse_expression)
    own: set[str] = set()
    if call and call[0] in ('odesolve', 'stiffsolve'):
        if call[1].args and isinstance(call[1].args[0], ast.Name):
            own.add(call[1].args[0].id)
        own.add(b.name.strip() if b.name else '')
    for label, src in sources:
        try:
            tree = _parse_expression(src)
            need |= collect_variable_refs(tree) - own
            tree = _parse_expression(src)
            refs = collect_variable_refs(tree) - _bound_vars(tree) - own
            need |= refs
            need |= {c for c in _called_names(tree) if c in user_names and c not in own}
            need |= {c for c in _called_names(tree) if c in user_names and c not in own}
        except Exception as exc:
            raise EvaluationError(f'{label} ({src}): {exc}') from None
    return sorted((n for n in need if n not in scope and (n not in APPROVED_FUNCS or n in user_names)))

def _try_resolve_solve(b, scope, per_block, failed_names, user_names=frozenset(), err_owner=None, *, profile='engineering-metric'):
    name = b.name.strip() if b.name else ''
    try:
        missing = _solve_missing_names(b, scope, user_names)
    except Exception as exc:
        per_block[b.id] = BlockResult.err(exc)
        failed_names.add(name)
        return (per_block, scope, True)
    if missing:
        return (per_block, scope, False)
    try:
        value, extras = resolve_solve(b, scope, _eval_node, _parse_expression, frozenset(APPROVED_FUNCS))
    except Exception as exc:
        per_block[b.id] = BlockResult.err(exc)
        failed_names.add(name)
        if (solver_call(b.expr, _parse_expression) or ('', None))[0] == 'minerr':
            failed_names.add(f'{name}_ERR')
            if b.id == err_owner:
                failed_names.add('ERR')
        return (per_block, scope, True)
    scope[name] = value
    for key, extra in extras.items():
        scope[f'{name}_{key}'] = extra
        if b.id == err_owner:
            scope[key] = extra
    display = value.display() if isinstance(value, NativeFunction) else format_quantity(value, profile=profile)
    per_block[b.id] = BlockResult.ok(value=value, display=display, deps=[])
    return (per_block, scope, True)

def _try_resolve_template(b, scope, per_block, *, profile='engineering-metric'):
    registry = _get_template_registry()
    try:
        from ..templates.registry import get_template
        tpl = get_template(registry, b.template_id or '')
    except (KeyError, ValueError) as exc:
        per_block[b.id] = BlockResult.err(EvaluationError(str(exc)))
        return (per_block, scope, True)
    kwargs: dict[str, Any] = {}
    for name, raw in (b.template_inputs or {}).items():
        if isinstance(raw, pint.Quantity):
            kwargs[name] = raw
            continue
        raw_str = str(raw).strip() if raw is not None else ''
        if not raw_str:
            per_block[b.id] = BlockResult.err(EvaluationError(f'Template input {name!r} is empty'))
            return (per_block, scope, True)
        if raw_str in scope and isinstance(scope[raw_str], pint.Quantity):
            kwargs[name] = scope[raw_str]
            continue
        try:
            kwargs[name] = ureg(raw_str)
            continue
        except Exception:
            pass
        try:
            kwargs[name] = ureg.Quantity(float(raw_str))
            continue
        except Exception:
            per_block[b.id] = BlockResult.err(EvaluationError(f'Template input {name!r} cannot be parsed: {raw_str!r}'))
            return (per_block, scope, True)
    try:
        outputs = tpl.compute(**kwargs)
    except Exception as exc:
        per_block[b.id] = BlockResult.err(EvaluationError(f'Template {tpl.id} compute() raised: {exc}'))
        return (per_block, scope, True)
    display: dict[str, Any] = {}
    for out_name, q in outputs.items():
        if not isinstance(q, pint.Quantity):
            per_block[b.id] = BlockResult.err(EvaluationError(f'Template output {out_name!r} is not a pint.Quantity'))
            return (per_block, scope, True)
        scope[out_name] = q
        display[out_name] = format_quantity(q, profile=profile)
    per_block[b.id] = BlockResult.ok(display=display, deps=sorted(kwargs.keys()))
    return (per_block, scope, True)

def _op_symbol(op: ast.cmpop) -> str:
    if isinstance(op, ast.Lt):
        return '<'
    if isinstance(op, ast.LtE):
        return '<='
    if isinstance(op, ast.Gt):
        return '>'
    if isinstance(op, ast.GtE):
        return '>='
    if isinstance(op, ast.Eq):
        return '=='
    if isinstance(op, ast.NotEq):
        return '!='
    return '?'
