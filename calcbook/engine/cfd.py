"""2-D incompressible, Newtonian, laminar, planar fluid solvers (scikit-fem).

SCOPE (also stated in the README and the UI): steady and transient,
incompressible, Newtonian, LAMINAR, 2-D planar flow. There are no turbulence
models, no compressible flow and no free surface. Results above the Reynolds
limits are warned about or refused, not extrapolated.

Public entry point:  solve_cfd(payload) -> dict

``payload["kind"]`` selects the solver, in the order they were built:
    potential        irrotational flow, velocity potential (P2)
    stokes           creeping flow, Taylor-Hood P2/P1
    navier_stokes    steady, Picard (optionally Newton once warmed up)
    transient        transient, linearised implicit Euler or BDF2
A passive scalar (temperature or concentration) is added with a ``"scalar"``
block on any viscous kind; ``"boussinesq"`` inside it couples buoyancy back.

Units. Density, viscosity, velocities, pressures, lengths and times accept a
number (SI) or a Pint string such as ``"998 kg/m^3"``; dimensions are checked.
Mesh coordinates are in ``length_unit`` (default metre) and are returned in
that unit; every field is returned in SI. The problem is planar: forces and
flow rates are per unit depth unless ``depth`` is given.

Boundary conditions (every boundary facet must be assigned to exactly one):
    inlet      {facets, velocity, profile: uniform|parabolic}   normal inflow;
               ``velocity`` is the MEAN speed, so Q = velocity * length.
    wall       ids or {facets, velocity: [ux, uy]}              no-slip
               (optionally a moving wall, e.g. a lid)
    slip       ids                                              u.n = 0, free tangent
    symmetry   ids                                              u.n = 0, free tangent
    outlet     {facets, pressure}                               traction -p_out n
A wall wins over an inlet at a shared corner node.

Facet ids are scikit-fem's own, exactly as for the FEA payloads.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import numpy as np

from .errors import EvaluationError

__all__ = ["solve_cfd", "solve_cached", "output_value", "field_at", "limits", "ConvergenceError",
           "SCOPE_LIMITS", "CFD_KINDS"]

CFD_KINDS = ("potential", "stokes", "navier_stokes", "transient")

SCOPE_LIMITS = (
    "2-D planar, incompressible, Newtonian, laminar flow only.",
    "No turbulence model, no compressible flow, no free surface.",
    "Steady results are refused if the solver does not converge or if Re exceeds the hard cap.",
)

# Reynolds limits for the steady solver (overridable in options, within the caps).
RE_WARN_DEFAULT = 100.0
RE_MAX_DEFAULT = 1000.0
RE_MAX_CEILING = 5000.0      # options.re_max may not exceed this
MAX_TRIANGLES = 60_000
MAX_SECONDS_DEFAULT = 120.0
MAX_SECONDS_CEILING = 900.0
MAX_STEPS_CEILING = 100_000
MAX_SERIES_POINTS = 2000      # stored per-step integrals are decimated to this
MAX_SNAPSHOTS = 40

_QUAD = 4                     # one quadrature order for every basis, so fields can be mixed


class ConvergenceError(EvaluationError):
    """A nonlinear iteration did not converge. ``history`` holds the residuals."""

    def __init__(self, message: str, history: list[dict]):
        super().__init__(message)
        self.history = history


# ---------------------------------------------------------------------------
# Units
# ---------------------------------------------------------------------------
_DIMS = {
    "density": "kg/m**3", "viscosity": "Pa*s", "velocity": "m/s", "length": "m",
    "pressure": "Pa", "time": "s", "diffusivity": "m**2/s", "expansion": "1/K",
    "acceleration": "m/s**2",
}


def _ureg():
    try:
        from .units import ureg
    except Exception:
        import pint
        ureg = pint.UnitRegistry()
    return ureg


def _num(value: Any, name: str) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise EvaluationError(f"{name} must be a number, got {value!r}") from None
    if not math.isfinite(out):
        raise EvaluationError(f"{name} must be finite, got {value!r}")
    return out


def _q(value: Any, dim: str, name: str, default: Optional[float] = None) -> float:
    """A number (SI) or a Pint string/dict as SI float, dimension-checked."""
    if value is None:
        if default is None:
            raise EvaluationError(f"{name} is required")
        return default
    if isinstance(value, bool):
        raise EvaluationError(f"{name} must be a number or a quantity, got {value!r}")
    if isinstance(value, (int, float)):
        return _num(value, name)
    ureg = _ureg()
    try:
        if isinstance(value, dict):
            q = ureg.Quantity(_num(value["value"], name), str(value["unit"]).replace("^", "**"))
        else:
            q = ureg.Quantity(str(value).replace("^", "**"))
        out = float(q.to(_DIMS[dim]).magnitude)
    except EvaluationError:
        raise
    except Exception as exc:
        raise EvaluationError(
            f"{name} must have dimensions of {dim} ({_DIMS[dim]}); could not use {value!r}: {exc}"
        ) from None
    if not math.isfinite(out):
        raise EvaluationError(f"{name} must be finite, got {value!r}")
    return out


# ---------------------------------------------------------------------------
# Problem description
# ---------------------------------------------------------------------------
@dataclass
class _Group:
    facets: list[int]
    params: dict = field(default_factory=dict)


@dataclass
class _ScalarSpec:
    diffusivity: float
    unit: str = "1"
    source: float = 0.0
    initial: float = 0.0
    dirichlet: list[_Group] = field(default_factory=list)   # params: value
    flux_in: list[_Group] = field(default_factory=list)     # params: value  (-D dc/dn)
    boussinesq: Optional[dict] = None                       # beta, reference, gravity
    relax: float = 0.7


@dataclass
class _Problem:
    kind: str
    mesh: Any
    nodes_raw: np.ndarray
    length_factor: float
    rho: float
    mu: float
    depth: float
    inlets: list[_Group]
    walls: list[_Group]
    slips: list[_Group]
    symmetries: list[_Group]
    outlets: list[_Group]
    integrals: dict
    re_length: Optional[float]
    re_length_source: str
    options: dict
    scalar: Optional[_ScalarSpec]
    flow_direction: tuple[float, float]
    raw: dict


def _as_groups(raw: Any, where: str, *, param_keys: tuple = ()) -> list[_Group]:
    """A list of facet ids, or a list of {facets, ...params}, as groups."""
    if raw is None:
        return []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        raise EvaluationError(f"{where} must be a list of facet ids or of {{facets, ...}} groups")
    if raw and all(isinstance(x, (int, np.integer)) and not isinstance(x, bool) for x in raw):
        return [_Group([int(x) for x in raw], {})]
    out = []
    for i, g in enumerate(raw):
        if isinstance(g, (int, np.integer)) and not isinstance(g, bool):
            out.append(_Group([int(g)], {}))
            continue
        if isinstance(g, list) and g and all(isinstance(x, (int, np.integer)) for x in g):
            out.append(_Group([int(x) for x in g], {}))
            continue
        if not isinstance(g, dict) or "facets" not in g:
            raise EvaluationError(f"{where}[{i}] must be a facet id or an object with 'facets'")
        try:
            ids = [int(f) for f in g["facets"]]
        except (TypeError, ValueError):
            raise EvaluationError(f"{where}[{i}].facets must be a list of integers") from None
        out.append(_Group(ids, {k: v for k, v in g.items() if k != "facets"}))
    return out


def _parse_problem(payload: dict) -> _Problem:
    from .fea import _parse_mesh, _mesh_from_spec, MeshSpec, _boundary_facet_set

    if not isinstance(payload, dict):
        raise EvaluationError("CFD payload must be a JSON object")
    kind = str(payload.get("kind") or "").strip().lower()
    if kind not in CFD_KINDS:
        raise EvaluationError(f"Unknown CFD kind {kind!r}; expected one of {', '.join(CFD_KINDS)}")

    spec = _parse_mesh(payload.get("mesh"), "mesh")
    if len(spec.elements) > MAX_TRIANGLES:
        raise EvaluationError(
            f"mesh has {len(spec.elements)} triangles; the CFD solvers accept at most {MAX_TRIANGLES}")
    unit = str(payload.get("length_unit") or "m")
    factor = _q(f"1 {unit}", "length", "length_unit")
    nodes_raw = np.asarray(spec.nodes, dtype=float)
    mesh = _mesh_from_spec(MeshSpec(nodes=(nodes_raw * factor).tolist(), elements=spec.elements))

    fluid = payload.get("fluid")
    if not isinstance(fluid, dict):
        raise EvaluationError("fluid {density, viscosity} is required")
    rho = _q(fluid.get("density"), "density", "fluid.density")
    mu = _q(fluid.get("viscosity"), "viscosity", "fluid.viscosity")
    if rho <= 0 or mu <= 0:
        raise EvaluationError("fluid.density and fluid.viscosity must be positive")
    depth = _q(payload.get("depth"), "length", "depth", default=1.0)
    if depth <= 0:
        raise EvaluationError("depth must be positive")

    bc = payload.get("bc")
    if not isinstance(bc, dict):
        raise EvaluationError("bc {inlet, wall, slip, symmetry, outlet} is required")
    unknown = set(bc) - {"inlet", "wall", "slip", "symmetry", "outlet"}
    if unknown:
        raise EvaluationError(f"unknown bc keys {sorted(unknown)}")
    inlets = _as_groups(bc.get("inlet"), "bc.inlet")
    walls = _as_groups(bc.get("wall"), "bc.wall")
    slips = _as_groups(bc.get("slip"), "bc.slip")
    symms = _as_groups(bc.get("symmetry"), "bc.symmetry")
    outlets = _as_groups(bc.get("outlet"), "bc.outlet")

    boundary = _boundary_facet_set(mesh)
    seen: dict[int, str] = {}
    for label, groups in (("inlet", inlets), ("wall", walls), ("slip", slips),
                          ("symmetry", symms), ("outlet", outlets)):
        for g in groups:
            for f in g.facets:
                if f not in boundary:
                    raise EvaluationError(f"bc.{label} names facet {f}, which is not a boundary facet")
                if f in seen:
                    raise EvaluationError(f"facet {f} is assigned to both {seen[f]} and {label}")
                seen[f] = label
    missing = sorted(boundary - set(seen))
    if missing:
        raise EvaluationError(
            f"{len(missing)} boundary facet(s) have no boundary condition "
            f"(first: {missing[:8]}); assign each to inlet, wall, slip, symmetry or outlet")

    # inlet velocity (mean, normal) and profile
    for i, g in enumerate(inlets):
        g.params["speed"] = _q(g.params.get("velocity"), "velocity", f"bc.inlet[{i}].velocity")
        prof = str(g.params.get("profile") or "uniform").lower()
        if prof not in ("uniform", "parabolic"):
            raise EvaluationError(f"bc.inlet[{i}].profile must be 'uniform' or 'parabolic'")
        g.params["profile"] = prof
    for i, g in enumerate(walls):
        v = g.params.get("velocity")
        if v is not None:
            if not (isinstance(v, (list, tuple)) and len(v) == 2):
                raise EvaluationError(f"bc.wall[{i}].velocity must be [ux, uy]")
            g.params["vec"] = (_q(v[0], "velocity", "wall velocity"), _q(v[1], "velocity", "wall velocity"))
    for i, g in enumerate(outlets):
        g.params["p"] = _q(g.params.get("pressure"), "pressure", f"bc.outlet[{i}].pressure", default=0.0)

    options = dict(payload.get("options") or {})
    re_length = payload.get("reynolds_length")
    re_src = "stated"
    if re_length is not None:
        re_length = _q(re_length, "length", "reynolds_length")
        if re_length <= 0:
            raise EvaluationError("reynolds_length must be positive")
    else:
        re_src = "defaulted"

    fd = payload.get("flow_direction")
    if fd is None:
        flow_dir = (1.0, 0.0)
    else:
        try:
            fx, fy = float(fd[0]), float(fd[1])
            nrm = math.hypot(fx, fy)
            assert nrm > 0
        except Exception:
            raise EvaluationError("flow_direction must be a non-zero [x, y] vector") from None
        flow_dir = (fx / nrm, fy / nrm)

    scalar = _parse_scalar(payload.get("scalar"), mesh, boundary, kind) if payload.get("scalar") else None
    return _Problem(kind, mesh, nodes_raw, factor, rho, mu, depth, inlets, walls, slips, symms,
                    outlets, dict(payload.get("integrals") or {}), re_length, re_src, options,
                    scalar, flow_dir, payload)


def _parse_scalar(raw: Any, mesh, boundary: set, kind: str) -> _ScalarSpec:
    if not isinstance(raw, dict):
        raise EvaluationError("scalar must be an object")
    if kind == "potential":
        raise EvaluationError("a passive scalar needs a viscous flow solver, not 'potential'")
    D = _q(raw.get("diffusivity"), "diffusivity", "scalar.diffusivity")
    if D <= 0:
        raise EvaluationError("scalar.diffusivity must be positive")
    sc = _ScalarSpec(D, unit=str(raw.get("unit") or "1"),
                     source=_num(raw.get("source", 0.0), "scalar.source"),
                     initial=_num(raw.get("initial", 0.0), "scalar.initial"),
                     relax=_num(raw.get("relax", 0.7), "scalar.relax"))
    sc.dirichlet = _as_groups(raw.get("dirichlet"), "scalar.dirichlet")
    for g in sc.dirichlet:
        g.params["value"] = _num(g.params.get("value"), "scalar.dirichlet.value")
    sc.flux_in = _as_groups(raw.get("flux_in"), "scalar.flux_in")
    for g in sc.flux_in:
        g.params["value"] = _num(g.params.get("value"), "scalar.flux_in.value")
    for g in sc.dirichlet + sc.flux_in:
        for f in g.facets:
            if f not in boundary:
                raise EvaluationError(f"scalar bc names facet {f}, which is not a boundary facet")
    both = {f for g in sc.dirichlet for f in g.facets} & {f for g in sc.flux_in for f in g.facets}
    if both:
        raise EvaluationError(f"scalar facet(s) {sorted(both)} have both a Dirichlet and a flux condition")
    bq = raw.get("boussinesq")
    if bq is not None:
        if not isinstance(bq, dict):
            raise EvaluationError("scalar.boussinesq must be an object")
        g = bq.get("gravity", [0.0, -9.81])
        try:
            gx = _q(g[0], "acceleration", "gravity")
            gy = _q(g[1], "acceleration", "gravity")
        except (TypeError, IndexError, KeyError):
            raise EvaluationError("scalar.boussinesq.gravity must be [gx, gy]") from None
        sc.boussinesq = {
            "beta": _q(bq.get("beta"), "expansion", "scalar.boussinesq.beta"),
            "reference": _num(bq.get("reference", 0.0), "scalar.boussinesq.reference"),
            "gravity": (gx, gy),
        }
    return sc


# ---------------------------------------------------------------------------
# Discretisation helpers
# ---------------------------------------------------------------------------
def _facet_geom(mesh, f: int):
    """(p0, p1, length, outward unit normal) of boundary facet ``f``."""
    n0, n1 = mesh.facets[:, f]
    p0, p1 = mesh.p[:, n0], mesh.p[:, n1]
    t = p1 - p0
    L = float(np.hypot(*t))
    n = np.array([t[1], -t[0]]) / L
    el = int(mesh.f2t[0, f])
    c = mesh.p[:, mesh.t[:, el]].mean(axis=1)
    if float(np.dot(n, 0.5 * (p0 + p1) - c)) < 0.0:
        n = -n
    return p0, p1, L, n


class _Disc:
    """Mesh plus the Taylor-Hood bases (velocity P2 vector, pressure P1, scalar P1)."""

    def __init__(self, mesh):
        from skfem import Basis, ElementTriP1, ElementTriP2, ElementVector
        self.mesh = mesh
        self.eu = ElementVector(ElementTriP2())
        self.ep = ElementTriP1()
        self.bu = Basis(mesh, self.eu, intorder=_QUAD)
        self.bp = Basis(mesh, self.ep, intorder=_QUAD)
        self.bc = Basis(mesh, ElementTriP1(), intorder=_QUAD)       # scalar transport
        self.bpsi = Basis(mesh, ElementTriP2(), intorder=_QUAD)     # stream function / potential
        self.Nu, self.Np = self.bu.N, self.bp.N
        self.nv = mesh.p.shape[1]

    def facet_dofs_u(self, f: int):
        """[(dof, component, x, y), ...] for one facet's velocity DOFs (2 vertices + midpoint)."""
        mesh = self.mesh
        n0, n1 = mesh.facets[:, f]
        p0, p1 = mesh.p[:, n0], mesh.p[:, n1]
        mid = 0.5 * (p0 + p1)
        out = []
        for c in (0, 1):
            out.append((int(self.bu.nodal_dofs[c, n0]), c, p0[0], p0[1]))
            out.append((int(self.bu.nodal_dofs[c, n1]), c, p1[0], p1[1]))
            out.append((int(self.bu.facet_dofs[c, f]), c, mid[0], mid[1]))
        return out

    def facet_dofs_scalar(self, basis, f: int):
        mesh = self.mesh
        n0, n1 = mesh.facets[:, f]
        return [int(basis.nodal_dofs[0, n0]), int(basis.nodal_dofs[0, n1])]


def _group_normal(mesh, g: _Group) -> np.ndarray:
    acc = np.zeros(2)
    for f in g.facets:
        _, _, L, n = _facet_geom(mesh, f)
        acc += L * n
    nrm = float(np.hypot(*acc))
    if nrm < 1e-12 * max(1.0, sum(_facet_geom(mesh, f)[2] for f in g.facets)):
        raise EvaluationError("an inlet group's facets do not face a common direction")
    return acc / nrm


def _inlet_profile(mesh, g: _Group) -> Callable[[np.ndarray], np.ndarray]:
    """Profile factor f(x) with mean 1 over the group's (straight) extent."""
    if g.params["profile"] == "uniform":
        return lambda X: np.ones(X.shape[1:])
    pts = np.array([mesh.p[:, n] for f in g.facets for n in mesh.facets[:, f]])
    c = pts.mean(axis=0)
    _, sv, vt = np.linalg.svd(pts - c, full_matrices=False)
    d = vt[0]
    s_raw = (pts - c) @ d
    span = float(s_raw.max() - s_raw.min())
    perp = np.abs((pts - c) @ np.array([-d[1], d[0]]))
    if span <= 0 or float(perp.max()) > 1e-6 * span:
        raise EvaluationError("a parabolic inlet needs a straight edge")
    smin = float(s_raw.min())

    def prof(X):
        s = ((X[0] - c[0]) * d[0] + (X[1] - c[1]) * d[1] - smin) / span
        s = np.clip(s, 0.0, 1.0)
        return 6.0 * s * (1.0 - s)
    return prof


def _velocity_dirichlet(prob: _Problem, D: _Disc) -> dict[int, float]:
    """dof -> value for all inlet and wall facets (walls override inlets)."""
    vals: dict[int, float] = {}
    mesh = D.mesh
    for g in prob.inlets:
        nbar = _group_normal(mesh, g)
        prof = _inlet_profile(mesh, g)
        U = g.params["speed"]
        for f in g.facets:
            for dof, c, x, y in D.facet_dofs_u(f):
                fac = float(prof(np.array([[x], [y]]))[0])
                vals[dof] = -U * fac * nbar[c]
    for g in prob.walls:
        vec = g.params.get("vec", (0.0, 0.0))
        for f in g.facets:
            for dof, c, x, y in D.facet_dofs_u(f):
                vals[dof] = float(vec[c])
    return vals


def _solve_with_dirichlet(K, b, D_idx: np.ndarray, D_val: np.ndarray, what: str) -> np.ndarray:
    from scipy.sparse.linalg import spsolve
    from skfem import condense
    N = K.shape[0]
    x = np.zeros(N)
    if len(D_idx):
        # Shared vertices appear once per facet; duplicates would make condense() subtract
        # the lifting term twice, so reduce to unique DOFs (the last value stated wins).
        D_idx = np.asarray(D_idx, dtype=int)
        rev_idx, rev_pos = np.unique(D_idx[::-1], return_index=True)
        D_val = np.asarray(D_val, dtype=float)[::-1][rev_pos]
        D_idx = rev_idx
        x[D_idx] = D_val
    if len(D_idx) == N:
        return x
    Ki, bi, _, I = condense(K, b, x=x, D=D_idx)
    sol = spsolve(Ki.tocsc(), bi)
    if not np.all(np.isfinite(sol)):
        raise EvaluationError(
            f"{what}: the linear system is singular. Check that the boundary conditions "
            f"constrain the problem (an inlet, a wall or an outlet is missing?)")
    x[I] = sol
    return x


def _slip_facets(prob: _Problem) -> list[int]:
    return sorted({f for g in prob.slips + prob.symmetries for f in g.facets})


def _slip_penalty_matrix(prob: _Problem, D: _Disc):
    """Penalty for u.n = 0 on slip/symmetry facets (tangential stress is natural)."""
    from skfem import BilinearForm, FacetBasis, asm
    from skfem.helpers import dot
    import scipy.sparse as sp
    facets = _slip_facets(prob)
    if not facets:
        return sp.csr_matrix((D.Nu, D.Nu))
    h = max(_facet_geom(D.mesh, f)[2] for f in facets)
    pen = 1.0e8 * prob.mu / h
    fb = FacetBasis(D.mesh, D.eu, facets=facets, intorder=_QUAD)

    @BilinearForm
    def form(u, v, w):
        return pen * dot(u, w.n) * dot(v, w.n)
    return asm(form, fb)


def _outlet_load(prob: _Problem, D: _Disc) -> np.ndarray:
    """Pressure-outlet traction  -p_out n  as a load on the velocity block."""
    from skfem import LinearForm, FacetBasis, asm
    from skfem.helpers import dot
    b = np.zeros(D.Nu)
    for g in prob.outlets:
        p_out = g.params["p"]
        if p_out == 0.0:
            continue
        fb = FacetBasis(D.mesh, D.eu, facets=g.facets, intorder=_QUAD)

        @LinearForm
        def form(v, w, _p=p_out):
            return -_p * dot(w.n, v)
        b += asm(form, fb)
    return b


# ---------------------------------------------------------------------------
# Reynolds number
# ---------------------------------------------------------------------------
def _reynolds(prob: _Problem) -> dict:
    speeds = [abs(g.params["speed"]) for g in prob.inlets]
    speeds += [math.hypot(*g.params["vec"]) for g in prob.walls if "vec" in g.params]   # moving walls
    U = max(speeds) if speeds else 0.0
    length = prob.re_length
    src = prob.re_length_source
    if length is None:
        driving = prob.inlets or [g for g in prob.walls if "vec" in g.params]
        if driving:
            length = max(sum(_facet_geom(prob.mesh, f)[2] for f in g.facets) for g in driving)
            src = "defaulted to the longest inlet / moving-wall extent"
        else:
            length = 0.0
            src = "no inlet, no moving wall and no reynolds_length"
    re = prob.rho * U * length / prob.mu if length else 0.0
    return {"value": float(re), "length_m": float(length), "velocity_ms": float(U),
            "length_source": src}


def _reynolds_gate(prob: _Problem, re: dict, warnings: list[str], steady: bool) -> None:
    opts = prob.options
    warn = _num(opts.get("re_warn", RE_WARN_DEFAULT), "options.re_warn")
    cap = _num(opts.get("re_max", RE_MAX_DEFAULT), "options.re_max")
    if cap > RE_MAX_CEILING:
        raise EvaluationError(f"options.re_max may not exceed {RE_MAX_CEILING:g}")
    if prob.kind in ("navier_stokes", "transient") and prob.re_length is None and re["length_m"] > 0:
        warnings.append(
            f"reynolds_length was not stated; Re uses the longest inlet / moving-wall extent "
            f"({re['length_m']:.4g} m). State it for a meaningful Reynolds number.")
    if re["value"] > cap:
        raise EvaluationError(
            f"Re = {re['value']:.4g} exceeds the hard cap {cap:g}. This 2-D laminar solver does not "
            f"model turbulence or 3-D instability; refusing to report a result.")
    if re["value"] > warn:
        warnings.append(
            f"Re = {re['value']:.4g} exceeds the stated limit {warn:g}"
            + (" for the steady solver: a steady solution may not exist or may be unstable "
               "(real flow can be unsteady, 3-D or turbulent)." if steady
               else ": real flow at this Reynolds number may be 3-D or turbulent."))


# ---------------------------------------------------------------------------
# Post-processing: vorticity, stream function, nodal fields, integrals
# ---------------------------------------------------------------------------
def _vorticity(D: _Disc, u: np.ndarray) -> np.ndarray:
    from skfem import LinearForm, BilinearForm, asm
    from skfem.helpers import dot
    from scipy.sparse.linalg import spsolve

    @BilinearForm
    def mass(p, q, w):
        return p * q

    @LinearForm
    def rhs(q, w):
        g = w['u'].grad
        return (g[1][0] - g[0][1]) * q
    M = asm(mass, D.bp)
    b = asm(rhs, D.bp, u=D.bu.interpolate(u))
    return spsolve(M.tocsc(), b)[D.bp.nodal_dofs[0]]


def _stream_function(D: _Disc, u: np.ndarray, pin_node: int) -> np.ndarray:
    """psi with u = (dpsi/dy, -dpsi/dx): least-squares fit, psi[pin_node] = 0."""
    from skfem import LinearForm, BilinearForm, asm
    from skfem.helpers import dot, grad
    from scipy.sparse.linalg import spsolve

    @BilinearForm
    def lap(p, q, w):
        return dot(grad(p), grad(q))

    @LinearForm
    def rhs(q, w):
        uu = w['u']
        gq = grad(q)
        return -uu[1] * gq[0] + uu[0] * gq[1]
    A = asm(lap, D.bpsi)
    b = asm(rhs, D.bpsi, u=D.bu.interpolate(u))
    from skfem import condense
    pin = np.array([int(D.bpsi.nodal_dofs[0, pin_node])])
    Ai, bi, xi, I = condense(A, b, x=np.zeros(D.bpsi.N), D=pin)
    x = np.zeros(D.bpsi.N)
    x[I] = spsolve(Ai.tocsc(), bi)
    return x[D.bpsi.nodal_dofs[0]]


def _pin_node(prob: _Problem) -> int:
    for g in prob.walls + prob.inlets + prob.slips + prob.symmetries + prob.outlets:
        if g.facets:
            return int(prob.mesh.facets[0, g.facets[0]])
    return 0


def _nodal_velocity(D: _Disc, u: np.ndarray) -> np.ndarray:
    return np.stack([u[D.bu.nodal_dofs[0]], u[D.bu.nodal_dofs[1]]], axis=1)


def _fields(prob: _Problem, D: _Disc, u: np.ndarray, p: np.ndarray) -> dict:
    vel = _nodal_velocity(D, u)
    return {
        "velocity": vel,
        "speed": np.hypot(vel[:, 0], vel[:, 1]),
        "pressure": p[D.bp.nodal_dofs[0]],
        "vorticity": _vorticity(D, u),
        "stream_function": _stream_function(D, u, _pin_node(prob)),
    }


def _funcs():
    from skfem import Functional
    from skfem.helpers import dot

    @Functional
    def flow(w):
        return dot(w['u'], w.n)

    @Functional
    def mean_p(w):
        return w['p']

    @Functional
    def length(w):
        return 0.0 * w['p'] + 1.0

    @Functional
    def scal(w):
        return w['c']

    def _traction(w, comp, mu):
        G = w['u'].grad
        n = w.n
        s = G[comp][0] * n[0] + G[comp][1] * n[1] + G[0][comp] * n[0] + G[1][comp] * n[1]
        return w['p'] * n[comp] - mu * s

    def force(comp, mu):
        @Functional
        def f(w):
            return _traction(w, comp, mu)
        return f

    @Functional
    def diff_flux(w):      # outward diffusive flux  -D dc/dn  (positive = leaving the domain)
        return -(w['c'].grad[0] * w.n[0] + w['c'].grad[1] * w.n[1]) * w['D']

    @Functional
    def adv_flux(w):       # c u.n
        return w['c'] * (w['u'][0] * w.n[0] + w['u'][1] * w.n[1])
    return flow, mean_p, length, force, diff_flux, adv_flux


def _facet_integral(prob: _Problem, D: _Disc, facets: list[int], u, p, c=None):
    """Dict of line integrals over ``facets`` (SI, per unit depth)."""
    from skfem import FacetBasis
    flow, mean_p, length, force, diff_flux, adv_flux = _funcs()
    fbu = FacetBasis(D.mesh, D.eu, facets=facets, intorder=_QUAD)
    fbp = FacetBasis(D.mesh, D.ep, facets=facets, intorder=_QUAD)
    uf, pf = fbu.interpolate(u), fbp.interpolate(p)
    out = {
        "flow": float(flow.assemble(fbu, u=uf)),
        "p_int": float(mean_p.assemble(fbp, p=pf)),
        "length": float(length.assemble(fbp, p=pf)),
        "fx": float(force(0, prob.mu).assemble(fbu, u=uf, p=pf)),
        "fy": float(force(1, prob.mu).assemble(fbu, u=uf, p=pf)),
    }
    if c is not None:
        fbc = FacetBasis(D.mesh, D.bc.elem, facets=facets, intorder=_QUAD)
        cf = fbc.interpolate(c)
        Dd = prob.scalar.diffusivity
        out["c_diff"] = float(diff_flux.assemble(fbc, c=cf, D=Dd))
        out["c_adv"] = float(adv_flux.assemble(fbc, c=cf, u=uf))
    return out


def _check_ids(prob: _Problem, ids, name: str) -> list[int]:
    from .fea import _boundary_facet_set
    try:
        out = [int(i) for i in ids]
    except (TypeError, ValueError):
        raise EvaluationError(f"integrals.{name}: facets must be a list of facet ids") from None
    if not out:
        raise EvaluationError(f"integrals.{name}: no facets given")
    bnd = _boundary_facet_set(prob.mesh)
    for f in out:
        if f not in bnd:
            raise EvaluationError(f"integrals.{name} names facet {f}, which is not a boundary facet")
    return out


def _integrals(prob: _Problem, D: _Disc, u, p, c, re: dict) -> dict:
    """Evaluate every requested integral. Values are SI floats with a unit string."""
    out = {}
    depth = prob.depth
    sc_unit = prob.scalar.unit if prob.scalar else "1"
    for name, spec in prob.integrals.items():
        if not isinstance(spec, dict):
            raise EvaluationError(f"integrals.{name} must be an object with a 'type'")
        typ = str(spec.get("type") or "").lower()
        if typ == "flow_rate":
            ids = _check_ids(prob, spec.get("facets", []), name)
            val = _facet_integral(prob, D, ids, u, p)["flow"] * depth
            out[name] = {"type": typ, "value": val, "unit": "m**3/s",
                         "note": "positive = leaving the domain"}
        elif typ == "pressure_drop":
            a = _facet_integral(prob, D, _check_ids(prob, spec.get("from", []), name), u, p)
            b = _facet_integral(prob, D, _check_ids(prob, spec.get("to", []), name), u, p)
            val = a["p_int"] / a["length"] - b["p_int"] / b["length"]
            out[name] = {"type": typ, "value": val, "unit": "Pa",
                         "note": "length-averaged static pressure, 'from' minus 'to'"}
        elif typ == "force":
            ids = _check_ids(prob, spec.get("facets", []), name)
            r = _facet_integral(prob, D, ids, u, p)
            fx, fy = r["fx"] * depth, r["fy"] * depth
            comp = str(spec.get("component") or "drag").lower()
            d = spec.get("direction")
            ex, ey = prob.flow_direction if d is None else (float(d[0]), float(d[1]))
            nrm = math.hypot(ex, ey)
            ex, ey = ex / nrm, ey / nrm
            val = {"drag": fx * ex + fy * ey, "lift": -fx * ey + fy * ex, "x": fx, "y": fy}.get(comp)
            if val is None:
                raise EvaluationError(f"integrals.{name}: component must be drag, lift, x or y")
            item = {"type": typ, "component": comp, "value": val, "unit": "N",
                    "note": "force of the fluid on the tagged boundary (pressure + viscous)",
                    "components_xy": [fx, fy]}
            ref_u, ref_l = re["velocity_ms"], re["length_m"]
            if ref_u > 0 and ref_l > 0:
                item["coefficient"] = val / (0.5 * prob.rho * ref_u ** 2 * ref_l * depth)
            out[name] = item
        elif typ in ("scalar_flux", "scalar_diffusive_flux", "scalar_advective_flux"):
            if c is None:
                raise EvaluationError(f"integrals.{name}: this problem has no scalar")
            ids = _check_ids(prob, spec.get("facets", []), name)
            r = _facet_integral(prob, D, ids, u, p, c)
            part = {"scalar_flux": r["c_diff"] + r["c_adv"],
                    "scalar_diffusive_flux": r["c_diff"], "scalar_advective_flux": r["c_adv"]}[typ]
            out[name] = {"type": typ, "value": part * depth,
                         "unit": "m**3/s" if sc_unit == "1" else f"({sc_unit})*m**3/s",
                         "note": "outward flux, positive = leaving the domain; diffusive part is -D dc/dn"}
        else:
            raise EvaluationError(
                f"integrals.{name}: unknown type {typ!r} (flow_rate, pressure_drop, force, scalar_flux)")
    return out


# ---------------------------------------------------------------------------
# 1. Potential flow
# ---------------------------------------------------------------------------
def _solve_potential(prob: _Problem, D: _Disc, warnings: list[str]):
    """Laplace equation for the velocity potential phi (P2); u = grad(phi).

    Inlet: dphi/dn = u.n (inflow). Outlet: phi = 0. Wall, slip and symmetry are
    all impermeable (potential flow has no viscosity, so a 'wall' is a slip wall).
    Pressure follows from Bernoulli, referenced to the outlet total pressure.
    """
    from skfem import BilinearForm, LinearForm, FacetBasis, asm, condense
    from skfem.helpers import dot, grad
    from scipy.sparse.linalg import spsolve

    if any("vec" in g.params for g in prob.walls):
        raise EvaluationError("potential flow cannot have a moving wall")
    if prob.walls:
        warnings.append("potential flow is inviscid: walls act as slip walls and carry no shear.")
    bpsi = D.bpsi

    @BilinearForm
    def lap(p, q, w):
        return dot(grad(p), grad(q))
    A = asm(lap, bpsi)
    b = np.zeros(bpsi.N)
    net = 0.0
    for g in prob.inlets:
        prof = _inlet_profile(D.mesh, g)
        U = g.params["speed"]
        fb = FacetBasis(D.mesh, D.bpsi.elem, facets=g.facets, intorder=_QUAD)

        @LinearForm
        def load(v, w, _U=U, _prof=prof):
            return -_U * _prof(w.x) * v
        b += asm(load, fb)
        net += U * sum(_facet_geom(D.mesh, f)[2] for f in g.facets)
    out_dofs = sorted({int(bpsi.nodal_dofs[0, n]) for g in prob.outlets for f in g.facets
                       for n in D.mesh.facets[:, f]} |
                      {int(bpsi.facet_dofs[0, f]) for g in prob.outlets for f in g.facets})
    if not out_dofs:
        if abs(net) > 1e-9 * max(1.0, abs(net)):
            raise EvaluationError("potential flow with an inlet needs an outlet (net inflow is non-zero)")
        out_dofs = [0]                                   # pure Neumann: fix the constant
    Dv = np.array(out_dofs, dtype=int)
    phi = np.zeros(bpsi.N)
    Ai, bi, _, I = condense(A, b, x=phi, D=Dv)
    phi[I] = spsolve(Ai.tocsc(), bi)
    if not np.all(np.isfinite(phi)):
        raise EvaluationError("potential flow: singular system; check inlet/outlet assignment")

    # u = grad(phi), projected onto the continuous P2 vector space.
    @BilinearForm
    def vmass(u, v, w):
        return dot(u, v)

    @LinearForm
    def vrhs(v, w):
        return dot(w['g'], v)
    M = asm(vmass, D.bu)
    rhs = asm(vrhs, D.bu, g=bpsi.interpolate(phi).grad)
    u = spsolve(M.tocsc(), rhs)

    # Bernoulli pressure
    vel = _nodal_velocity(D, u)
    q = 0.5 * prob.rho * np.hypot(vel[:, 0], vel[:, 1]) ** 2
    out_nodes = sorted({int(n) for g in prob.outlets for f in g.facets for n in D.mesh.facets[:, f]})
    if out_nodes:
        p_out = float(np.mean([g.params["p"] for g in prob.outlets]))
        p0 = p_out + float(np.mean(q[out_nodes]))
    else:
        p0 = 0.0
        warnings.append("no outlet: Bernoulli pressure is relative to zero total pressure.")
    p = np.zeros(D.Np)
    p[D.bp.nodal_dofs[0]] = p0 - q
    return u, p, {"converged": True, "method": "direct", "iterations": 1, "history": [],
                  "residual": 0.0}


# ---------------------------------------------------------------------------
# Shared monolithic Taylor-Hood system  [u; p]
# ---------------------------------------------------------------------------
class _Flow:
    """Static pieces of the saddle-point system plus Dirichlet bookkeeping."""

    def __init__(self, prob: _Problem, D: _Disc, warnings: list[str]):
        from skfem import BilinearForm, asm
        from skfem.helpers import ddot, grad, div, dot
        self.prob, self.D = prob, D

        @BilinearForm
        def vlap(u, v, w):
            return ddot(grad(u), grad(v))

        @BilinearForm
        def divf(u, q, w):
            return div(u) * q

        @BilinearForm
        def vmass(u, v, w):
            return dot(u, v)
        self.A = (prob.mu * asm(vlap, D.bu) + _slip_penalty_matrix(prob, D)).tocsr()
        self.B = asm(divf, D.bu, D.bp).tocsr()                  # (Np, Nu)
        self.M = asm(vmass, D.bu).tocsr()
        self.b_out = _outlet_load(prob, D)

        base = _velocity_dirichlet(prob, D)
        self.base_dofs = np.array(sorted(base), dtype=int)
        self.base_vals = np.array([base[d] for d in self.base_dofs], dtype=float)
        self.pin_p: Optional[int] = None
        if not prob.outlets:
            self._check_closed()
            self.pin_p = D.Nu + int(D.bp.nodal_dofs[0, _pin_node(prob)])
            warnings.append("no pressure outlet: pressure is defined up to a constant and is "
                            "reported with zero area-mean.")
        idx = list(self.base_dofs) + ([self.pin_p] if self.pin_p is not None else [])
        self.D_idx = np.array(idx, dtype=int)
        self.free = np.setdiff1d(np.arange(D.Nu + D.Np), self.D_idx)

    def _check_closed(self):
        net = sum(g.params["speed"] * sum(_facet_geom(self.D.mesh, f)[2] for f in g.facets)
                  for g in self.prob.inlets)
        scale = sum(abs(g.params["speed"]) * sum(_facet_geom(self.D.mesh, f)[2] for f in g.facets)
                    for g in self.prob.inlets)
        if abs(net) > 1e-9 * max(scale, 1e-300):
            raise EvaluationError(
                "net inflow is not zero and there is no pressure outlet: an incompressible fluid "
                "cannot enter a closed domain. Add an outlet or balance the inlets.")

    # -- system assembly ------------------------------------------------------
    def system(self, Cu=None):
        from skfem import bmat
        A = self.A if Cu is None else (self.A + Cu)
        return bmat([[A, -self.B.T], [-self.B, None]], "csr")

    def rhs(self, fu: Optional[np.ndarray] = None) -> np.ndarray:
        b = np.zeros(self.D.Nu + self.D.Np)
        b[:self.D.Nu] = self.b_out if fu is None else self.b_out + fu
        return b

    def dirichlet_values(self, scale: float = 1.0) -> np.ndarray:
        vals = self.base_vals * scale
        return np.append(vals, 0.0) if self.pin_p is not None else vals

    def solve(self, K, b, scale: float = 1.0, what: str = "flow") -> np.ndarray:
        return _solve_with_dirichlet(K, b, self.D_idx, self.dirichlet_values(scale), what)

    def split(self, x: np.ndarray):
        return x[:self.D.Nu].copy(), x[self.D.Nu:].copy()

    def lifting(self, scale: float = 1.0) -> np.ndarray:
        x = np.zeros(self.D.Nu + self.D.Np)
        x[self.base_dofs] = self.base_vals * scale
        return x

    def free_residual(self, K, b, x) -> float:
        r = K @ x - b
        return float(np.linalg.norm(r[self.free]))

    def fix_pressure(self, p: np.ndarray) -> np.ndarray:
        """Zero area-mean pressure when no outlet fixes the level."""
        if self.pin_p is None:
            return p
        from skfem import BilinearForm, asm

        @BilinearForm
        def mass(a, b_, w):
            return a * b_
        M = asm(mass, self.D.bp)
        ones = np.ones(self.D.Np)
        return p - float(ones @ (M @ p)) / float(ones @ (M @ ones))

    # -- convective terms -----------------------------------------------------
    def convection(self, wind: np.ndarray):
        """rho (wind . grad) u  as a velocity-block matrix."""
        from skfem import BilinearForm, asm
        from skfem.helpers import dot, mul, grad
        rho = self.prob.rho

        @BilinearForm
        def conv(u, v, w):
            return rho * dot(mul(grad(u), w['wind']), v)
        return asm(conv, self.D.bu, wind=self.D.bu.interpolate(wind))

    def convection_newton(self, wind: np.ndarray):
        """rho (u . grad) wind : the extra Jacobian block of Newton's method."""
        from skfem import BilinearForm, asm
        from skfem.helpers import dot, mul, grad
        rho = self.prob.rho

        @BilinearForm
        def conv2(u, v, w):
            return rho * dot(mul(w['wind'].grad, u), v)
        return asm(conv2, self.D.bu, wind=self.D.bu.interpolate(wind))


def _no_scalar_yet(prob: _Problem):
    if prob.scalar is not None and not _SCALAR_READY:
        raise EvaluationError("passive scalar transport is not available in this build")


_SCALAR_READY = False


# ---------------------------------------------------------------------------
# 2. Stokes flow
# ---------------------------------------------------------------------------
def _solve_stokes(prob: _Problem, D: _Disc, warnings: list[str], deadline: float):
    """Creeping flow: mu laplacian(u) - grad p = 0, div u = 0 (Taylor-Hood P2/P1)."""
    fl = _Flow(prob, D, warnings)
    x = fl.solve(fl.system(), fl.rhs(), what="Stokes flow")
    u, p = fl.split(x)
    p = fl.fix_pressure(p)
    conv = {"converged": True, "method": "direct", "iterations": 1, "history": [], "residual": 0.0}
    return u, p, None, conv, {}


# ---------------------------------------------------------------------------
# 3. Steady Navier-Stokes: Picard (optionally Newton once warmed up)
# ---------------------------------------------------------------------------
def _opt_int(opts: dict, key: str, default: int, lo: int, hi: int) -> int:
    v = opts.get(key, default)
    try:
        iv = int(v)
    except (TypeError, ValueError):
        raise EvaluationError(f"options.{key} must be an integer, got {v!r}") from None
    if not (lo <= iv <= hi):
        raise EvaluationError(f"options.{key} must be in [{lo}, {hi}], got {iv}")
    return iv


def _opt_float(opts: dict, key: str, default: float, lo: float, hi: float) -> float:
    v = _num(opts.get(key, default), f"options.{key}")
    if not (lo < v <= hi):
        raise EvaluationError(f"options.{key} must be in ({lo:g}, {hi:g}], got {v:g}")
    return v


def _solve_ns_steady(prob: _Problem, D: _Disc, warnings: list[str], deadline: float,
                     coupling=None):
    """Steady incompressible Navier-Stokes on Taylor-Hood P2/P1.

    Picard: the convecting velocity is frozen at the previous iterate (linear solve each
    pass). Newton (options.method = "newton"): Picard passes until the relative residual
    is below options.newton_switch (or options.picard_warmup passes), then Newton with
    step-halving. A result that has not met options.tolerance is REFUSED: a
    ConvergenceError is raised carrying the residual history.
    """
    opts = prob.options
    method = str(opts.get("method", "picard")).lower()
    if method not in ("picard", "newton"):
        raise EvaluationError("options.method must be 'picard' or 'newton'")
    tol = _opt_float(opts, "tolerance", 1e-8, 0.0, 1e-2)
    max_iter = _opt_int(opts, "max_iterations", 100, 1, 1000)
    relax = _opt_float(opts, "relaxation", 1.0, 0.0, 1.0)
    switch = _opt_float(opts, "newton_switch", 1e-2, 0.0, 1.0)
    warmup = _opt_int(opts, "picard_warmup", 15, 1, 200)

    fl = _Flow(prob, D, warnings)
    fu = coupling.force(D) if coupling else None
    x = fl.solve(fl.system(), fl.rhs(fu), what="initial Stokes solution")      # start from Stokes

    def evaluate(xv):
        u_ = xv[:D.Nu]
        K = fl.system(fl.convection(u_))
        b = fl.rhs(coupling.force(D) if coupling else None)
        return K, b, fl.free_residual(K, b, xv)

    K, b, r = evaluate(x)
    # Residual scale: the size of the individual momentum terms (viscous, pressure,
    # convective, load), NOT of their sum, which cancels to roundoff on an exact solution.
    u0, p0 = x[:D.Nu], x[D.Nu:]
    fv = fl.free[fl.free < D.Nu]
    scale = float(np.linalg.norm((fl.A @ u0)[fv]) + np.linalg.norm((fl.B.T @ p0)[fv])
                  + np.linalg.norm((fl.convection(u0) @ u0)[fv]) + np.linalg.norm(b[fv]))
    if scale < 1e-300:
        scale = 1.0
    history: list[dict] = []
    converged = False
    used_newton = False
    for it in range(max_iter + 1):
        rel = r / scale
        entry = {"iter": it, "residual": rel, "method": "start" if it == 0 else history[-1].get("next", "picard")}
        if coupling:
            entry["scalar_change"] = coupling.last_change
        history.append(entry)
        if rel <= tol and (coupling is None or coupling.last_change <= tol * 1e3):
            converged = True
            break
        if it == max_iter or time.monotonic() > deadline:
            break
        newton = method == "newton" and (rel < switch or it >= warmup)
        if coupling:
            coupling.update(D, x[:D.Nu])
            K, b, r = evaluate(x)
        if newton:
            J = fl.system(fl.convection(x[:D.Nu]) + fl.convection_newton(x[:D.Nu]))
            delta = _solve_with_dirichlet(J, -(K @ x - b), fl.D_idx, np.zeros(len(fl.D_idx)), "Newton step")
            step = 1.0
            for _ in range(6):
                x_try = x + step * delta
                K_t, b_t, r_t = evaluate(x_try)
                if r_t < r or r_t / scale <= tol:
                    break
                step *= 0.5
            # if no trial reduced the residual the smallest step is kept; the history shows the stall
            history[-1]["next"] = "newton"
            history[-1]["step_length"] = step
            used_newton = True
            change = float(np.linalg.norm(x_try - x) / max(np.linalg.norm(x_try), 1e-300))
            x, K, b, r = x_try, K_t, b_t, r_t
        else:
            x_new = fl.solve(K, b, what="Picard step")
            x_new = (1.0 - relax) * x + relax * x_new
            change = float(np.linalg.norm(x_new - x) / max(np.linalg.norm(x_new), 1e-300))
            x = x_new
            K, b, r = evaluate(x)
            history[-1]["next"] = "picard"
        history[-1]["step"] = change
    for h in history:
        h.pop("next", None)

    if not converged:
        why = ("wall-clock limit reached" if time.monotonic() > deadline
               else f"{max_iter} iterations")
        raise ConvergenceError(
            f"Steady Navier-Stokes did not converge after {len(history) - 1} iterations ({why}): "
            f"relative residual {history[-1]['residual']:.3g}, tolerance {tol:g}. "
            f"No result is reported. Lower the Reynolds number, refine the mesh, use "
            f"options.relaxation < 1, or switch to the transient solver.", history)
    u, p = fl.split(x)
    p = fl.fix_pressure(p)
    conv = {"converged": True, "method": "picard+newton" if used_newton else "picard",
            "iterations": len(history) - 1, "residual": history[-1]["residual"],
            "tolerance": tol, "history": history}
    c = coupling.field if coupling else None
    return u, p, c, conv, {}


# ---------------------------------------------------------------------------
# 5. Passive scalar (temperature / concentration), SUPG-stabilised, optional Boussinesq
# ---------------------------------------------------------------------------
class _ScalarField:
    """One-way (passive) or two-way (Boussinesq) scalar transport on a P1 basis.

        dc/dt + u.grad(c) - div(D grad c) = S

    SUPG: the test function is v + tau u.grad(v), tau = h/(2|u|) (coth Pe - 1/Pe),
    Pe = |u| h / (2 D) (the optimal 1-D value, exact for the model problem).
    Boundary conditions: ``dirichlet`` (value) and ``flux_in`` (-D dc/dn); any facet not
    listed is zero-diffusive-flux (insulated wall, free outflow).
    """

    def __init__(self, prob: _Problem, D: _Disc):
        from skfem import LinearForm, FacetBasis, asm
        self.prob, self.D, self.sp = prob, D, prob.scalar
        self.basis = D.bc
        self.field = np.full(self.basis.N, self.sp.initial, dtype=float)
        dofs, vals = [], []
        for g in self.sp.dirichlet:
            for f in g.facets:
                for d in D.facet_dofs_scalar(self.basis, f):
                    dofs.append(d)
                    vals.append(g.params["value"])
        # inlet facets default to no condition; users state inlet values explicitly
        self.D_idx = np.array(dofs, dtype=int)
        self.D_val = np.array(vals, dtype=float)
        if len(self.D_idx):
            self.field[self.D_idx] = self.D_val
        self.b_flux = np.zeros(self.basis.N)
        for g in self.sp.flux_in:
            fb = FacetBasis(D.mesh, self.basis.elem, facets=g.facets, intorder=_QUAD)

            @LinearForm
            def load(v, w, _q=g.params["value"]):
                return _q * v
            self.b_flux += asm(load, fb)
        self.coupled = self.sp.boussinesq is not None
        self.last_change = float("inf")

    # -- buoyancy ---------------------------------------------------------------
    def force(self, D: _Disc) -> Optional[np.ndarray]:
        """Boussinesq body force  -rho beta (c - c_ref) g  as a load on the velocity block."""
        if not self.coupled:
            return None
        from skfem import LinearForm, asm
        from skfem.helpers import dot
        bq, rho = self.sp.boussinesq, self.prob.rho
        gx, gy = bq["gravity"]

        @LinearForm
        def load(v, w):
            a = -rho * bq["beta"] * (w["c"] - bq["reference"])
            return dot(np.stack([a * gx, a * gy]), v)
        return asm(load, D.bu, c=self.basis.interpolate(self.field))

    # -- discrete operators -------------------------------------------------------
    def _operators(self, u: np.ndarray):
        from skfem import BilinearForm, LinearForm, asm
        from skfem.helpers import dot, grad
        Dd, S = self.sp.diffusivity, self.sp.source
        uf = self.D.bu.interpolate(u)
        hh = self.basis.mesh_parameters()

        def stab(w):
            sp_ = np.sqrt(w["u"][0] ** 2 + w["u"][1] ** 2)
            pe = np.maximum(sp_ * w["h"] / (2.0 * Dd), 1e-6)
            xi = np.where(pe < 1e-3, pe / 3.0, 1.0 / np.tanh(pe) - 1.0 / pe)
            return w["h"] / (2.0 * np.maximum(sp_, 1e-30)) * xi

        @BilinearForm
        def adv_diff(c, v, w):
            uu = w["u"]
            vs = v + stab(w) * dot(uu, grad(v))
            return dot(uu, grad(c)) * vs + Dd * dot(grad(c), grad(v))

        @BilinearForm
        def mass(c, v, w):
            return c * (v + stab(w) * dot(w["u"], grad(v)))

        @LinearForm
        def src(v, w):
            return S * (v + stab(w) * dot(w["u"], grad(v)))
        A = asm(adv_diff, self.basis, u=uf, h=hh)
        M = asm(mass, self.basis, u=uf, h=hh)
        b = asm(src, self.basis, u=uf, h=hh) + self.b_flux
        return A, M, b

    def _solve(self, K, b, what: str) -> np.ndarray:
        return _solve_with_dirichlet(K, b, self.D_idx, self.D_val, what)

    # -- solves -------------------------------------------------------------------
    def solve_steady(self, u: np.ndarray, relax: float = 1.0) -> None:
        A, _, b = self._operators(u)
        new = self._solve(A, b, "scalar transport")
        new = (1.0 - relax) * self.field + relax * new
        rng = max(float(np.ptp(new)), 1e-300)
        self.last_change = float(np.max(np.abs(new - self.field)) / rng)
        self.field = new

    def update(self, D: _Disc, u: np.ndarray) -> None:        # steady Boussinesq coupling
        self.solve_steady(u, relax=self.sp.relax)

    def advance(self, u: np.ndarray, dt: float) -> None:
        A, M, b = self._operators(u)
        K = (M / dt + A).tocsr()
        rhs = (M @ self.field) / dt + b
        new = self._solve(K, rhs, "scalar transport")
        rng = max(float(np.ptp(new)), 1e-300)
        self.last_change = float(np.max(np.abs(new - self.field)) / rng)
        self.field = new

    def numbers(self) -> dict:
        """Prandtl / Rayleigh numbers for a Boussinesq problem (when a length is stated)."""
        if not self.coupled:
            return {}
        nu = self.prob.mu / self.prob.rho
        out = {"prandtl": nu / self.sp.diffusivity}
        vals = [g.params["value"] for g in self.sp.dirichlet]
        if self.prob.re_length and len(vals) >= 2:
            gx, gy = self.sp.boussinesq["gravity"]
            out["rayleigh"] = (math.hypot(gx, gy) * self.sp.boussinesq["beta"] * (max(vals) - min(vals))
                               * self.prob.re_length ** 3 / (nu * self.sp.diffusivity))
        return out


def _make_scalar(prob: _Problem, D: _Disc) -> Optional[_ScalarField]:
    return _ScalarField(prob, D) if prob.scalar else None


# ---------------------------------------------------------------------------
# 4. Transient Navier-Stokes: linearised implicit Euler or BDF2 (monolithic Taylor-Hood)
# ---------------------------------------------------------------------------
def _solve_transient(prob: _Problem, D: _Disc, warnings: list[str], deadline: float):
    """Unsteady incompressible Navier-Stokes.

    Each step solves one linear saddle-point system with the convecting velocity taken from the
    previous step(s): implicit Euler (first order) or BDF2 with extrapolated convection
    (second order). Unconditionally stable for the viscous terms; the step count and the
    wall-clock time are capped, and a run that hits a cap before ``t_end`` is returned as
    ``status: "incomplete"`` with the time reached (never presented as finished).
    """
    opts = prob.options
    if "dt" not in opts or "t_end" not in opts:
        raise EvaluationError("transient needs options.dt and options.t_end (time, e.g. '0.01 s')")
    dt = _q(opts["dt"], "time", "options.dt")
    t_end = _q(opts["t_end"], "time", "options.t_end")
    if dt <= 0 or t_end <= 0 or dt > t_end:
        raise EvaluationError("options.dt and options.t_end must be positive with dt <= t_end")
    scheme = str(opts.get("scheme", "implicit_euler")).lower()
    if scheme not in ("implicit_euler", "bdf2"):
        raise EvaluationError("options.scheme must be 'implicit_euler' or 'bdf2'")
    max_steps = _opt_int(opts, "max_steps", 2000, 1, MAX_STEPS_CEILING)
    n_total = int(math.ceil(t_end / dt - 1e-9))
    ramp = _q(opts.get("inlet_ramp"), "time", "options.inlet_ramp", default=0.0)
    initial = str(opts.get("initial", "rest")).lower()
    if initial not in ("rest", "stokes"):
        raise EvaluationError("options.initial must be 'rest' or 'stokes'")
    snap_every = _opt_int(opts, "snapshot_every", 0, 0, MAX_STEPS_CEILING)
    if snap_every and n_total // snap_every > MAX_SNAPSHOTS:
        raise EvaluationError(
            f"snapshot_every={snap_every} would store {n_total // snap_every} snapshots; the limit is {MAX_SNAPSHOTS}")

    def ramp_at(t: float) -> float:
        if ramp <= 0:
            return 1.0
        s = min(max(t / ramp, 0.0), 1.0)
        return s * s * (3.0 - 2.0 * s)                       # smoothstep

    fl = _Flow(prob, D, warnings)
    sc = _make_scalar(prob, D)
    rho = prob.rho
    stride = max(1, int(math.ceil(min(n_total, max_steps) / MAX_SERIES_POINTS)))
    mesh = D.mesh
    edge = np.hypot(*(mesh.p[:, mesh.facets[0]] - mesh.p[:, mesh.facets[1]]))
    h_min = float(edge.min())

    if initial == "stokes":
        x = fl.solve(fl.system(), fl.rhs(None), scale=ramp_at(0.0), what="initial Stokes state")
        u_n = x[:D.Nu].copy()
    else:
        u_n = fl.lifting(0.0)[:D.Nu]
    u_nm1 = u_n.copy()
    p = np.zeros(D.Np)
    series = {"t": [], "kinetic_energy": [], "max_speed": [], "integrals": {k: [] for k in prob.integrals}}
    snapshots: list[dict] = []
    cfl_max = 0.0
    steps_done = 0
    reason = None
    re_info = _reynolds(prob)

    def record(t, u_, p_):
        series["t"].append(t)
        series["kinetic_energy"].append(float(0.5 * rho * prob.depth * u_ @ (fl.M @ u_)))
        series["max_speed"].append(float(np.max(np.hypot(u_[D.bu.nodal_dofs[0]], u_[D.bu.nodal_dofs[1]]))))
        if prob.integrals:
            vals = _integrals(prob, D, u_, p_, sc.field if sc else None, re_info)
            for k, v in vals.items():
                series["integrals"][k].append(v["value"])

    for n in range(min(n_total, max_steps)):
        if time.monotonic() > deadline:
            reason = "wall-clock limit reached"
            break
        t = (n + 1) * dt
        use_bdf2 = scheme == "bdf2" and n >= 1
        if use_bdf2:
            wind = 2.0 * u_n - u_nm1
            mass_coef, hist = 1.5 * rho / dt, (rho / (2.0 * dt)) * (fl.M @ (4.0 * u_n - u_nm1))
        else:
            wind = u_n
            mass_coef, hist = rho / dt, (rho / dt) * (fl.M @ u_n)
        fu = hist + (sc.force(D) if (sc and sc.coupled) else 0.0)
        Cu = fl.convection(wind) + mass_coef * fl.M
        x = fl.solve(fl.system(Cu), fl.rhs(fu), scale=ramp_at(t), what=f"time step {n + 1}")
        u_nm1, u_n = u_n, x[:D.Nu].copy()
        p = fl.fix_pressure(x[D.Nu:].copy())
        if sc:
            sc.advance(u_n, dt)
        steps_done = n + 1
        cfl_max = max(cfl_max, float(np.max(np.abs(u_n))) * dt / h_min)
        if steps_done % stride == 0 or steps_done == min(n_total, max_steps):
            record(t, u_n, p)
        if snap_every and steps_done % snap_every == 0:
            vel = _nodal_velocity(D, u_n)
            snapshots.append({"t": t, "velocity": vel.tolist(),
                              "pressure": p[D.bp.nodal_dofs[0]].tolist()})
    if reason is None and steps_done < n_total:
        reason = f"step cap reached (options.max_steps = {max_steps})"
    completed = steps_done == n_total
    if steps_done == 0:
        raise EvaluationError(f"transient made no progress ({reason or 'no steps taken'}); "
                              f"raise options.max_seconds or lower the mesh size")
    if not completed:
        warnings.append(f"INCOMPLETE: stopped at t = {steps_done * dt:.6g} s of {t_end:.6g} s "
                        f"({reason}). The fields are the state at the last completed step.")
    if cfl_max > 10:
        warnings.append(f"maximum Courant number {cfl_max:.1f}: the scheme is stable but temporal "
                        f"accuracy is poor; consider a smaller options.dt.")
    conv = {"converged": completed, "method": scheme, "iterations": steps_done, "history": [],
            "residual": 0.0}
    extra = {"transient": {"scheme": scheme, "dt": dt, "t_end": t_end, "steps": steps_done,
                           "t_reached": steps_done * dt, "completed": completed, "reason": reason,
                           "cfl_max": cfl_max, "series_stride": stride},
             "series": series}
    if snapshots:
        extra["snapshots"] = snapshots
    if sc:
        extra.update({"boussinesq": sc.numbers()} if sc.coupled else {})
    if not completed:
        extra["status"] = "incomplete"
    return u_n, p, (sc.field if sc else None), conv, extra


def _solve_stokes_entry(prob: _Problem, D: _Disc, warnings: list[str], deadline: float):
    sc = _make_scalar(prob, D)
    if sc and sc.coupled:
        raise EvaluationError("Boussinesq coupling needs kind 'navier_stokes' or 'transient'")
    u, p, _, conv, extra = _solve_stokes(prob, D, warnings, deadline)
    if sc:
        sc.solve_steady(u)
    return u, p, (sc.field if sc else None), conv, extra


def _solve_ns_entry(prob: _Problem, D: _Disc, warnings: list[str], deadline: float):
    sc = _make_scalar(prob, D)
    u, p, _, conv, extra = _solve_ns_steady(prob, D, warnings, deadline,
                                            coupling=sc if (sc and sc.coupled) else None)
    if sc and not sc.coupled:
        sc.solve_steady(u)
    if sc and sc.coupled:
        extra = dict(extra, boussinesq=sc.numbers())
    return u, p, (sc.field if sc else None), conv, extra


_SOLVERS_INIT = {"stokes": _solve_stokes_entry, "navier_stokes": _solve_ns_entry,
                 "transient": _solve_transient}


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
_UNITS = {"velocity": "m/s", "speed": "m/s", "pressure": "Pa", "vorticity": "1/s",
          "stream_function": "m**2/s"}


def _deadline(prob: _Problem) -> float:
    s = _num(prob.options.get("max_seconds", MAX_SECONDS_DEFAULT), "options.max_seconds")
    if not (0 < s <= MAX_SECONDS_CEILING):
        raise EvaluationError(f"options.max_seconds must be in (0, {MAX_SECONDS_CEILING:g}]")
    return time.monotonic() + s


def solve_cfd(payload: dict) -> dict:
    """Solve a 2-D incompressible laminar flow problem. See the module docstring."""
    prob = _parse_problem(payload)
    D = _Disc(prob.mesh)
    warnings: list[str] = []
    started = time.monotonic()

    re = _reynolds(prob)       # informational for potential flow (no viscosity), gated otherwise
    if prob.kind == "potential":
        u, p, conv = _solve_potential(prob, D, warnings)
        c, extra = None, {}
    else:
        _reynolds_gate(prob, re, warnings, steady=prob.kind in ("navier_stokes",))
        solver = _SOLVERS.get(prob.kind)
        if solver is None:
            raise EvaluationError(f"solver {prob.kind!r} is not available in this build")
        u, p, c, conv, extra = solver(prob, D, warnings, _deadline(prob))

    fields = _fields(prob, D, u, p)
    out = {
        "status": "ok",
        "kind": prob.kind,
        "length_unit": str(payload.get("length_unit") or "m"),
        "nodes": prob.nodes_raw.tolist(),
        "elements": [[int(a), int(b), int(c_)] for a, b, c_ in prob.mesh.t.T],
        "velocity": fields["velocity"].tolist(),
        "speed": fields["speed"].tolist(),
        "pressure": fields["pressure"].tolist(),
        "vorticity": fields["vorticity"].tolist(),
        "stream_function": fields["stream_function"].tolist(),
        "units": dict(_UNITS),
        "reynolds": re,
        "convergence": conv,
        "warnings": warnings,
        "scope": list(SCOPE_LIMITS),
        "depth_m": prob.depth,
        "elapsed_s": round(time.monotonic() - started, 3),
    }
    if c is not None:
        out["scalar"] = np.asarray(c[D.bc.nodal_dofs[0]]).tolist()
        out["units"]["scalar"] = prob.scalar.unit
    out["integrals"] = _integrals(prob, D, u, p, c, re)
    out["inlets"] = _inlet_report(prob, D, u, p, warnings)
    out.update(extra)
    return out


def _inlet_report(prob: _Problem, D: _Disc, u, p, warnings: list[str]) -> list[dict]:
    """Nominal (velocity x length) versus delivered inlet flow per inlet group.

    A uniform inlet is forced to zero at nodes it shares with a no-slip wall, so the
    delivered flow is a little below the nominal one; the difference is reported.
    """
    rep = []
    for i, g in enumerate(prob.inlets):
        L = sum(_facet_geom(D.mesh, f)[2] for f in g.facets)
        nominal = g.params["speed"] * L * prob.depth
        delivered = -_facet_integral(prob, D, g.facets, u, p)["flow"] * prob.depth
        rep.append({"group": i, "nominal_flow": nominal, "delivered_flow": delivered, "unit": "m**3/s"})
        if nominal and abs(delivered - nominal) > 0.02 * abs(nominal) and prob.kind != "transient":
            warnings.append(
                f"inlet {i} delivers {delivered:.4g} m^3/s against a nominal {nominal:.4g}: "
                f"the profile is zeroed where the inlet meets a no-slip wall. Refine the mesh, use a "
                f"parabolic profile, or read the delivered flow from a flow_rate integral.")
    return rep


_SOLVERS: dict[str, Callable] = dict(_SOLVERS_INIT)


# ---------------------------------------------------------------------------
# Worksheet access: cached solves and unit-carrying outputs
# ---------------------------------------------------------------------------
_CACHE: "OrderedDict[str, dict]" = OrderedDict()
_CACHE_MAX = 8
_AUX: dict[int, tuple] = {}       # id(result) -> (result, triangulation, {field: interpolator})


def solve_cached(payload_json: str, who: str = "cfd") -> tuple[dict, Optional[str]]:
    """Solve a JSON payload, memoised by its content (the worksheet re-evaluates often).

    ``payload["output"]`` names the value a worksheet call wants; it is removed before
    hashing, so asking for drag and then lift from one payload solves once. An incomplete
    transient run is refused here: a worksheet never receives a value from an unfinished run.
    """
    if not isinstance(payload_json, str):
        raise EvaluationError(f"{who}() expects a JSON string payload")
    try:
        payload = json.loads(payload_json)
    except json.JSONDecodeError as exc:
        raise EvaluationError(f"{who}(): invalid JSON ({exc.msg} at position {exc.pos})") from None
    if not isinstance(payload, dict):
        raise EvaluationError(f"{who}() expects a JSON object")
    output = payload.pop("output", None)
    key = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
    result = _CACHE.get(key)
    if result is None:
        result = solve_cfd(payload)
        if result.get("status") != "ok":
            t = result.get("transient", {})
            raise EvaluationError(
                f"{who}(): the transient run is incomplete ({t.get('reason')}); no value is reported")
        _CACHE[key] = result
        while len(_CACHE) > _CACHE_MAX:
            _, dropped = _CACHE.popitem(last=False)
            _AUX.pop(id(dropped), None)
    else:
        _CACHE.move_to_end(key)
    return result, output


def output_value(result: dict, output: Optional[str], who: str = "cfd_value") -> tuple[float, Optional[str]]:
    """(value, unit string or None for dimensionless) for a named output of a solved result."""
    names = sorted(result.get("integrals", {}))
    if not output:
        raise EvaluationError(
            f"{who}(): add \"output\" to the payload: 'reynolds', or one of the integral names "
            f"{names} (a force also gives '<name>.coefficient')")
    if output == "reynolds":
        re = result.get("reynolds") or {}
        return float(re.get("value", 0.0)), None
    base, _, part = str(output).partition(".")
    item = result.get("integrals", {}).get(base)
    if item is None:
        raise EvaluationError(f"{who}(): no integral named {base!r}; available: {names}")
    if part == "":
        return float(item["value"]), item["unit"]
    if part == "coefficient" and "coefficient" in item:
        return float(item["coefficient"]), None
    raise EvaluationError(f"{who}(): {output!r} is not available for {base!r}")


def limits() -> dict:
    """Scope and Reynolds limits, for the UI."""
    return {"scope": list(SCOPE_LIMITS), "kinds": list(CFD_KINDS),
            "re_warn_default": RE_WARN_DEFAULT, "re_max_default": RE_MAX_DEFAULT,
            "re_max_ceiling": RE_MAX_CEILING, "max_triangles": MAX_TRIANGLES,
            "max_seconds_default": MAX_SECONDS_DEFAULT, "max_seconds_ceiling": MAX_SECONDS_CEILING,
            "max_steps_ceiling": MAX_STEPS_CEILING}


FIELD_NAMES = ("ux", "uy", "speed", "pressure", "vorticity", "stream_function", "scalar")
_FIELD_UNIT_KEY = {"ux": "velocity", "uy": "velocity", "speed": "speed", "pressure": "pressure",
                   "vorticity": "vorticity", "stream_function": "stream_function", "scalar": "scalar"}


def field_at(result: dict, field: str, x: float, y: float) -> tuple[float, Optional[str]]:
    """Value of a solved field at (x, y), in the result's mesh length unit, linearly interpolated
    between mesh vertices. Returns (NaN, unit) outside the domain (a hole, or beyond the walls),
    so a plot can leave that region out. ``unit`` is a Pint string, or None when dimensionless.
    """
    import matplotlib.tri as mtri

    if field not in FIELD_NAMES:
        raise EvaluationError(f"cfd_at(): unknown field {field!r}; use one of {', '.join(FIELD_NAMES)}")
    if field == "scalar" and "scalar" not in result:
        raise EvaluationError("cfd_at(): this result has no scalar field")
    aux = _AUX.get(id(result))
    if aux is None or aux[0] is not result:
        nodes = np.asarray(result["nodes"], dtype=float)
        tri = mtri.Triangulation(nodes[:, 0], nodes[:, 1], np.asarray(result["elements"], dtype=int))
        aux = (result, tri, {})
        _AUX[id(result)] = aux
    _, tri, interps = aux
    interp = interps.get(field)
    if interp is None:
        if field in ("ux", "uy"):
            z = np.asarray(result["velocity"], dtype=float)[:, 0 if field == "ux" else 1]
        else:
            z = np.asarray(result[field], dtype=float)
        interp = interps[field] = mtri.LinearTriInterpolator(tri, z)
    v = interp(float(x), float(y))
    value = float("nan") if np.ma.is_masked(v) else float(v)
    unit = (result.get("units") or {}).get(_FIELD_UNIT_KEY[field])
    return value, (None if unit in (None, "", "1") else unit)
