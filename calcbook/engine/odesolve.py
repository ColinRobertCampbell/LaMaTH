"""Given-form ODE / DAE solving:  odesolve(t, t_end[, npoints])  and  stiffsolve(t, t_end[, npoints]).

Worksheet syntax (one block per line; ``'`` marks derivatives)::

    k : 4
    Given
    y''(t) + k*y(t) == 0
    y(0) == 1
    y'(0) == 0
    Y : odesolve(t, 2)          # Y is a function:  Y(1.5)  or  plot(Y(t))

A system returns a vector function ``Y(t)`` (components in order of first appearance)::

    Given
    x'(t) == y(t)
    y'(t) == -x(t)
    x(0) == 1
    y(0) == 0
    Z : odesolve(t, 6)

Equations may be nonlinear, implicit in the derivatives, and may call user functions and use
worksheet variables. Algebraic equations (no derivative) are solved for the algebraic unknowns at
every step, so semi-explicit index-1 differential-algebraic systems work::

    Given
    x'(t) == -z(t)
    z(t)^3 + z(t) == x(t)       # algebraic constraint
    x(0) == 2
    W : odesolve(t, 3)

How it works
------------
The unknown functions are the called names that are not defined anywhere else (``y`` in ``y(t)``).
A differentiated unknown of highest order n becomes a chain of n states plus one "rate" unknown
(the n-th derivative). At every right-hand-side call the algebraic unknowns are solved from the
algebraic equations, then the rates from the differential equations (Newton's method with a
finite-difference Jacobian: one factorisation for linear equations), using the engine's own
evaluator. The resulting first-order system goes to SciPy (RK45 for odesolve, Radau for
stiffsolve) with dense output, so the result can be evaluated anywhere in [t0, t_end].

Limits (documented in CHANGES.md and the in-app help)
-----------------------------------------------------
* Everything is DIMENSIONLESS (same rule as rkfixed): normalise units first.
* Initial conditions are required for every differentiated unknown and all at the same time;
  an initial condition for an algebraic unknown is optional (a starting guess).
* Unknowns may only be evaluated at the independent variable (no delays: ``y(t - 1)``).
* Index-1 systems only: the algebraic equations must determine the algebraic unknowns.
* Equations made of plain arithmetic and sin, cos, tan, exp, ln, log, sqrt, abs, min, max are
  compiled to float code (about 50x faster); anything else (user functions, matrices) uses the
  general evaluator. The run is also limited to MAX_SECONDS (env CALCBOOK_MAX_ODE_SECONDS, 30).
"""
from __future__ import annotations

import ast
import math
import os
import re
import time
from typing import Any

import numpy as np
import pint
import sympy as sp

from . import odes
from .blocks import Block
from .errors import EvaluationError
from .native import NativeFunction
from .units import ureg

RTOL = 1e-8
ATOL = 1e-10
_DERIV = re.compile(r"^(?P<base>.+?)__d(?P<n>\d+)$")
ODE_KINDS = ("odesolve", "stiffsolve")

FAST = True            # compile pure-arithmetic equations to float code (falls back automatically)
STATS = {"fast": 0, "slow": 0}      # residual evaluations by path (used by the tests)
MAX_SECONDS = float(os.environ.get("CALCBOOK_MAX_ODE_SECONDS", "30"))

_NAMESPACE = {"_f_sin": math.sin, "_f_cos": math.cos, "_f_tan": math.tan, "_f_exp": math.exp,
              "_f_ln": math.log, "_f_log": math.log10, "_f_sqrt": math.sqrt, "_f_abs": abs,
              "_f_min": min, "_f_max": max}
_FAST_FUNCS = {n[3:] for n in _NAMESPACE}


class _NotFast(Exception):
    """The expression needs the full evaluator (units, user functions, matrices, ...)."""


class _FastCompiler(ast.NodeTransformer):
    """AST -> float-only AST. Anything outside plain arithmetic and the math functions raises _NotFast."""

    def __init__(self, problem: "_Problem"):
        self.p = problem

    def generic_visit(self, node):
        raise _NotFast

    def visit_Constant(self, node):
        if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return ast.Constant(float(node.value))
        raise _NotFast

    def visit_Name(self, node):
        if node.id == self.p.tname:
            return ast.Name("_t", ast.Load())
        v = self.p.scope.get(node.id)
        if isinstance(v, pint.Quantity) and not isinstance(v.magnitude, sp.MatrixBase) and v.dimensionless:
            return ast.Constant(float(v.m_as("dimensionless")))
        raise _NotFast

    def visit_BinOp(self, node):
        if not isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.Mod)):
            raise _NotFast
        return ast.BinOp(self.visit(node.left), node.op, self.visit(node.right))

    def visit_UnaryOp(self, node):
        if not isinstance(node.op, (ast.USub, ast.UAdd)):
            raise _NotFast
        return ast.UnaryOp(node.op, self.visit(node.operand))

    def visit_Call(self, node):
        if node.keywords or not isinstance(node.func, ast.Name):
            raise _NotFast
        name = node.func.id
        base, order = _split(name)
        if base in self.p.bases and not self.p._known(name):
            arg = node.args[0] if len(node.args) == 1 else None
            if not (isinstance(arg, ast.Name) and arg.id == self.p.tname):
                raise _NotFast                       # delays etc.: the slow path reports them properly
            return ast.Subscript(ast.Name("_s", ast.Load()), ast.Constant(self.p._slot(base, order)), ast.Load())
        if name in _FAST_FUNCS and not hasattr(self.p.scope.get(name), "params"):
            return ast.Call(ast.Name("_f_" + name, ast.Load()), [self.visit(a) for a in node.args], [])
        raise _NotFast


def _split(name: str) -> tuple[str, int]:
    m = _DERIV.match(name)
    return (m.group("base"), int(m.group("n"))) if m else (name, 0)


def _dimless(v: Any, label: str) -> float:
    if isinstance(v, pint.Quantity):
        if isinstance(v.magnitude, sp.MatrixBase):
            raise EvaluationError(f"{label} must be a scalar, got a matrix")
        if not v.dimensionless:
            raise EvaluationError(f"{label} must be dimensionless (got {v.units}); ODE solvers do not "
                                  f"support units yet, so normalise units before solving")
        return float(v.m_as("dimensionless"))
    if isinstance(v, sp.MatrixBase):
        raise EvaluationError(f"{label} must be a scalar, got a matrix")
    return float(v)


def _newton(fn, x0: np.ndarray, what: str) -> np.ndarray:
    """Solve fn(x) = 0. A linear system costs n + 2 evaluations (residual, Jacobian, check)."""
    x = np.array(x0, dtype=float)
    n = x.size
    ref = None
    shifted = False
    for _ in range(40):
        r = fn(x)
        ref = max(1.0, float(np.max(np.abs(r)))) if ref is None else ref
        if float(np.max(np.abs(r))) <= 1e-12 * ref:
            return x
        J = np.empty((n, n))
        for j in range(n):
            step = 1e-7 * (1.0 + abs(x[j]))
            xp = x.copy()
            xp[j] += step
            J[:, j] = (fn(xp) - r) / step
        try:
            dx = np.linalg.solve(J, -r)
        except np.linalg.LinAlgError:
            if not shifted:                       # e.g. y'^2 == 4 at the zero start: move off the singular point
                x, shifted = x + 1.0, True
                continue
            raise EvaluationError(f"The {what} cannot be solved: singular Jacobian (check that the "
                                  f"equations determine the unknowns, and that the system is index 1)") from None
        x = x + dx
        if not np.all(np.isfinite(x)):
            break
    r = fn(x)
    if float(np.max(np.abs(r))) <= 1e-9 * (ref or 1.0):
        return x
    raise EvaluationError(f"The {what} did not converge")


def _assert_regular(fn, x: np.ndarray, what: str) -> None:
    """The Jacobian at the solved point must be nonsingular, or the unknowns are not determined."""
    n = x.size
    if n == 0:
        return
    r = fn(x)
    J = np.empty((n, n))
    for j in range(n):
        step = 1e-7 * (1.0 + abs(x[j]))
        xp = x.copy()
        xp[j] += step
        J[:, j] = (fn(xp) - r) / step
    if np.linalg.matrix_rank(J, tol=1e-9 * max(1.0, float(np.max(np.abs(J))))) < n:
        raise EvaluationError(f"The {what} do not determine their unknowns: singular Jacobian (check that "
                              f"the equations are independent, and that the system is index 1)")


class _Problem:
    def __init__(self, b: Block, scope: dict, eval_node, parse_fn, kind: str, call: ast.Call,
                 approved: frozenset):
        self.scope, self.eval_node, self.kind = scope, eval_node, kind
        self.name = (b.name or "Y").strip()
        args = call.args
        if len(args) not in (2, 3) or not isinstance(args[0], ast.Name):
            raise EvaluationError(f"{kind}(t, t_end[, npoints]): give the independent variable, the end "
                                  f"time and optionally the number of table points")
        self.tname = args[0].id
        self.tf = _dimless(eval_node(args[1], scope), "t_end")
        self.npoints = 200
        if len(args) == 3:
            n = _dimless(eval_node(args[2], scope), "npoints")
            if n != int(n) or n < 1:
                raise EvaluationError("npoints must be a whole number >= 1")
            self.npoints = int(n)
        if not b.constraints:
            raise EvaluationError(f"{kind}(): the Given block has no equations")

        pairs = []
        for k, text in enumerate(b.constraints, 1):
            try:
                node = parse_fn(text).body
            except Exception as exc:
                raise EvaluationError(f"Equation {k} ({text}): {exc}") from None
            if not (isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq)):
                raise EvaluationError(f"Equation {k} ({text}): use a single == in an ODE block")
            pairs.append((text, node.left, node.comparators[0]))

        # ---- unknown functions: called names that are not defined anywhere ---------------------
        def known(name: str) -> bool:
            return name in approved or hasattr(scope.get(name), "params")
        self._known = known

        self.bases: list[str] = []
        for text, left, right in pairs:
            # ast.walk is breadth-first: sort by source column so unknowns are in order of appearance
            found = sorted((n for side in (left, right) for n in ast.walk(side)
                            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)),
                           key=lambda n: n.col_offset)
            for node in found:
                name = node.func.id  # type: ignore[attr-defined]
                base, order = _split(name)
                if known(name):
                    continue
                if order > 0 and known(base):
                    raise EvaluationError(f"Equation ({text}): cannot differentiate the known function {base}")
                if len(node.args) != 1:
                    raise EvaluationError(f"Equation ({text}): {base}(...) takes exactly one argument")
                if base not in self.bases:
                    self.bases.append(base)
        if not self.bases:
            raise EvaluationError("No unknown function found: write equations such as  y'(t) == -y(t)")

        # ---- initial conditions vs equations ----------------------------------------------------
        self.ics: dict[tuple[str, int], tuple[float, float]] = {}
        self.eqs: list[tuple[str, ast.AST, ast.AST]] = []
        for text, left, right in pairs:
            ic = self._as_ic(text, left, right) or self._as_ic(text, right, left)
            if ic is None:
                self.eqs.append((text, left, right))
                continue
            key, t_ic, value = ic
            if key in self.ics:
                raise EvaluationError(f"Initial condition given twice: {text}")
            self.ics[key] = (t_ic, value)
        if not self.eqs:
            raise EvaluationError("The Given block has initial conditions but no equation")

        self.nf = {base: 0 for base in self.bases}
        self.eq_deriv: list[bool] = []
        for text, left, right in self.eqs:  # type: ignore[assignment]
            has = False
            for side in (left, right):
                for node in ast.walk(side):
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                        base, order = _split(node.func.id)
                        if base in self.nf and not known(node.func.id):
                            self.nf[base] = max(self.nf[base], order)
                            has = has or order > 0
            self.eq_deriv.append(has)
        for base in self.bases:
            if not any(self._mentions_base(l, base) or self._mentions_base(r, base) for _, l, r in self.eqs):
                raise EvaluationError(f"{base} appears only in initial conditions, not in any equation")

        self.diff = [b_ for b_ in self.bases if self.nf[b_] >= 1]
        self.alg = [b_ for b_ in self.bases if self.nf[b_] == 0]
        self.diff_eqs = [e for e, d in zip(self.eqs, self.eq_deriv) if d]
        self.alg_eqs = [e for e, d in zip(self.eqs, self.eq_deriv) if not d]
        listing = ", ".join(self.bases)
        if not self.diff:
            raise EvaluationError("No differential equation (no derivative): use find() for algebraic systems")
        if len(self.diff_eqs) != len(self.diff):
            raise EvaluationError(
                f"{len(self.diff)} differentiated unknown(s) ({', '.join(self.diff)}) need {len(self.diff)} "
                f"differential equation(s) but {len(self.diff_eqs)} found. Unknown functions detected: {listing}")
        if len(self.alg_eqs) != len(self.alg):
            raise EvaluationError(
                f"{len(self.alg)} algebraic unknown(s) ({', '.join(self.alg) or 'none'}) need {len(self.alg)} "
                f"algebraic equation(s) but {len(self.alg_eqs)} found. Unknown functions detected: {listing}")

        # ---- state layout and initial values ----------------------------------------------------
        self.idx: dict[tuple[str, int], int] = {}
        for base in self.diff:
            for k in range(self.nf[base]):
                self.idx[(base, k)] = len(self.idx)
        self.hidx = {base: i for i, base in enumerate(self.diff)}
        self.zidx = {base: i for i, base in enumerate(self.alg)}
        y0 = np.zeros(len(self.idx))
        for (base, order), (_, value) in self.ics.items():
            if base in self.hidx:
                if order >= self.nf[base]:
                    raise EvaluationError(f"Initial condition for derivative {order} of {base}, but its equation "
                                          f"only goes up to order {self.nf[base]} (needs orders 0..{self.nf[base] - 1})")
                y0[self.idx[(base, order)]] = value
            elif order != 0:
                raise EvaluationError(f"Initial condition for a derivative of the algebraic unknown {base}")
        for base in self.diff:
            for k in range(self.nf[base]):
                if (base, k) not in self.ics:
                    raise EvaluationError(f"Missing initial condition: {base}{chr(39) * k}(t0) == ...")
        times = {t for t, _ in self.ics.values()}
        if len(times) != 1 and (max(times) - min(times)) > 1e-12 * (1 + abs(max(times))):
            raise EvaluationError("All initial conditions must be given at the same time")
        self.t0 = float(next(iter(sorted(times))))
        if self.t0 == self.tf:
            raise EvaluationError("The start time (from the initial conditions) equals t_end")
        self.y0 = y0
        self.z_guess = np.array([self.ics.get((base, 0), (0.0, 0.0))[1] for base in self.alg], dtype=float)
        self._z = self.z_guess.copy()
        self._calls = 0
        self._deadline = float("inf")
        self._build_scope()
        self._fast = {}
        if FAST:
            self._fast = {id(self.diff_eqs): self._compile(self.diff_eqs), id(self.alg_eqs): self._compile(self.alg_eqs)}

    # -- helpers ------------------------------------------------------------------------------
    def _slot(self, base: str, k: int) -> int:
        """Index of (base, derivative order k) in the flat vector [states | algebraic | rates]."""
        ny, nz = len(self.idx), len(self.alg)
        if base in self.hidx:
            return self.idx[(base, k)] if k < self.nf[base] else ny + nz + self.hidx[base]
        return ny + self.zidx[base]

    def _compile(self, eqs):
        """Float functions f(t, s) for each equation's residual, or None if any needs the evaluator."""
        compiler = _FastCompiler(self)
        out = []
        try:
            for _, left, right in eqs:
                body = ast.BinOp(compiler.visit(left), ast.Sub(), compiler.visit(right))
                lam = ast.Expression(ast.Lambda(ast.arguments(posonlyargs=[], args=[ast.arg("_t"), ast.arg("_s")],
                                                              kwonlyargs=[], kw_defaults=[], defaults=[]), body))
                ast.fix_missing_locations(lam)
                out.append(eval(compile(lam, "<ode>", "eval"), dict(_NAMESPACE)))
        except _NotFast:
            return None
        return out

    def _mentions_base(self, node: ast.AST, base: str) -> bool:
        return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and _split(n.func.id)[0] == base
                   for n in ast.walk(node))

    def _mentions(self, node: ast.AST) -> bool:
        for n in ast.walk(node):
            if isinstance(n, ast.Name) and n.id == self.tname:
                return True
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and _split(n.func.id)[0] in self.bases:
                return True
        return False

    def _as_ic(self, text: str, lhs: ast.AST, rhs: ast.AST):
        if not (isinstance(lhs, ast.Call) and isinstance(lhs.func, ast.Name)):
            return None
        base, order = _split(lhs.func.id)
        if base not in self.bases or len(lhs.args) != 1 or self._mentions(lhs.args[0]) or self._mentions(rhs):
            return None
        t_ic = _dimless(self.eval_node(lhs.args[0], self.scope), "The initial time")
        value = _dimless(self.eval_node(rhs, self.scope), f"The initial condition ({text})")
        return (base, order), t_ic, value

    def _build_scope(self) -> None:
        self._cur = (self.t0, self.y0, self._z, np.zeros(len(self.diff)))
        self._sc = dict(self.scope)
        for base in self.bases:
            for k in range(self.nf[base] + 1):
                name = base if k == 0 else f"{base}__d{k}"
                self._sc[name] = NativeFunction(name, self._getter(base, k))

    def _getter(self, base: str, k: int):
        def get(arg):
            t, y, z, h = self._cur
            a = _dimless(arg, f"The argument of {base}")
            if abs(a - t) > 1e-9 * (1 + abs(t)):
                raise EvaluationError(f"{base}(...) can only be evaluated at the independent variable "
                                      f"{self.tname} (delays and shifted arguments are not supported)")
            if base in self.hidx:
                n = self.nf[base]
                value = y[self.idx[(base, k)]] if k < n else h[self.hidx[base]]
            else:
                value = z[self.zidx[base]]
            return ureg.Quantity(float(value))
        return get

    def _residuals(self, eqs, t, y, z, h) -> np.ndarray:
        fast = self._fast.get(id(eqs))
        if fast is not None:
            STATS["fast"] += 1
            s = np.concatenate((y, z, h)).tolist()
            try:
                out = np.array([f(float(t), s) for f in fast], dtype=float)
            except ZeroDivisionError:
                raise EvaluationError("Division by zero in an equation") from None
            except OverflowError:
                raise EvaluationError(f"Numerical overflow evaluating the equations at t = {float(t):.6g}: "
                                      f"the solution diverges") from None
            except (ValueError, TypeError) as exc:
                raise EvaluationError(f"Math error in an equation at t = {float(t):.6g} ({exc})") from None
            if not np.all(np.isfinite(out)):
                raise EvaluationError("An equation evaluated to a non-finite value")
            return out
        STATS["slow"] += 1
        self._cur = (t, y, z, h)
        sc = self._sc
        sc[self.tname] = ureg.Quantity(float(t))
        out = np.empty(len(eqs))
        for i, (text, left, right) in enumerate(eqs):
            try:
                d = self.eval_node(left, sc) - self.eval_node(right, sc)
            except OverflowError:
                raise EvaluationError(f"Numerical overflow evaluating the equations at t = {float(t):.6g}: "
                                      f"the solution diverges") from None
            except pint.DimensionalityError as exc:
                raise EvaluationError(f"Equation ({text}): sides are not compatible ({exc.units1} vs {exc.units2})") from None
            except TypeError as exc:
                raise EvaluationError(f"Equation ({text}): {exc}") from None
            out[i] = _dimless(d, f"Equation ({text})")
        if not np.all(np.isfinite(out)):
            raise EvaluationError("An equation evaluated to a non-finite value")
        return out

    def solve_alg(self, t: float, y: np.ndarray) -> np.ndarray:
        if not self.alg:
            return self._z
        zero_h = np.zeros(len(self.diff))
        self._z = _newton(lambda z: self._residuals(self.alg_eqs, t, y, z, zero_h), self._z, "algebraic equations")
        return self._z

    def solve_rates(self, t: float, y: np.ndarray, z: np.ndarray) -> np.ndarray:
        return _newton(lambda h: self._residuals(self.diff_eqs, t, y, z, h), np.zeros(len(self.diff)),
                       "differential equations (for the highest derivatives)")

    def rhs(self, t: float, y: np.ndarray) -> np.ndarray:
        self._calls += 1
        if self._calls > max(1, odes.MAX_RHS_CALLS):
            raise EvaluationError("The ODE right-hand side was evaluated too many times; shorten the time "
                                  "span or use stiffsolve for a stiff problem")
        if time.monotonic() > self._deadline:
            raise EvaluationError(f"The ODE solution took longer than {MAX_SECONDS:g} s; shorten the time "
                                  f"span, or use stiffsolve for a stiff problem")
        z = self.solve_alg(t, y)
        h = self.solve_rates(t, y, z)
        ydot = np.zeros_like(y)
        for base in self.diff:
            n = self.nf[base]
            for k in range(n - 1):
                ydot[self.idx[(base, k)]] = y[self.idx[(base, k + 1)]]
            ydot[self.idx[(base, n - 1)]] = h[self.hidx[base]]
        return ydot

    # -- solving --------------------------------------------------------------------------------
    def solve(self) -> NativeFunction:
        try:
            from scipy.integrate import solve_ivp
        except ImportError:
            raise EvaluationError("This ODE solver needs SciPy (pip install scipy)") from None
        if self.alg:                                         # consistent initial algebraic values
            self.solve_alg(self.t0, self.y0)
            _assert_regular(lambda z: self._residuals(self.alg_eqs, self.t0, self.y0, z, np.zeros(len(self.diff))),
                            self._z, "algebraic equations")
        h0 = self.solve_rates(self.t0, self.y0, self._z)
        _assert_regular(lambda h: self._residuals(self.diff_eqs, self.t0, self.y0, self._z, h), h0,
                        "differential equations (for the highest derivatives)")
        self._deadline = time.monotonic() + MAX_SECONDS
        method = "RK45" if self.kind == "odesolve" else "Radau"
        sol = solve_ivp(self.rhs, (self.t0, self.tf), self.y0, method=method, dense_output=True,
                        rtol=RTOL, atol=ATOL)
        if not sol.success:
            raise EvaluationError(f"ODE solver failed: {sol.message}")
        lo, hi = sorted((self.t0, self.tf))
        order = self.bases

        def value(x):
            xv = _dimless(x, f"The argument of {self.name}")
            if xv < lo - 1e-9 * (1 + abs(lo)) or xv > hi + 1e-9 * (1 + abs(hi)):
                raise EvaluationError(f"{self.name}({xv:g}) is outside the solved range [{lo:g}, {hi:g}]")
            xv = min(max(xv, lo), hi)
            y = sol.sol(xv)
            z = self.solve_alg(xv, y) if self.alg else self._z
            vals = [float(y[self.idx[(b, 0)]]) if b in self.hidx else float(z[self.zidx[b]]) for b in order]
            if len(vals) == 1:
                return ureg.Quantity(vals[0])
            return sp.Matrix(vals)

        def table(n: int):
            grid = np.linspace(self.t0, self.tf, int(n) + 1)
            rows = []
            for g in grid:
                v = value(ureg.Quantity(float(g)))
                comp = [float(v.magnitude)] if isinstance(v, pint.Quantity) else [float(c) for c in v]
                rows.append([float(g)] + comp)
            return sp.Matrix(rows)

        kind_txt = "differential-algebraic" if self.alg else "differential"
        text = (f"{self.name}({self.tname}) = solution of {len(self.eqs)} {kind_txt} equation(s) for "
                f"{', '.join(order)} on [{lo:g}, {hi:g}]")
        return NativeFunction(self.name, value, params=(self.tname,), domain=(lo, hi), labels=list(order),
                              table_fn=table, description=text)


def resolve_odesolve(b: Block, scope: dict, eval_node, parse_fn, kind: str, call: ast.Call,
                     approved: frozenset) -> NativeFunction:
    return _Problem(b, scope, eval_node, parse_fn, kind, call, approved).solve()
