"""Worksheet functions for the 2-D incompressible fluid solvers.

    cfd_solve("<json payload>")   -> N x 2 matrix [x, |u|] per node, like fea_solve
    cfd_at("<json payload>", "ux", x, y) -> a solved field at a point (NaN outside the domain),
                                     for plot(u(x, y), v(x, y), kind="quiver" | "streamline")
    cfd_value("<json payload>")   -> unit-carrying value named by payload["output"]:
                                     "reynolds", an integral name ("dp", "drag", "q_out"),
                                     or "<force name>.coefficient"
Drag/lift [N], pressure drop [Pa] and flow rate [m^3/s] are per the payload's ``depth``
(default 1 m: per unit depth). One solve is shared by every call with the same payload
(minus its "output"); an unconverged steady solve or an unfinished transient raises.

Registered from evaluator.py with ``register_cfd_functions(APPROVED_FUNCS, register_selector_functions)``.
"""
from __future__ import annotations

import sympy as sp

from . import cfd
from . import cfd_3d_adapter as cfd3d
from .errors import EvaluationError
from .units import ureg


def _f_cfd_solve(payload_json: str) -> sp.Matrix:
    result, _ = cfd.solve_cached(payload_json, "cfd_solve")
    nodes, speed = result["nodes"], result["speed"]
    rows = [(float(n[0]), float(s)) for n, s in zip(nodes, speed)]
    return sp.Matrix(rows) if rows else sp.zeros(0, 2)


def _f_cfd_value(payload_json: str):
    result, output = cfd.solve_cached(payload_json, "cfd_value")
    value, unit = cfd.output_value(result, output, "cfd_value")
    if unit is None:
        return ureg.Quantity(float(value))
    try:
        return ureg.Quantity(float(value), unit.replace("^", "**"))
    except Exception as exc:
        raise EvaluationError(
            f"cfd_value(): cannot attach the unit {unit!r} to {output!r} ({exc}). "
            f"Use K, not an offset unit like degC, for a scalar's unit.") from None


def _f_cfd_at(payload_json: str, field: str, x, y):
    """Solved field at a point, with units: ``cfd_at("{...}", "ux", 1 m, 0.2 m)``.

    ``x``/``y`` are lengths (converted to the payload's ``length_unit``) or bare numbers in that
    unit. Outside the flow domain the value is NaN, which the quiver / streamline plot kinds
    leave out. Fields: ux, uy, speed, pressure, vorticity, stream_function, scalar.
    """
    result, _ = cfd.solve_cached(payload_json, "cfd_at")
    unit_name = result.get("length_unit") or "m"

    def coord(v, what):
        if hasattr(v, "to"):
            try:
                return float(v.to(unit_name).magnitude)
            except Exception:
                raise EvaluationError(f"cfd_at(): {what} must be a length (or a number in {unit_name})") from None
        try:
            return float(v)
        except (TypeError, ValueError):
            raise EvaluationError(f"cfd_at(): {what} must be a length or a number, got {v!r}") from None

    if not isinstance(field, str):
        raise EvaluationError('cfd_at(): the second argument is a field name in quotes, e.g. "ux"')
    value, unit = cfd.field_at(result, field, coord(x, "x"), coord(y, "y"))
    return ureg.Quantity(value) if unit is None else ureg.Quantity(value, unit.replace("^", "**"))


def _f_cfd_solve_3d(payload_json: str) -> sp.Matrix:
    """N x 4 matrix [x, y, z, |u|] per cell centroid (non-dimensional speed)."""
    result, _ = cfd3d.solve_cached_3d(payload_json, "cfd_solve_3d")
    if len(result["elements"]) > 20_000:
        raise EvaluationError("cfd_solve_3d(): over 20000 cells; use cfd_value_3d() instead")
    nodes = result["nodes"]
    rows = [(*(float(sum(nodes[i][k] for i in c) / len(c)) for k in range(3)), float(s))
            for c, s in zip(result["elements"], result["fields"]["speed"])]
    return sp.Matrix(rows) if rows else sp.zeros(0, 4)


def _f_cfd_value_3d(payload_json: str):
    result, output = cfd3d.solve_cached_3d(payload_json, "cfd_value_3d")
    return ureg.Quantity(cfd3d.output_value_3d(result, output, "cfd_value_3d"))


def register_cfd_functions(approved_funcs: dict, register_selector_functions) -> None:
    approved_funcs["cfd_solve"] = _f_cfd_solve
    approved_funcs["cfd_value"] = _f_cfd_value
    approved_funcs["cfd_at"] = _f_cfd_at
    approved_funcs["cfd_solve_3d"] = _f_cfd_solve_3d
    approved_funcs["cfd_value_3d"] = _f_cfd_value_3d
    register_selector_functions(["cfd_solve_3d", "cfd_value_3d"])
    # all take a JSON string literal, which the parser only allows for selector functions
    register_selector_functions(["cfd_solve", "cfd_value", "cfd_at"])
