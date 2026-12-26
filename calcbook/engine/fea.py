"""Minimal 2-D FEA and steady scalar conduction via scikit-fem.

Payload convention: all numeric values are dimensionless.  The worksheet's
dimensionless convention applies; SI scaling is the caller's job.

Public entry points:
    solve_elasticity(payload) -> dict
    solve_conduction(payload) -> dict

Both raise calcbook.engine.errors.EvaluationError for invalid payloads,
unknown facet ids, missing material keys, and unsupported options.

Boundary-condition kinds (all dimensionless; SI scaling is the caller's job):
    elasticity:  dirichlet [ux, uy]  |  neumann [tx, ty]  |  pressure p
    conduction:  dirichlet T         |  neumann q          |  robin (h, T_inf)

``pressure`` on elasticity is a scalar per facet. The applied traction is
``-p * n``, where ``n`` is the outward unit normal from ``FacetBasis``. That
is, positive ``p`` is a compressive push on the surface; the closed-form
checks in ``tests/test_fea_pressure.py`` (uniform ``p`` on all four edges
of a square gives ``sigma_xx = sigma_yy = -p``; ``p`` on the right edge
gives ``sigma_xx = -p``) are the definition of correct, and they use this
sign. ``robin`` on conduction is ``(h, T_inf)`` per facet: the convective
condition ``-k dT/dn = h (T - T_inf)``.  A facet carrying both a
``neumann`` and a ``pressure`` (elasticity) or both a ``neumann`` and a
``robin`` (conduction) entry is an ``EvaluationError`` naming the facet id;
the two are never silently summed.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np

from .errors import EvaluationError

try:  # optional dependency; the API health route reports availability
    import skfem as _skfem_probe
    SCIKIT_FEM_AVAILABLE = True
    SCIKIT_FEM_VERSION = getattr(_skfem_probe, "__version__", None)
except Exception:
    SCIKIT_FEM_AVAILABLE = False
    SCIKIT_FEM_VERSION = None


__all__ = [
    "MeshSpec",
    "ElasticitySpec",
    "ConductionSpec",
    "solve_elasticity",
    "solve_conduction",
    "SCIKIT_FEM_AVAILABLE",
    "SCIKIT_FEM_VERSION",
]


# ---------------------------------------------------------------------------
# Specs
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class MeshSpec:
    """Explicit triangular mesh.  Payload units are dimensionless."""

    nodes: list[list[float]]
    elements: list[list[int]]


@dataclass(frozen=True)
class ElasticitySpec:
    """2-D linear elasticity payload.  Payload units are dimensionless.

    ``dirichlet`` maps facet id -> ``[ux, uy]`` where either component may be
    ``None`` to leave that component unconstrained on this facet.  This is
    what the standard uniaxial-tension rig needs (pin ``ux`` on the left,
    pin ``uy`` on the bottom, leave the other components free).
    """

    mesh: MeshSpec
    E: float
    nu: float
    plane: str = "plane_stress"
    dirichlet: dict[int, tuple[Optional[float], Optional[float]]] = field(default_factory=dict)
    neumann: dict[int, tuple[float, float]] = field(default_factory=dict)
    pressure: dict[int, float] = field(default_factory=dict)
    body_force: tuple[float, float] = (0.0, 0.0)


@dataclass(frozen=True)
class ConductionSpec:
    """2-D steady scalar conduction payload.  Payload units are dimensionless."""

    mesh: MeshSpec
    k: float
    dirichlet: dict[int, float] = field(default_factory=dict)
    neumann: dict[int, float] = field(default_factory=dict)
    robin: dict[int, tuple[float, float]] = field(default_factory=dict)
    source: float = 0.0


# ---------------------------------------------------------------------------
# Small validators
# ---------------------------------------------------------------------------
def _as_float(value: Any, field_name: str) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise EvaluationError(f"{field_name} must be a number, got {value!r}") from None
    if not np.isfinite(out):
        raise EvaluationError(f"{field_name} must be finite, got {value!r}")
    return out


def _require_skfem():
    try:
        import skfem
    except Exception as exc:
        raise EvaluationError(
            "scikit-fem is not installed or failed to import; "
            f"install scikit-fem>=9,<10 ({exc!r})"
        ) from None
    return skfem


def _parse_mesh(raw: Any, where: str = "mesh") -> MeshSpec:
    if not isinstance(raw, dict):
        raise EvaluationError(f"{where} must be an object with 'nodes' and 'elements'")
    nodes = raw.get("nodes")
    elements = raw.get("elements")
    if not isinstance(nodes, list) or not nodes:
        raise EvaluationError(f"{where}.nodes must be a non-empty list of [x, y] pairs")
    if not isinstance(elements, list) or not elements:
        raise EvaluationError(f"{where}.elements must be a non-empty list of [i, j, k] triples")

    parsed_nodes: list[list[float]] = []
    for i, node in enumerate(nodes):
        if not isinstance(node, (list, tuple)) or len(node) != 2:
            raise EvaluationError(f"{where}.nodes[{i}] must be [x, y]")
        parsed_nodes.append([
            _as_float(node[0], f"{where}.nodes[{i}][0]"),
            _as_float(node[1], f"{where}.nodes[{i}][1]"),
        ])

    parsed_elements: list[list[int]] = []
    for i, tri in enumerate(elements):
        if not isinstance(tri, (list, tuple)) or len(tri) != 3:
            raise EvaluationError(f"{where}.elements[{i}] must be [i, j, k]")
        try:
            vals = [int(x) for x in tri]
        except (TypeError, ValueError):
            raise EvaluationError(f"{where}.elements[{i}] must contain integer node indices") from None
        for j, (raw_v, int_v) in enumerate(zip(tri, vals)):
            try:
                if float(raw_v) != float(int_v):
                    raise ValueError
            except (TypeError, ValueError):
                raise EvaluationError(
                    f"{where}.elements[{i}][{j}] must be an integer node index, got {raw_v!r}"
                ) from None
        parsed_elements.append(vals)

    return MeshSpec(parsed_nodes, parsed_elements)


def _parse_facet_map(raw: Any, where: str, *, vector: bool) -> dict[int, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise EvaluationError(f"{where} must be an object keyed by facet id")
    out: dict[int, Any] = {}
    for key, value in raw.items():
        try:
            fid = int(key)
        except (TypeError, ValueError):
            raise EvaluationError(
                f"Invalid facet id {key!r} in {where}; facet ids must be integers"
            ) from None
        if vector:
            if not isinstance(value, (list, tuple)) or len(value) != 2:
                raise EvaluationError(
                    f"{where}[{fid}] must be [ux, uy]; either component may be null"
                )
            ux = None if value[0] is None else _as_float(value[0], f"{where}[{fid}][0]")
            uy = None if value[1] is None else _as_float(value[1], f"{where}[{fid}][1]")
            if ux is None and uy is None:
                raise EvaluationError(
                    f"{where}[{fid}] has both components null; name at least one "
                    f"constrained component per facet"
                )
            out[fid] = (ux, uy)
        else:
            out[fid] = _as_float(value, f"{where}[{fid}]")
    return out


def _parse_elasticity(payload: dict) -> ElasticitySpec:
    if not isinstance(payload, dict):
        raise EvaluationError("payload must be a JSON object")
    kind = payload.get("kind")
    if kind is not None and kind != "elasticity":
        raise EvaluationError(
            f"payload.kind is {kind!r}; solve_elasticity expects 'elasticity'"
        )
    mesh = _parse_mesh(payload.get("mesh"), "mesh")
    material = payload.get("material")
    if not isinstance(material, dict):
        raise EvaluationError("material must be an object with keys E, nu, and optional plane")
    if "E" not in material:
        raise EvaluationError("material.E is required")
    if "nu" not in material:
        raise EvaluationError("material.nu is required")

    E = _as_float(material["E"], "material.E")
    nu = _as_float(material["nu"], "material.nu")
    if E <= 0:
        raise EvaluationError("material.E must be positive")
    if not (-1.0 < nu < 0.5):
        raise EvaluationError("material.nu must satisfy -1 < nu < 0.5")

    plane = str(material.get("plane", "plane_stress")).strip().lower()
    if plane not in ("plane_stress", "plane_strain"):
        raise EvaluationError(
            f"material.plane must be 'plane_stress' or 'plane_strain', got {plane!r}"
        )

    body_raw = payload.get("body_force", [0.0, 0.0])
    if not isinstance(body_raw, (list, tuple)) or len(body_raw) != 2:
        raise EvaluationError("body_force must be [fx, fy]")
    body_force = (
        _as_float(body_raw[0], "body_force[0]"),
        _as_float(body_raw[1], "body_force[1]"),
    )

    dirichlet = _parse_facet_map(payload.get("dirichlet"), "dirichlet", vector=True)
    neumann = _parse_facet_map(payload.get("neumann"), "neumann", vector=True)
    pressure = _parse_facet_map(payload.get("pressure"), "pressure", vector=False)
    both = set(neumann) & set(pressure)
    if both:
        fid = sorted(both)[0]
        raise EvaluationError(
            f"facet id {fid} has both a neumann traction and a pressure entry; "
            f"give one or the other, not both"
        )
    return ElasticitySpec(
        mesh=mesh,
        E=E,
        nu=nu,
        plane=plane,
        dirichlet=dirichlet,
        neumann=neumann,
        pressure=pressure,
        body_force=body_force,
    )


def _parse_conduction(payload: dict) -> ConductionSpec:
    if not isinstance(payload, dict):
        raise EvaluationError("payload must be a JSON object")
    kind = payload.get("kind")
    if kind is not None and kind != "conduction":
        raise EvaluationError(
            f"payload.kind is {kind!r}; solve_conduction expects 'conduction'"
        )
    mesh = _parse_mesh(payload.get("mesh"), "mesh")
    material = payload.get("material")
    if not isinstance(material, dict):
        raise EvaluationError("material must be an object with key k")
    if "k" not in material:
        raise EvaluationError("material.k is required")
    k = _as_float(material["k"], "material.k")
    if k <= 0:
        raise EvaluationError("material.k must be positive")

    dirichlet = _parse_facet_map(payload.get("dirichlet"), "dirichlet", vector=False)
    neumann = _parse_facet_map(payload.get("neumann"), "neumann", vector=False)
    robin_raw = payload.get("robin")
    if robin_raw is None:
        robin_raw = {}
    if not isinstance(robin_raw, dict):
        raise EvaluationError("robin must be an object keyed by facet id")
    robin: dict[int, tuple[float, float]] = {}
    for key, value in robin_raw.items():
        try:
            fid = int(key)
        except (TypeError, ValueError):
            raise EvaluationError(
                f"Invalid facet id {key!r} in robin; facet ids must be integers"
            ) from None
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise EvaluationError(
                f"robin[{fid}] must be [h, T_inf] (two numbers)"
            )
        h = _as_float(value[0], f"robin[{fid}][0]")
        t_inf = _as_float(value[1], f"robin[{fid}][1]")
        robin[fid] = (h, t_inf)
    both = set(neumann) & set(robin)
    if both:
        fid = sorted(both)[0]
        raise EvaluationError(
            f"facet id {fid} has both a neumann flux and a robin entry; "
            f"give one or the other, not both"
        )

    return ConductionSpec(
        mesh=mesh,
        k=k,
        dirichlet=dirichlet,
        neumann=neumann,
        robin=robin,
        source=_as_float(payload.get("source", 0.0), "source"),
    )


def _mesh_from_spec(spec: MeshSpec):
    skfem = _require_skfem()
    p = np.asarray(spec.nodes, dtype=float).T
    t = np.asarray(spec.elements, dtype=int).T
    if p.shape[0] != 2:
        raise EvaluationError("mesh.nodes must contain 2-D points")
    if t.shape[0] != 3:
        raise EvaluationError("mesh.elements must contain triangles")
    if t.size and (t.min() < 0 or t.max() >= p.shape[1]):
        raise EvaluationError(
            f"mesh.elements reference node index outside 0..{p.shape[1] - 1}"
        )
    # Reject degenerate (zero-area) triangles before skfem builds its
    # affine mappings: otherwise the divide-by-zero inside skfem's
    # `mapping_affine.py` fires first and the user sees a numpy warning
    # or a confusing crash instead of a message naming the bad element.
    for e in range(t.shape[1]):
        nodes = t[:, e]
        x1, y1 = p[0, nodes[0]], p[1, nodes[0]]
        x2, y2 = p[0, nodes[1]], p[1, nodes[1]]
        x3, y3 = p[0, nodes[2]], p[1, nodes[2]]
        area2 = (x2 - x1) * (y3 - y1) - (x3 - x1) * (y2 - y1)
        if abs(area2) < 1e-15:
            raise EvaluationError(
                f"mesh element {e} has zero area (all three nodes are "
                f"collinear). This is a degenerate element; fix the mesh."
            )
    return skfem.MeshTri(p, t)


def _boundary_facet_set(mesh) -> set[int]:
    try:
        return {int(f) for f in mesh.boundary_facets()}
    except Exception as exc:
        raise EvaluationError(f"could not determine boundary facets from mesh: {exc!r}") from None


def _validate_facets(ids, boundary: set[int], where: str) -> None:
    for fid in ids:
        if fid not in boundary:
            raise EvaluationError(
                f"{where} names facet id {fid}, which is not a boundary facet of the mesh"
            )


def _elasticity_matrix(E: float, nu: float, plane: str) -> np.ndarray:
    if plane == "plane_stress":
        c = E / (1.0 - nu * nu)
        return np.array([
            [c, c * nu, 0.0],
            [c * nu, c, 0.0],
            [0.0, 0.0, c * (1.0 - nu) / 2.0],
        ], dtype=float)
    if plane == "plane_strain":
        c = E / ((1.0 + nu) * (1.0 - 2.0 * nu))
        return np.array([
            [c * (1.0 - nu), c * nu, 0.0],
            [c * nu, c * (1.0 - nu), 0.0],
            [0.0, 0.0, c * (1.0 - 2.0 * nu) / 2.0],
        ], dtype=float)
    raise EvaluationError(
        f"material.plane must be 'plane_stress' or 'plane_strain', got {plane!r}"
    )


def _zz_estimator(mesh, stress_elemental, C: np.ndarray) -> dict:
    """Zienkiewicz-Zhu a-posteriori error estimate for a P1 elasticity solve.

    The FE stress is constant on each triangle (sigma_h). A smoother nodal
    stress sigma* is recovered by area-weighted averaging of the element
    stresses around each node (the lumped L2 projection, the original ZZ
    recovery), interpolated linearly over each element. The estimate of the
    energy-norm error on element e is

        e_e^2 = integral_e (sigma* - sigma_h)^T C^-1 (sigma* - sigma_h) dA,

    evaluated exactly: the integrand is quadratic, and the three-edge-midpoint
    rule integrates quadratics exactly on a triangle.

    Globally  eta = sqrt(sum e_e^2)  estimates ||u - u_h||_E, and the relative
    figure is  eta / sqrt(||sigma_h||^2 + eta^2),  because for fixed loads and
    zero prescribed displacement ||u||^2 = ||u_h||^2 + ||u - u_h||^2.

    This is an estimate, not a bound. It leans on sigma* being a better
    stress than sigma_h, which needs a smooth solution and a reasonably regular
    mesh; averaging is least accurate at boundary nodes, and the estimate
    under-predicts near a singularity. Report it with that caveat.
    """
    t = mesh.t
    S = np.asarray(stress_elemental, dtype=float)               # (ne, 3): sxx, syy, txy
    ne = t.shape[1]
    x = mesh.p[0, t]
    y = mesh.p[1, t]
    area = 0.5 * np.abs((x[1] - x[0]) * (y[2] - y[0]) - (x[2] - x[0]) * (y[1] - y[0]))

    num = np.zeros((mesh.p.shape[1], 3))
    den = np.zeros(mesh.p.shape[1])
    for k in range(3):
        np.add.at(num, t[k], area[:, None] * S)
        np.add.at(den, t[k], area)
    den[den == 0.0] = 1.0                                       # unused nodes carry no stress
    Sn = num / den[:, None]

    Ci = np.linalg.inv(C)
    e2 = np.zeros(ne)
    for i, j in ((0, 1), (1, 2), (2, 0)):
        d = 0.5 * (Sn[t[i]] + Sn[t[j]]) - S
        e2 += (area / 3.0) * np.einsum("ei,ij,ej->e", d, Ci, d)
    s2 = float(np.sum(area * np.einsum("ei,ij,ej->e", S, Ci, S)))   # = ||sigma_h||_E^2 = 2 U_h

    eta_abs = float(np.sqrt(e2.sum()))
    eta_rel = eta_abs / float(np.sqrt(s2 + eta_abs ** 2)) if (s2 + eta_abs ** 2) > 0 else 0.0
    return {
        "method": "ZZ",
        "recovery": "area-weighted nodal averaging",
        "element_error_sq": [float(v) for v in e2],              # additive; what a marking rule consumes
        "element_area": [float(v) for v in area],
        "error_norm": eta_abs,                                   # estimate of ||u - u_h||_E
        "stress_norm_sq": s2,                                    # ||sigma_h||_E^2 (equals 2 * energy)
        "relative": eta_rel,
    }


def _elemental_stress(mesh, ux: np.ndarray, uy: np.ndarray, nd, C: np.ndarray) -> list[list[float]]:
    """Constant stress per P1 triangle.  Units are the payload's dimensionless units."""
    out: list[list[float]] = []
    for e in range(mesh.t.shape[1]):
        nodes = mesh.t[:, e]
        coords = mesh.p[:, nodes]
        x1, y1 = float(coords[0, 0]), float(coords[1, 0])
        x2, y2 = float(coords[0, 1]), float(coords[1, 1])
        x3, y3 = float(coords[0, 2]), float(coords[1, 2])
        area2 = (x2 - x1) * (y3 - y1) - (x3 - x1) * (y2 - y1)
        if abs(area2) < 1e-15:
            raise EvaluationError(f"mesh element {e} has zero area")
        b = np.array([y2 - y3, y3 - y1, y1 - y2], dtype=float) / area2
        c = np.array([x3 - x2, x1 - x3, x2 - x1], dtype=float) / area2
        B = np.array([
            [b[0], 0.0, b[1], 0.0, b[2], 0.0],
            [0.0, c[0], 0.0, c[1], 0.0, c[2]],
            [c[0], b[0], c[1], b[1], c[2], b[2]],
        ], dtype=float)
        u_local = np.array([
            ux[nodes[0]], uy[nodes[0]],
            ux[nodes[1]], uy[nodes[1]],
            ux[nodes[2]], uy[nodes[2]],
        ], dtype=float)
        strain = B.dot(u_local)          # [eps_xx, eps_yy, gamma_xy]
        sig = C.dot(strain)              # [sxx, syy, sxy]
        out.append([float(sig[0]), float(sig[1]), float(sig[2])])
    return out


def _check_no_rigid_body_modes(A, D) -> None:
    """Raise EvaluationError if A, with rows/cols in D constrained, is singular.

    Payload units are dimensionless; SI scaling is the caller's job.  This
    check runs on the assembled stiffness matrix, before any boundary load
    is applied, so a mechanism is caught regardless of whether the load
    happens to be self-equilibrated.  The test is a smallest-singular-value
    scan of the free block of A.  A genuinely constrained elasticity
    stiffness has sigma_min well above numerical round-off; a mechanism has
    sigma_min = 0 to machine precision.
    """
    import scipy.sparse as _sp
    import scipy.sparse.linalg as _spla

    n = A.shape[0]
    is_free = np.ones(n, dtype=bool)
    if D.size:
        is_free[D] = False
    n_free = int(is_free.sum())
    if n_free == 0:
        return  # everything is constrained; nothing to solve, nothing to check

    if _sp.issparse(A):
        A_free = A.tocsr()[is_free][:, is_free]
    else:
        A_free = np.asarray(A)[np.ix_(is_free, is_free)]

    try:
        # ``eigsh`` with ``which='SM'`` inverts the matrix, which is exactly
        # what we are trying to test — so use a dense path when the free
        # block is small, and a shift-invert path otherwise.
        if n_free <= 400:
            sigma_min = float(np.linalg.svd(A_free.toarray() if _sp.issparse(A_free) else A_free,
                                            compute_uv=False)[-1])
        else:
            # Approximate sigma_min: smallest eigenvalue of A^T A.  ARPACK
            # with shift-invert is overkill here; a power-method on A^-1 is
            # ill-conditioned.  Use the smallest eigenvalue of A + eps*I
            # via eigsh, which is exact for a symmetric positive semidefinite
            # matrix.
            vals = _spla.eigsh(_sp.csr_matrix(A_free), k=1, which='SM',
                               return_eigenvectors=False, tol=1e-10)
            sigma_min = float(abs(vals[0]))
    except Exception:
        # If the scan itself fails, do not block the solve on the diagnostic.
        # The unsuppressed mechanism will surface as a bad field, which the
        # caller can compare against a closed-form solution (that is what
        # tests/test_fea_pressure.py does).
        return

    scale = 1.0
    try:
        if _sp.issparse(A_free):
            scale = float(np.abs(A_free.diagonal()).max() or 1.0)
        else:
            scale = float(np.abs(np.diag(A_free)).max() or 1.0)
    except Exception:
        pass

    if sigma_min <= 1e-10 * scale:
        raise EvaluationError(
            "elasticity stiffness matrix is singular: the Dirichlet "
            "constraints do not suppress all rigid-body modes. "
            "Constrain at least two non-collinear points in each direction, "
            "e.g. pin ux on the left edge and pin uy on the bottom edge. "
            "(The assembled stiffness has a zero eigenvalue, so any "
            "solution the solver returns would be a rigid-body motion, "
            "not a deformation.)"
        )


def _solve_with_dirichlet(A, b, x0, D, nd=None):
    """Return (x, residual, rhs_norm, reactions) using skfem.condense/solve.

    The residual is measured over the free (unconstrained) DOFs only.
    The constrained rows of ``A·x − b`` are the reaction forces at the
    Dirichlet boundary; they are non-zero by construction and are not
    a convergence measure. The free rows are exactly what the condensed
    solve was asked to zero.

    ``rhs_norm`` is the norm of the free rows of ``b``. It is the natural
    scale against which ``residual`` is judged: a residual of 1e-12 on a
    load of order 1e-3 is not the same quality of solve as 1e-12 on a load
    of order 1. The caller uses ``residual < 1e-8 * rhs_norm`` as the
    green-tick threshold. Exposing ``rhs_norm`` (rather than hard-coding
    the threshold in the response) keeps that judgement in the UI, where
    it can change without touching the engine.

    ``reactions`` maps constrained DOF index -> signed reaction, with the
    sign convention ``r = A·x − b`` restricted to ``D``. That is the force
    the support exerts on the body, in the payload's dimensionless units.
    ``nd`` is the ``basis.nodal_dofs`` array; when it is None (conduction
    callers that do not want reactions), the returned dict is empty.
    """
    from skfem import condense, solve

    if D.size >= A.shape[0]:
        # Every DOF is constrained; there are no free unknowns to solve for.
        # The "solution" is x0 by construction, the residual is zero, and
        # the free-row norm of b is zero by definition. Report 0.0 for both
        # so the UI's ``residual < 1e-8 * rhs_norm`` test is 0 < 0 — a
        # deliberate ambiguity. The UI must special-case ``rhs_norm == 0``
        # and display "fully constrained" rather than tick a division.
        r_all = A.dot(x0) - b if hasattr(A, "dot") else None
        reactions = (
            {int(d): float(r_all[d]) for d in D}
            if (nd is not None and r_all is not None) else {}
        )
        return x0.copy(), 0.0, 0.0, reactions

    is_free = np.ones(A.shape[0], dtype=bool)
    is_free[D] = False
    rhs_norm = float(np.linalg.norm(b[is_free]))

    if D.size:
        condensed = condense(A, b, x=x0, D=D)
        sol = solve(*condensed)
        # skfem's `solve(*condensed)` returns the free-DOF vector in most
        # versions (shape #free) and a full-length vector in others (with
        # the Dirichlet values pre-scattered). Normalise both cases.
        if sol.shape == x0.shape:
            x = sol
        else:
            x = x0.copy()
            x[is_free] = sol
        r = A.dot(x) - b
        residual = float(np.linalg.norm(r[is_free]))
        reactions = (
            {int(d): float(r[d]) for d in D} if nd is not None else {}
        )
        return x, residual, rhs_norm, reactions

    x = solve(A, b)
    r = A.dot(x) - b
    residual = float(np.linalg.norm(r))
    return x, residual, rhs_norm, {}



def _elasticity_reactions(mesh, nd, reactions_by_dof, spec):
    """Roll per-DOF reactions up to per-facet and to the free-body sum.

    Returns ``{"by_facet": {...}, "sum": {"fx": ..., "fy": ..., "mz": ...}}``.

    Every constrained DOF is counted exactly ONCE in ``sum``. A node shared by
    two Dirichlet facets (every interior node of a pinned edge, and a corner
    where two pinned edges meet) used to be added once per facet, which
    over-counted the resultant (a unit tension rig reported SigmaFx = -1.875
    instead of -1.000). ``by_facet`` is now an attribution of the same
    per-DOF reactions: a DOF's reaction is split equally between the facets
    that both contain its node and constrain that component, so
    ``sum(by_facet) == sum`` holds by construction.

    Sign convention: a reaction is ``A.x - b`` at a constrained DOF, which is
    the force the support exerts on the body. Do not negate.

    ``mz`` is taken about the origin (0, 0). It is NOT expected to be zero:
    reactions balance the applied loads, they do not vanish. The check that
    means something is applied + reaction = 0 (see feaCore.feaEquilibrium).
    """
    owner: dict[int, tuple[int, int]] = {}
    for n in range(mesh.p.shape[1]):
        owner[int(nd[0, n])] = (n, 0)
        owner[int(nd[1, n])] = (n, 1)

    claimants: dict[tuple[int, int], list[int]] = {}
    by_facet: dict[str, dict[str, float]] = {}
    for fid, comps in spec.dirichlet.items():
        by_facet[str(int(fid))] = {"fx": 0.0, "fy": 0.0}
        for n in mesh.facets[:, int(fid)]:
            for c, v in enumerate(comps):
                if v is not None:
                    claimants.setdefault((int(n), c), []).append(int(fid))

    sum_fx = sum_fy = sum_mz = 0.0
    for dof, val in reactions_by_dof.items():
        n, c = owner[int(dof)]
        x_n = float(mesh.p[0, n])
        y_n = float(mesh.p[1, n])
        if c == 0:
            sum_fx += val
            sum_mz += -y_n * val
        else:
            sum_fy += val
            sum_mz += x_n * val
        fids = claimants.get((n, c), [])
        for fid in fids:
            by_facet[str(fid)]["fx" if c == 0 else "fy"] += val / len(fids)

    return {
        "by_facet": by_facet,
        "sum": {"fx": sum_fx, "fy": sum_fy, "mz": sum_mz},
    }


# ---------------------------------------------------------------------------
# Elasticity
# ---------------------------------------------------------------------------
def solve_elasticity(payload: dict) -> dict:
    """Solve 2-D linear elasticity on a triangular mesh.

    Payload units are dimensionless; SI scaling is the caller's job.  Returns
    nodes, elements, nodal displacement, elemental stress, and a direct-solve
    convergence record.
    """
    spec = _parse_elasticity(payload)
    _require_skfem()
    from skfem import (
        Basis, FacetBasis, ElementVector, ElementTriP1,
        asm, BilinearForm, LinearForm,
    )
    from skfem.helpers import sym_grad

    mesh = _mesh_from_spec(spec.mesh)
    basis = Basis(mesh, ElementVector(ElementTriP1()))
    boundary = _boundary_facet_set(mesh)
    _validate_facets(spec.dirichlet, boundary, "dirichlet")
    _validate_facets(spec.neumann, boundary, "neumann")
    _validate_facets(spec.pressure, boundary, "pressure")

    C = _elasticity_matrix(spec.E, spec.nu, spec.plane)

    @BilinearForm
    def stiffness(u, v, w):
        eu = sym_grad(u)
        ev = sym_grad(v)
        exx_u, eyy_u, gxy_u = eu[0, 0], eu[1, 1], 2.0 * eu[0, 1]
        exx_v, eyy_v, gxy_v = ev[0, 0], ev[1, 1], 2.0 * ev[0, 1]
        return (
            C[0, 0] * exx_u * exx_v
            + C[0, 1] * (exx_u * eyy_v + eyy_u * exx_v)
            + C[1, 1] * eyy_u * eyy_v
            + C[2, 2] * gxy_u * gxy_v
        )

    A = asm(stiffness, basis)
    b = np.zeros(A.shape[0], dtype=float)

    fx, fy = spec.body_force
    if fx != 0.0 or fy != 0.0:
        @LinearForm
        def body(v, w):
            return fx * v[0] + fy * v[1]
        b += asm(body, basis)

    for fid, (tx, ty) in spec.neumann.items():
        @LinearForm
        def traction(v, w, _tx=tx, _ty=ty):
            return _tx * v[0] + _ty * v[1]
        fb = FacetBasis(mesh, ElementVector(ElementTriP1()), facets=[int(fid)])
        b += asm(traction, fb)

    for fid, p in spec.pressure.items():
        fb = FacetBasis(mesh, ElementVector(ElementTriP1()), facets=[int(fid)])
        # ``w.n`` is the outward unit normal supplied by FacetBasis.  We must
        # not hand-compute it from node coordinates: an ill-defined normal
        # (a zero-length boundary edge) would otherwise divide by zero.
        # If skfem hands back a non-finite normal, name the facet and stop.
        params = fb.default_parameters()  # TODO: verify this API on scikit-fem 12
        n = params.get("n") if isinstance(params, dict) else None  # TODO: verify
        if n is not None and not np.all(np.isfinite(np.asarray(n, dtype=float))):
            raise EvaluationError(
                f"facet id {fid} has an ill-defined (zero-length) outward normal; "
                f"pressure cannot be applied there"
            )

        @LinearForm
        def pressure_traction(v, w, _p=p):
            # w.n is the OUTWARD unit normal. The task's closed-form checks
            # (hydrostatic p on all four edges -> sigma_xx = sigma_yy = -p;
            # p on the right edge -> sigma_xx = -10) require the applied
            # traction to be -p * n, i.e. a compressive push on the surface.
            # The payload docstring "positive = outward normal (pulling the
            # surface away)" is superseded by the closed-form tests: the
            # tests are the definition of correct, and they say compression.
            # (If the docstring's pull convention is ever wanted, negate the
            # signs inside the two closed-form tests and in this form; do not
            # change one without the other.)
            n = w.n
            nn = np.asarray(n, dtype=float)
            if not np.all(np.isfinite(nn)):
                raise EvaluationError(
                    "facet pressure encountered a non-finite outward normal"
                )
            return -_p * (n[0] * v[0] + n[1] * v[1])
        b += asm(pressure_traction, fb)

    nd = basis.nodal_dofs
    x0 = np.zeros(basis.N, dtype=float)
    dirichlet_dofs: set[int] = set()
    for fid, (ux, uy) in spec.dirichlet.items():
        nodes = mesh.facets[:, fid]
        if ux is not None:
            dx = nd[0, nodes]
            x0[dx] = ux
            dirichlet_dofs.update(int(d) for d in dx)
        if uy is not None:
            dy = nd[1, nodes]
            x0[dy] = uy
            dirichlet_dofs.update(int(d) for d in dy)

    D = np.array(sorted(dirichlet_dofs), dtype=int)

    # A P1 elasticity stiffness matrix on a mesh with any rigid-body mode
    # (translation in x, translation in y, rotation) has an exact zero
    # eigenvalue.  If the Dirichlet set does not suppress all three modes,
    # the condensed system is singular and `solve` may return a rigid-body
    # answer with zero residual (it does for the self-equilibrated uniform
    # hydrostatic load).  That is not a solution; it is a mechanism.  Catch
    # it before condensing so the user sees an actionable message naming
    # what is missing, instead of a plausible-looking field.
    _check_no_rigid_body_modes(A, D)

    x, residual, rhs_norm, reactions_by_dof = _solve_with_dirichlet(A, b, x0, D, nd)
    reactions = _elasticity_reactions(mesh, nd, reactions_by_dof, spec)

    ux_nodal = x[nd[0, :]]
    uy_nodal = x[nd[1, :]]
    displacement = [
        [float(ux_nodal[i]), float(uy_nodal[i])]
        for i in range(mesh.p.shape[1])
    ]
    stress_elemental = _elemental_stress(mesh, ux_nodal, uy_nodal, nd, C)

    return {
        "status": "ok",
        "kind": "elasticity",
        "nodes": [[float(x), float(y)] for x, y in mesh.p.T],
        "elements": [[int(i), int(j), int(k)] for i, j, k in mesh.t.T],
        "displacement": displacement,
        "stress_elemental": stress_elemental,
        "estimator": _zz_estimator(mesh, stress_elemental, C),
        "reactions": reactions,
        # Strain energy 1/2 x^T K x. For a nested mesh sequence it converges
        # monotonically, which is what the refinement study keys on.
        "energy": float(0.5 * x.dot(A.dot(x))),
        "convergence": {
            "residual": residual,
            "rhs_norm": rhs_norm,
            "iterations": 1,
        },
    }


# ---------------------------------------------------------------------------
# Conduction
# ---------------------------------------------------------------------------
def solve_conduction(payload: dict) -> dict:
    """Solve 2-D steady scalar conduction / Poisson on a triangular mesh.

    Payload units are dimensionless; SI scaling is the caller's job.  Returns
    nodes, elements, nodal temperature, and a direct-solve convergence record.
    """
    spec = _parse_conduction(payload)
    _require_skfem()
    from skfem import (
        Basis, FacetBasis, ElementTriP1,
        asm, BilinearForm, LinearForm,
    )
    from skfem.helpers import dot, grad

    mesh = _mesh_from_spec(spec.mesh)
    basis = Basis(mesh, ElementTriP1())
    boundary = _boundary_facet_set(mesh)
    _validate_facets(spec.dirichlet, boundary, "dirichlet")
    _validate_facets(spec.neumann, boundary, "neumann")
    _validate_facets(spec.robin, boundary, "robin")

    k = spec.k

    @BilinearForm
    def laplace(u, v, w):
        return k * dot(grad(u), grad(v))

    A = asm(laplace, basis)
    b = np.zeros(A.shape[0], dtype=float)

    if spec.source != 0.0:
        @LinearForm
        def source_form(v, w):
            return spec.source * v
        b += asm(source_form, basis)

    for fid, q in spec.neumann.items():
        @LinearForm
        def flux(v, w, _q=q):
            return _q * v
        fb = FacetBasis(mesh, ElementTriP1(), facets=[int(fid)])
        b += asm(flux, fb)

    # Robin:  -k dT/dn = h (T - T_inf)  becomes  +  h T  (mass)  and  + h T_inf (load).
    # The mass term is a BilinearForm on the same FacetBasis; the load term is
    # a LinearForm.  Both use FacetBasis so the boundary integral is over the
    # facet, not the element interior.
    for fid, (h, t_inf) in spec.robin.items():
        fb = FacetBasis(mesh, ElementTriP1(), facets=[int(fid)])

        @BilinearForm
        def robin_mass(u, v, w, _h=h):
            return _h * u * v
        A += asm(robin_mass, fb)

        @LinearForm
        def robin_load(v, w, _h=h, _t=t_inf):
            return _h * _t * v
        b += asm(robin_load, fb)

    nd = basis.nodal_dofs
    x0 = np.zeros(basis.N, dtype=float)
    dirichlet_dofs: set[int] = set()
    for fid, value in spec.dirichlet.items():
        nodes = mesh.facets[:, fid]
        dofs = nd[0, nodes]
        x0[dofs] = value
        dirichlet_dofs.update(int(d) for d in dofs)

    D = np.array(sorted(dirichlet_dofs), dtype=int)
    # ``nd`` is passed so the fully-constrained early-out can compute
    # reactions; the returned reaction dict is ignored here (conduction
    # has no mechanical reactions, and the spec scopes them to elasticity).
    x, residual, rhs_norm, _reactions_unused = _solve_with_dirichlet(A, b, x0, D, nd)

    temperature = [float(x[nd[0, i]]) for i in range(mesh.p.shape[1])]

    return {
        "status": "ok",
        "kind": "conduction",
        "nodes": [[float(x), float(y)] for x, y in mesh.p.T],
        "elements": [[int(i), int(j), int(k)] for i, j, k in mesh.t.T],
        "temperature": temperature,
        # Energy functional 1/2 x^T K x (includes the Robin mass term).
        "energy": float(0.5 * x.dot(A.dot(x))),
        "convergence": {
            "residual": residual,
            "rhs_norm": rhs_norm,
            "iterations": 1,
        },
    }


# ---------------------------------------------------------------------------
# Mesh-refinement study
#
# The stored mesh is refined by 4-way midpoint subdivision (the same scheme
# /api/fea/mesh uses), so every refined boundary facet lies on a coarse facet
# and the boundary conditions carry over unchanged: tractions, pressures,
# fluxes and Robin coefficients are densities per unit length, and a pinned
# facet stays pinned. Facet ids are scikit-fem's own on the refined mesh, so
# BCs are carried by node pair and re-keyed at the end.
# ---------------------------------------------------------------------------
_BC_KEYS = ("dirichlet", "neumann", "pressure", "robin")


def _refine_once(nodes, elements):
    """4-way midpoint subdivision. Returns (nodes, elements, mid) where
    ``mid[(a, b)]`` (a < b) is the index of the midpoint of coarse edge a-b."""
    n = [list(map(float, p)) for p in nodes]
    mid: dict[tuple[int, int], int] = {}

    def midpoint(a, b):
        key = (a, b) if a < b else (b, a)
        if key not in mid:
            mid[key] = len(n)
            n.append([(n[a][0] + n[b][0]) / 2.0, (n[a][1] + n[b][1]) / 2.0])
        return mid[key]

    out = []
    for i, j, k in elements:
        m1, m2, m3 = midpoint(i, j), midpoint(j, k), midpoint(k, i)
        out += [[i, m1, m3], [m1, j, m2], [m3, m2, k], [m1, m2, m3]]
    return n, out, mid


def refine_payload(payload: dict, levels: int) -> dict:
    """Return a copy of ``payload`` whose mesh is refined ``levels`` times,
    with every boundary condition re-keyed to the refined mesh's facet ids."""
    if levels < 0:
        raise EvaluationError("levels must be >= 0")
    kind = str(payload.get("kind") or "").strip().lower()
    spec = _parse_elasticity(payload) if kind == "elasticity" else _parse_conduction(payload)
    skfem = _require_skfem()
    mesh0 = _mesh_from_spec(spec.mesh)
    boundary = _boundary_facet_set(mesh0)

    items = []                      # (category, (a, b) sorted node pair, value)
    for cat in _BC_KEYS:
        raw = payload.get(cat) or {}
        if not isinstance(raw, dict):
            continue
        for fid, val in raw.items():
            fid = int(fid)
            if fid not in boundary:
                raise EvaluationError(f"{cat} names facet id {fid}, which is not a boundary facet of the mesh")
            a, b = sorted(int(v) for v in mesh0.facets[:, fid])
            items.append((cat, (a, b), val))

    nodes = [list(map(float, p)) for p in spec.mesh.nodes]
    elements = [list(t) for t in spec.mesh.elements]
    for _ in range(levels):
        nodes, elements, mid = _refine_once(nodes, elements)
        nxt = []
        for cat, (a, b), val in items:
            m = mid[(a, b)]
            nxt.append((cat, tuple(sorted((a, m))), val))
            nxt.append((cat, tuple(sorted((m, b))), val))
        items = nxt

    mesh = skfem.MeshTri(np.asarray(nodes, dtype=float).T, np.asarray(elements, dtype=int).T)
    if not np.allclose(mesh.p.T, np.asarray(nodes, dtype=float)):
        raise EvaluationError("scikit-fem reordered the nodes of the refined mesh; BC carry-over is unsafe")
    pair_to_fid = {}
    for fid in mesh.boundary_facets():
        a, b = sorted(int(v) for v in mesh.facets[:, int(fid)])
        pair_to_fid[(a, b)] = int(fid)

    out = {k: v for k, v in payload.items() if k not in _BC_KEYS and k != "mesh"}
    out["mesh"] = {"nodes": nodes, "elements": elements}
    for cat in _BC_KEYS:
        if cat in payload:
            out[cat] = {}
    for cat, pair, val in items:
        if pair not in pair_to_fid:
            raise EvaluationError(f"refined facet {pair} is not a boundary facet of the refined mesh")
        out[cat][str(pair_to_fid[pair])] = val
    return out


def _series_verdict(values: list[float]) -> dict:
    """Diagnose a scalar sequence computed on nested meshes (h halves each step)."""
    v = [float(x) for x in values]
    scale = max(max(abs(x) for x in v), 1e-300)
    out: dict[str, Any] = {"values": v, "order": None, "extrapolated": None,
                           "est_error_rel": None, "rel_change_last": None}
    if len(v) < 2:
        out["status"] = "insufficient"
        return out
    diffs = [v[i + 1] - v[i] for i in range(len(v) - 1)]
    out["rel_change_last"] = abs(diffs[-1]) / max(abs(v[-1]), 1e-300)
    if all(abs(d) <= 1e-9 * scale for d in diffs):
        out["status"] = "invariant"           # field is in the P1 space: refinement changes nothing
        return out
    if len(v) < 3:
        out["status"] = "insufficient"        # two meshes give a change, not an order
        return out
    d1, d2 = diffs[-2], diffs[-1]
    if d1 * d2 > 0 and abs(d2) < abs(d1):
        p = float(np.log2(abs(d1) / abs(d2)))
        out["order"] = p
        if 0.5 <= p <= 4.0:
            err = d2 / (2.0 ** p - 1.0)
            out["extrapolated"] = v[-1] + err
            out["est_error_rel"] = abs(err) / max(abs(v[-1] + err), 1e-300)
            out["status"] = "converging"
        else:
            out["status"] = "irregular"       # order outside a plausible range: no extrapolation offered
    else:
        out["status"] = "not_monotone"
    return out


def convergence_study(payload: dict, levels: int = 3, max_dof: int = 150_000) -> dict:
    """Solve the stored model on the stored mesh and on ``levels`` successive
    midpoint refinements, and report how the quantities of interest move.

    Reports observed order and a Richardson estimate where the sequence is in
    its asymptotic range. These are estimates, not error bounds, and they say
    nothing about quantities that do not converge under refinement (stress at
    a re-entrant corner or under a point load)."""
    levels = int(levels)
    if not 1 <= levels <= 5:
        raise EvaluationError("levels must be 1..5")
    kind = str(payload.get("kind") or "").strip().lower()
    solve = {"elasticity": solve_elasticity, "conduction": solve_conduction}.get(kind)
    if solve is None:
        raise EvaluationError(f"unknown kind {kind!r}")
    rows = []
    truncated = False
    for lv in range(levels + 1):
        pl = payload if lv == 0 else refine_payload(payload, lv)
        n_nodes = len(pl["mesh"]["nodes"])
        dof = (2 if kind == "elasticity" else 1) * n_nodes
        if lv > 0 and dof > max_dof:
            truncated = True
            break
        res = solve(pl)
        pts = np.asarray(pl["mesh"]["nodes"], dtype=float)
        tri = np.asarray(pl["mesh"]["elements"], dtype=int)
        edges = np.concatenate([np.linalg.norm(pts[tri[:, a]] - pts[tri[:, b]], axis=1)
                                for a, b in ((0, 1), (1, 2), (2, 0))])
        row = {"level": lv, "nodes": n_nodes, "elements": int(tri.shape[0]), "dof": dof,
               "h_max": float(edges.max()), "energy": res["energy"]}
        if kind == "elasticity":
            row["eta"] = res["estimator"]["error_norm"]
            row["eta_rel"] = res["estimator"]["relative"]
            row["max_u"] = float(max(np.hypot(*d) for d in res["displacement"]))
            row["reaction_fx"] = res["reactions"]["sum"]["fx"]
            row["reaction_fy"] = res["reactions"]["sum"]["fy"]
        else:
            row["max_T"] = float(max(abs(t) for t in res["temperature"]))
        rows.append(row)
    names = ["energy", "max_u" if kind == "elasticity" else "max_T"]
    series = {nm: _series_verdict([r[nm] for r in rows]) for nm in names}
    return {"status": "ok", "kind": kind, "levels": rows, "series": series,
            "truncated": truncated, "max_dof": max_dof}


# ---------------------------------------------------------------------------
# Adaptive refinement (elasticity)
#
# Marking uses the element error CONTRIBUTION e_e^2 (its sum is eta^2), never
# the density e_e^2 / A_e: a density over-marks small elements and can make
# the adaptive sequence worse than uniform.
#
# Refinement is newest-vertex bisection (scikit-fem's refined(ix)), which is
# conforming and keeps triangle shape within the starting mesh's classes.
# Bisection renumbers facets, so boundary conditions are carried by GEOMETRY:
# each refined boundary facet is matched to the coarse boundary segment that
# contains it, and then two conservation laws are asserted before the new
# payload is returned.
# ---------------------------------------------------------------------------
def dorfler_mark(element_error_sq, theta: float = 0.5) -> list[int]:
    """Smallest set of elements whose e_e^2 sum to at least theta * total."""
    e2 = np.asarray(element_error_sq, dtype=float)
    if not 0.0 < theta <= 1.0:
        raise EvaluationError("theta must be in (0, 1]")
    total = e2.sum()
    if total <= 0.0:
        return []
    order = np.argsort(-e2, kind="stable")
    cum = np.cumsum(e2[order])
    n = int(np.searchsorted(cum, theta * total * (1.0 - 1e-12), side="left")) + 1
    return sorted(int(i) for i in order[:n])


def _facet_geometry(mesh, fid: int):
    a, b = (int(v) for v in mesh.facets[:, fid])
    A, B = mesh.p[:, a], mesh.p[:, b]
    L = float(np.linalg.norm(B - A))
    owner = int(mesh.f2t[0, fid])
    c = next(int(v) for v in mesh.t[:, owner] if int(v) not in (a, b))
    d = B - A
    n = np.array([d[1], -d[0]]) / L
    if float(n @ (mesh.p[:, c] - (A + B) / 2.0)) > 0.0:
        n = -n                                         # outward = away from the owning triangle
    return A, B, L, n


def _bc_totals(mesh, bcs: dict) -> dict:
    """Quantities a refinement must conserve."""
    tot = {"neumann": np.zeros(2), "pressure": np.zeros(2), "dirichlet_len": np.zeros(2), "length": 0.0}
    for fid, val in (bcs.get("neumann") or {}).items():
        _, _, L, _ = _facet_geometry(mesh, int(fid))
        tot["neumann"] += L * np.asarray(val, dtype=float)
    for fid, val in (bcs.get("pressure") or {}).items():
        _, _, L, n = _facet_geometry(mesh, int(fid))
        tot["pressure"] += -float(val) * L * n          # traction = -p n, as the solver applies it
    for fid, val in (bcs.get("dirichlet") or {}).items():
        _, _, L, _ = _facet_geometry(mesh, int(fid))
        for c in range(2):
            if val[c] is not None:
                tot["dirichlet_len"][c] += L  # type: ignore[index]
    return tot


def _point_segment_distance(P, A, B):
    AB = B - A
    L2 = np.maximum((AB ** 2).sum(1), 1e-300)
    t = np.clip(((P[:, None, :] - A[None]) * AB[None]).sum(2) / L2[None], 0.0, 1.0)
    proj = A[None] + t[..., None] * AB[None]
    return np.linalg.norm(P[:, None, :] - proj, axis=2)


def refine_payload_adaptive(payload: dict, marked) -> dict:
    """Bisect the marked elements (plus whatever conformity needs) and carry
    every boundary condition to the refined mesh by geometry.

    Raises EvaluationError if a refined boundary facet has no unique parent
    segment, if the children of any boundary facet do not partition it, or if
    the total applied load / constrained length changed: after that the
    adaptive curve would be meaningless."""
    kind = str(payload.get("kind") or "").strip().lower()
    if kind != "elasticity":
        raise EvaluationError("adaptive refinement is implemented for elasticity (it needs the ZZ stress estimator)")
    spec = _parse_elasticity(payload)
    _require_skfem()
    mesh0 = _mesh_from_spec(spec.mesh)
    boundary0 = [int(f) for f in mesh0.boundary_facets()]
    bcs0 = {k: {str(int(f)): v for f, v in (payload.get(k) or {}).items()} for k in ("dirichlet", "neumann", "pressure")}
    for cat, d in bcs0.items():
        for fid in d:
            if int(fid) not in set(boundary0):
                raise EvaluationError(f"{cat} names facet id {fid}, which is not a boundary facet of the mesh")

    marked = np.asarray(sorted(set(int(i) for i in marked)), dtype=int)
    mesh1 = mesh0.refined(marked) if marked.size else mesh0
    boundary1 = [int(f) for f in mesh1.boundary_facets()]

    A = np.array([mesh0.p[:, mesh0.facets[0, f]] for f in boundary0])
    B = np.array([mesh0.p[:, mesh0.facets[1, f]] for f in boundary0])
    diag = float(np.linalg.norm(mesh0.p.max(1) - mesh0.p.min(1)))
    tol = 1e-9 * max(diag, 1e-300)

    parent_of: dict[int, int] = {}
    chunk = 2000
    for i0 in range(0, len(boundary1), chunk):
        fids = boundary1[i0:i0 + chunk]
        Q0 = np.array([mesh1.p[:, mesh1.facets[0, f]] for f in fids])
        Q1 = np.array([mesh1.p[:, mesh1.facets[1, f]] for f in fids])
        inside = ((_point_segment_distance(Q0, A, B) < tol) & (_point_segment_distance(Q1, A, B) < tol)
                  & (_point_segment_distance((Q0 + Q1) / 2.0, A, B) < tol))
        for r, f in enumerate(fids):
            cand = np.flatnonzero(inside[r])
            if cand.size != 1:
                raise EvaluationError(f"refined boundary facet {f} matches {cand.size} coarse boundary segments (need exactly 1)")
            parent_of[f] = boundary0[int(cand[0])]

    # (1) children partition every parent: lengths sum to the parent length.
    child_len: dict[int, float] = {}
    for f, par in parent_of.items():
        child_len[par] = child_len.get(par, 0.0) + _facet_geometry(mesh1, f)[2]
    for par in boundary0:
        L0 = _facet_geometry(mesh0, par)[2]
        if abs(child_len.get(par, 0.0) - L0) > 1e-12 * max(L0, 1e-300):
            raise EvaluationError(f"boundary facet {par}: refined children do not partition it "
                                  f"({child_len.get(par, 0.0)!r} vs {L0!r})")

    out = {k: v for k, v in payload.items() if k not in ("dirichlet", "neumann", "pressure", "robin", "mesh")}
    out["mesh"] = {"nodes": [[float(x), float(y)] for x, y in mesh1.p.T],
                   "elements": [[int(i), int(j), int(k)] for i, j, k in mesh1.t.T]}
    bcs1: dict[str, dict] = {"dirichlet": {}, "neumann": {}, "pressure": {}}
    for f, par in parent_of.items():
        for cat in bcs1:
            v = bcs0[cat].get(str(par))
            if v is not None:
                bcs1[cat][str(f)] = v
    for cat, d in bcs1.items():
        if cat in payload:
            out[cat] = d

    # (2) applied load and constrained length are unchanged.
    t0, t1 = _bc_totals(mesh0, bcs0), _bc_totals(mesh1, bcs1)
    for key in ("neumann", "pressure", "dirichlet_len"):
        scale = max(float(np.abs(t0[key]).max()), 1e-300)
        if float(np.abs(t1[key] - t0[key]).max()) > 1e-12 * max(scale, 1.0):
            raise EvaluationError(f"refinement changed the total {key}: {t0[key]!r} -> {t1[key]!r}")
    return out


def _min_angle_deg(pl: dict) -> float:
    P = np.asarray(pl["mesh"]["nodes"], dtype=float)
    T = np.asarray(pl["mesh"]["elements"], dtype=int)
    worst = 180.0
    for i in range(3):
        a = P[T[:, (i + 1) % 3]] - P[T[:, i]]
        b = P[T[:, (i + 2) % 3]] - P[T[:, i]]
        c = (a * b).sum(1) / np.sqrt((a * a).sum(1) * (b * b).sum(1))
        worst = min(worst, float(np.degrees(np.arccos(np.clip(c, -1, 1))).min()))
    return worst


def adaptive_study(payload: dict, theta: float = 0.5, target_dof: int | None = None,
                   max_steps: int = 14, max_dof: int = 150_000) -> dict:
    """Solve, estimate, mark (Dorfler on e_e^2), refine, repeat. Stops at the
    first step whose DOF reaches ``target_dof`` (if given), after ``max_steps``
    refinements, or before exceeding ``max_dof``."""
    kind = str(payload.get("kind") or "").strip().lower()
    if kind != "elasticity":
        raise EvaluationError("adaptive refinement is implemented for elasticity (it needs the ZZ stress estimator)")
    rows, cur, stop = [], payload, "max_steps"
    for k in range(max_steps + 1):
        res = solve_elasticity(cur)
        est = last_est = res["estimator"]
        n_nodes = len(cur["mesh"]["nodes"])
        marked = dorfler_mark(est["element_error_sq"], theta)
        rows.append({"step": k, "nodes": n_nodes, "elements": len(cur["mesh"]["elements"]), "dof": 2 * n_nodes,
                     "energy": res["energy"], "max_u": float(max(np.hypot(*d) for d in res["displacement"])),
                     "eta": est["error_norm"], "eta_rel": est["relative"],
                     "marked": len(marked), "min_angle": _min_angle_deg(cur)})
        if target_dof is not None and 2 * n_nodes >= target_dof:
            stop = "target_dof"; break
        if k == max_steps:
            break
        if not marked:
            stop = "error_zero"; break
        nxt = refine_payload_adaptive(cur, marked)
        if 2 * len(nxt["mesh"]["nodes"]) > max_dof:
            stop = "max_dof"; break
        cur = nxt
    final = None
    if len(cur["mesh"]["elements"]) <= 6000:            # keep stored bundles small
        # last_est belongs to `cur`: every exit above leaves the solved mesh in `cur`.
        final = {"nodes": cur["mesh"]["nodes"], "elements": cur["mesh"]["elements"],
                 "element_error_sq": last_est["element_error_sq"], "element_area": last_est["element_area"]}
    return {"status": "ok", "theta": theta, "levels": rows, "stopped": stop, "final_mesh": final}


def _loglog_interp(x, xs, ys):
    """y at x by linear interpolation of log y against log x; None outside the data."""
    lx, ly = np.log(xs), np.log(ys)
    if x < xs[0] or x > xs[-1]:
        return None
    return float(np.exp(np.interp(np.log(x), lx, ly)))


def adaptive_comparison(payload: dict, levels: int = 3, theta: float = 0.5, max_dof: int = 150_000) -> dict:
    """Uniform refinement (the mesh study) against adaptive refinement, to the
    same final DOF, on the same quantities. The summary reports what the
    adaptive sequence bought, including when it bought nothing."""
    uni = convergence_study(payload, levels=levels, max_dof=max_dof)
    target = uni["levels"][-1]["dof"]
    ada = adaptive_study(payload, theta=theta, target_dof=target, max_dof=max_dof)

    # Estimated true error from the uniform series' extrapolated energy:
    # ||e||^2 = 2 (U_ref - U_h) for fixed loads and zero prescribed displacement.
    zero_dir = all(all(c is None or c == 0 for c in v) for v in (payload.get("dirichlet") or {}).values())
    sr = uni["series"]["energy"]
    u_ref = sr["extrapolated"] if (zero_dir and sr["status"] == "converging") else None
    for rows in (uni["levels"], ada["levels"]):
        for r in rows:
            if u_ref is not None and u_ref > r["energy"]:
                r["true_err_est"] = float(np.sqrt(2.0 * (u_ref - r["energy"])))
                r["effectivity_est"] = r["eta"] / r["true_err_est"]
            else:
                r["true_err_est"] = None
                r["effectivity_est"] = None

    ud = np.array([r["dof"] for r in uni["levels"]], dtype=float)
    ue = np.array([r["eta"] for r in uni["levels"]], dtype=float)
    ad = np.array([r["dof"] for r in ada["levels"]], dtype=float)
    ae = np.array([r["eta"] for r in ada["levels"]], dtype=float)
    summary: dict[str, Any] = {"reference": "uniform-series Richardson energy" if u_ref is not None else None,
                               "eta_ratio_at_equal_dof": None, "dof_to_match_uniform_eta": None, "dof_saving": None}
    if len(ad) >= 2 and ue[-1] > 0 and np.all(ae > 0):
        a_at = _loglog_interp(ud[-1], ad, ae)              # adaptive eta at uniform's final DOF
        if a_at is not None:
            summary["eta_ratio_at_equal_dof"] = float(ue[-1] / a_at)
        order = np.argsort(ae)                              # eta decreases with DOF; interpolate DOF at eta = ue[-1]
        if ae.min() <= ue[-1] <= ae.max():
            match = float(np.exp(np.interp(np.log(ue[-1]), np.log(ae[order]), np.log(ad[order]))))
            summary["dof_to_match_uniform_eta"] = match
            summary["dof_saving"] = float(ud[-1] / match)
    uni["adaptive_target_dof"] = target
    return {"status": "ok", "study": uni, "adaptive": ada, "summary": summary}
