"""Solve blocks: Given / constraints / Find, Minerr, Minimize, Maximize.

Worksheet syntax -- one block per line, constraints use ==, <, <=, >, >=:

    x : 1                       guesses are ordinary variables, defined anywhere
    y : 1                       (the unit of a guess is the unit of its answer)
    Given
    x^2 + y^2 == 4
    x - y == 0
    sol : find(x, y)            find | minerr | minimize | maximize

    f(x, y) : x^2 + y^2
    Given
    x + y == 1
    m : minimize(f, x, y)       returns the minimiser, not the minimum

How it works
------------
The frontend tags the lines between ``Given`` and the solver call as
``constraint`` blocks. ``group_solve_blocks`` collapses ``given`` + constraints +
the solver call into ONE ``solve`` block, which the evaluator resolves in the same
dependency rounds as variables (so sheet order does not matter).

Residuals are computed by evaluating each constraint's AST with the unknowns
rebound in a copy of the scope. That is the engine's own evaluator, so units,
user functions and matrices keep working inside constraints.

Numerical contract (documented in CHANGES.md and the in-app help)
-----------------------------------------------------------------
* find       a root is accepted when every constraint is satisfied to
             ``FTOL * max(1, |lhs|, |rhs|)`` with FTOL = 1e-8 (the scale is taken in
             the constraint's own unit). Otherwise the block reports an error.
* minerr     least-squares on the equality residuals (inequalities enter as a hinge
             penalty); it never fails because the residual is non-zero. ``ERR`` holds the
             root-sum-square residual (each residual in its own constraint's unit) of the
             LAST minerr block in the sheet; ``<name>_ERR`` holds it for each block.
* minimize / maximize
             SciPy SLSQP with ``ftol = 1e-12``. Expect about six correct digits, not
             machine precision: the Rosenbrock minimum comes back as 0.99999, not 1.
* ``<`` and ``<=`` are treated alike (closed constraints), as are ``>`` and ``>=``.
* Several unknowns are returned as one vector, so they must share one unit (or be
  dimensionless). Mixed units are refused with an explanation.
* The unit of an objective is ignored; only its magnitude is optimised.

SciPy is imported lazily so the rest of the application starts without it.
"""
from __future__ import annotations

import ast
import math
from dataclasses import dataclass
from typing import Any, Callable, Optional

import numpy as np
import pint
import sympy as sp

from .blocks import Block
from .errors import DimensionalError, EvaluationError
from .odesolve import ODE_KINDS, resolve_odesolve
from .units import ureg

SOLVER_NAMES = ("find", "minerr", "minimize", "maximize", "odesolve", "stiffsolve")

FTOL = 1e-8          # find: relative constraint tolerance
SLSQP_FTOL = 1e-12   # minimize / maximize: solver's own convergence tolerance
MAX_ITER = 500       # SLSQP iteration cap


def _scipy_optimize():
    try:
        import scipy.optimize as so
    except ImportError:
        raise EvaluationError("Solve blocks need SciPy (pip install scipy)") from None
    return so


# -----------------------------------------------------------------------------
# find(...) used outside a Given block
# -----------------------------------------------------------------------------
def _stub(kind: str) -> Callable[..., Any]:
    def _outside_given(*_args, **_kwargs):
        raise EvaluationError(
            f"{kind}() must follow a Given block: put 'Given' and your constraints "
            f"on the lines above it, then  sol : {kind}(...)")
    return _outside_given


SOLVER_STUBS: dict[str, Callable[..., Any]] = {}
for _name in SOLVER_NAMES:
    SOLVER_STUBS[_name] = _stub(_name)
    SOLVER_STUBS[_name.capitalize()] = _stub(_name)


# -----------------------------------------------------------------------------
# Grouping
# -----------------------------------------------------------------------------
def solver_call(expr: Optional[str], parse_fn) -> Optional[tuple[str, ast.Call]]:
    """(kind, Call node) when `expr` is a top-level find/minerr/minimize/maximize call."""
    if not expr:
        return None
    try:
        node = parse_fn(expr).body
    except Exception:
        return None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
            and node.func.id.lower() in SOLVER_NAMES:
        return node.func.id.lower(), node
    return None


def group_solve_blocks(blocks: list[Block], parse_fn):
    """Collapse  given / constraint* / <name> : solver(...)  into one ``solve`` block.

    Returns (blocks_out, absorbed_ids, errors) where ``absorbed_ids`` are the given and
    constraint blocks consumed by a solve block, and ``errors`` maps a block id to the
    exception to report on it.
    """
    out: list[Block] = []
    absorbed: list[str] = []
    errors: dict[str, Exception] = {}
    i = 0
    while i < len(blocks):
        b = blocks[i]
        if b.type == "constraint":
            errors[b.id] = EvaluationError("Constraint outside a Given block: put 'Given' on a line above it")
            i += 1
            continue
        if b.type != "given":
            out.append(b)
            i += 1
            continue

        j, constraints = i + 1, []
        while j < len(blocks) and blocks[j].type == "constraint":
            constraints.append(blocks[j])
            j += 1
        target = blocks[j] if j < len(blocks) else None
        if target is None or target.type != "variable" or solver_call(target.expr, parse_fn) is None:
            msg = ("Given must be followed by constraint lines and then "
                   "find, minerr, minimize or maximize (e.g.  sol : find(x))")
            errors[b.id] = EvaluationError(msg)
            for c in constraints:
                errors[c.id] = EvaluationError(msg)
            i = j                      # the block at j is processed normally
            continue

        absorbed.append(b.id)
        absorbed.extend(c.id for c in constraints)
        out.append(Block(id=target.id, type="solve", name=target.name, expr=target.expr,
                         constraints=[c.expr for c in constraints]))  # type: ignore[misc]
        i = j + 1
    return out, absorbed, errors


# -----------------------------------------------------------------------------
# Unknowns and residuals
# -----------------------------------------------------------------------------
@dataclass
class _Unknown:
    name: str
    shape: Optional[tuple[int, int]]     # None for a scalar unknown
    unit: pint.Unit                      # ureg.dimensionless for plain values
    size: int


def _unknown_from_guess(name: str, guess: Any) -> tuple[_Unknown, list[float]]:
    try:
        if isinstance(guess, pint.Quantity) and isinstance(guess.magnitude, sp.MatrixBase):
            m = guess.magnitude
            return _Unknown(name, m.shape, guess.units, m.rows * m.cols), [float(v) for v in m]
        if isinstance(guess, sp.MatrixBase):
            return _Unknown(name, guess.shape, ureg.dimensionless, guess.rows * guess.cols), \
                [float(v) for v in guess]
        if isinstance(guess, pint.Quantity):
            return _Unknown(name, None, guess.units, 1), [float(guess.magnitude)]
    except TypeError:
        pass
    found = "nothing" if guess is None else type(guess).__name__
    raise EvaluationError(
        f"Unknown '{name}' needs a numeric guess defined as a variable, e.g.  {name} : 1  "
        f"(found {found})")


def _mags(v: Any, units: Optional[pint.Unit] = None) -> list[float]:
    if isinstance(v, pint.Quantity):
        v = v.to(units).magnitude if units is not None else v.magnitude
    if isinstance(v, sp.MatrixBase):
        return [float(e) for e in v]
    return [float(v)]


class _System:
    """Equalities, inequalities and the unknown vector of one Given block."""

    def __init__(self, scope: dict, names: list[str], constraints: list[str], eval_node, parse_fn):
        self.scope = scope
        self.eval_node = eval_node
        self.unknowns: list[_Unknown] = []
        x0: list[float] = []
        for n in names:
            unknown, values = _unknown_from_guess(n, scope.get(n))
            self.unknowns.append(unknown)
            x0.extend(values)
        self.x0 = np.array(x0, dtype=float)

        self.eq: list[tuple[ast.AST, ast.AST]] = []       # left - right == 0
        self.ineq: list[tuple[ast.AST, ast.AST]] = []     # left - right >= 0
        for k, text in enumerate(constraints, 1):
            try:
                cmp_ = parse_fn(text).body
            except Exception as exc:
                raise EvaluationError(f"Constraint {k} ({text}): {exc}") from None
            if not isinstance(cmp_, ast.Compare):
                raise EvaluationError(f"Constraint {k} is not a comparison: {text}")
            left = cmp_.left
            for op, right in zip(cmp_.ops, cmp_.comparators):
                if isinstance(op, ast.Eq):
                    self.eq.append((left, right))
                elif isinstance(op, (ast.Gt, ast.GtE)):
                    self.ineq.append((left, right))
                elif isinstance(op, (ast.Lt, ast.LtE)):
                    self.ineq.append((right, left))
                else:
                    raise EvaluationError(f"Constraint {k} ({text}): use ==, <, <=, > or >= in a Given block")
                left = right

    # -- binding ----------------------------------------------------------
    def bind(self, x) -> dict:
        sc, k = dict(self.scope), 0
        for u in self.unknowns:
            seg = [float(v) for v in x[k:k + u.size]]
            k += u.size
            if u.shape is None:
                sc[u.name] = ureg.Quantity(seg[0], u.unit)
            else:
                m = sp.Matrix(u.shape[0], u.shape[1], seg)
                sc[u.name] = m if u.unit == ureg.dimensionless else ureg.Quantity(m, u.unit)
        return sc

    # -- residuals --------------------------------------------------------
    def _pair(self, pair, sc) -> tuple[list[float], list[float]]:
        left, right = self.eval_node(pair[0], sc), self.eval_node(pair[1], sc)
        try:
            diff = left - right
        except pint.DimensionalityError as exc:
            raise DimensionalError(
                f"Constraint sides are not compatible: {exc.units1} vs {exc.units2}") from None
        except (TypeError, ValueError, sp.SympifyError) as exc:
            raise EvaluationError(f"Constraint sides have incompatible types ({exc})") from None
        except Exception as exc:
            raise EvaluationError(f"Constraint evaluation failed ({exc})") from None
        units = diff.units if isinstance(diff, pint.Quantity) else None
        res = _mags(diff)
        scale = [max(1.0, abs(a), abs(b)) for a, b in zip(_mags(left, units), _mags(right, units))]
        if not all(math.isfinite(v) for v in res):
            raise EvaluationError("A constraint evaluated to a non-finite value for a trial point; "
                                  "try a different guess")
        return res, scale

    def _collect(self, pairs, x) -> tuple[np.ndarray, np.ndarray]:
        sc = self.bind(x)
        res: list[float] = []
        scale: list[float] = []
        for p in pairs:
            r, s = self._pair(p, sc)
            res.extend(r)
            scale.extend(s)
        return np.array(res, dtype=float), np.array(scale, dtype=float)

    def eq_res(self, x) -> np.ndarray:
        return self._collect(self.eq, x)[0]

    def ineq_val(self, x) -> np.ndarray:
        return self._collect(self.ineq, x)[0]

    def worst_violation(self, x) -> float:
        """Largest constraint violation relative to max(1, |lhs|, |rhs|)."""
        worst = 0.0
        r, s = self._collect(self.eq, x)
        if r.size:
            worst = max(worst, float(np.max(np.abs(r) / s)))
        g, s = self._collect(self.ineq, x)
        if g.size:
            worst = max(worst, float(np.max(np.maximum(0.0, -g) / s)))
        return worst

    # -- result -----------------------------------------------------------
    def pack(self, x, kind: str):
        values = self.bind(x)
        if len(self.unknowns) == 1:
            return values[self.unknowns[0].name]
        units = sorted({str(u.unit) for u in self.unknowns})
        if len(units) > 1:
            raise EvaluationError(
                f"{kind}() with several unknowns returns one vector, so all unknowns must share "
                f"the same unit (found: {', '.join(units)}). Solve them in separate blocks, "
                f"or use dimensionless guesses.")
        m = sp.Matrix([float(v) for v in x])
        unit = self.unknowns[0].unit
        return m if unit == ureg.dimensionless else ureg.Quantity(m, unit)


def _as_float(v: Any) -> float:
    if isinstance(v, pint.Quantity):
        v = v.magnitude
    if isinstance(v, sp.MatrixBase):
        if v.shape != (1, 1):
            raise EvaluationError("The objective must be a scalar")
        v = v[0, 0]
    return float(v)


def _is_user_function(f: Any) -> bool:
    return hasattr(f, "params") and hasattr(f, "ast_body")


def _objective(node: ast.AST, system: _System, names: list[str], eval_node):
    def fn(x) -> float:
        sc = system.bind(x)
        if isinstance(node, ast.Name) and _is_user_function(sc.get(node.id)):
            value = sc[node.id](*[sc[n] for n in names], scope=sc)
        else:
            value = eval_node(node, sc)
        return _as_float(value)
    return fn


# -----------------------------------------------------------------------------
# Entry point
# -----------------------------------------------------------------------------
def resolve_solve(b: Block, scope: dict, eval_node, parse_fn, approved=frozenset()):
    """Evaluate a grouped solve block; returns ``(value, extras)``.

    ``value`` is stored under ``b.name``; ``extras`` are extra names to define (``ERR`` for minerr).
    """
    kind, call = solver_call(b.expr, parse_fn)  # type: ignore[misc]
    if kind in ODE_KINDS:
        return resolve_odesolve(b, scope, eval_node, parse_fn, kind, call, frozenset(approved)), {}
    so = _scipy_optimize()

    if kind in ("minimize", "maximize"):
        if len(call.args) < 2:
            raise EvaluationError(f"{kind}(f, x, ...) needs a function and at least one unknown")
        objective_node, unknown_nodes = call.args[0], call.args[1:]
    else:
        objective_node, unknown_nodes = None, call.args

    names: list[str] = []
    for a in unknown_nodes:
        if not isinstance(a, ast.Name):
            raise EvaluationError(f"{kind}(): unknowns must be plain variable names")
        names.append(a.id)
    if not names:
        raise EvaluationError(f"{kind}() needs at least one unknown")
    if len(set(names)) != len(names):
        raise EvaluationError(f"{kind}(): an unknown is listed twice")

    S = _System(scope, names, b.constraints, eval_node, parse_fn)
    if kind in ("find", "minerr") and not (S.eq or S.ineq):
        raise EvaluationError(f"{kind}(): the Given block has no constraints")

    x0 = S.x0
    extras: dict = {}
    constraints = []
    if S.eq:
        constraints.append({"type": "eq", "fun": S.eq_res})
    if S.ineq:
        constraints.append({"type": "ineq", "fun": S.ineq_val})        # SciPy: fun(x) >= 0
    slsqp_options = {"ftol": SLSQP_FTOL, "maxiter": MAX_ITER}

    if kind == "find":
        n_eq = len(S.eq_res(x0))
        if S.eq and not S.ineq and n_eq == len(x0):
            x = so.root(S.eq_res, x0, method="hybr", tol=1e-12).x
        else:       # under-determined or inequality-constrained: look for any feasible point
            x = so.minimize(lambda _x: 0.0, x0, method="SLSQP",
                            constraints=constraints, options=slsqp_options).x
        if not np.all(np.isfinite(x)) or S.worst_violation(x) > FTOL:
            worst = S.worst_violation(x) if np.all(np.isfinite(x)) else float("inf")
            raise EvaluationError(
                f"find: no solution found (largest relative residual {worst:.3g}); try a "
                f"different guess, or use minerr for an approximate solution")

    elif kind == "minerr":
        def residual(x):
            parts = [S.eq_res(x)]
            if S.ineq:
                parts.append(np.minimum(S.ineq_val(x), 0.0))
            return np.concatenate(parts)
        r = so.least_squares(residual, x0, xtol=1e-12, ftol=1e-12, gtol=1e-12)
        if r.status <= 0:
            raise EvaluationError(f"minerr: solver did not converge ({r.message})")
        x = r.x
        # ERR: root-sum-square of the residuals, each in its own constraint's unit
        extras["ERR"] = ureg.Quantity(float(np.sqrt(np.sum(residual(x) ** 2))))

    else:
        objective = _objective(objective_node, S, names, eval_node)  # type: ignore[arg-type]
        sign = 1.0 if kind == "minimize" else -1.0
        r = so.minimize(lambda _x: sign * objective(_x), x0, method="SLSQP",
                        constraints=constraints, options=slsqp_options)
        if not r.success:
            raise EvaluationError(f"{kind}: solver did not converge ({r.message})")
        x = r.x
        if (S.eq or S.ineq) and S.worst_violation(x) > 1e-6:
            raise EvaluationError(f"{kind}: the constraints could not be satisfied "
                                  f"(violation {S.worst_violation(x):.3g}); try a different guess")

    return S.pack(x, kind), extras
