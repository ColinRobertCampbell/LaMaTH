"""HTTP routes for the 2-D incompressible fluid solvers (calcbook/engine/cfd.py).

Registered by app.py with ``register(app)``: the routes are added directly to the app, because
include_router() hides them from code that lists ``app.routes`` (the README route-contract test). Scope: steady and transient,
incompressible, Newtonian, laminar, 2-D planar flow; no turbulence, compressible or free-surface
models.

    POST /api/cfd/solve   {payload}                    -> result (200) | error (400) | refused (422)
    POST /api/cfd/plot    {result, kind, options}      -> {image: data URL}
    GET  /api/cfd/limits                               -> scope text and Reynolds / run limits

A steady solve that has not converged is REFUSED with 422 and the residual history, never
returned as a result. User-input errors are 400 with the engine's own message.
"""
from __future__ import annotations

import base64
import logging
from typing import Any

import numpy as np
from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

router = APIRouter()


class CFDSolveRequest(BaseModel):
    payload: dict[str, Any]


class CFDPlotRequest(BaseModel):
    result: dict[str, Any]
    kind: str = "contour"                     # contour | quiver | streamline
    options: dict[str, Any] = Field(default_factory=dict)


def _wants_3d(payload: dict) -> bool:
    dim = str(payload.get("dimension") or "").strip().lower()
    compressible = payload.get("compressible") is True
    if dim not in ("", "2d", "3d") or (dim == "2d" and compressible):
        raise HTTPException(status_code=400, detail="dimension must be '2d' (incompressible) or '3d'")
    return dim == "3d" or compressible


def _solve_3d(payload: dict):
    from ..engine import cfd_3d_adapter as _a3
    from ..engine.errors import EvaluationError
    try:
        return _a3.solve_3d_compressible(payload)
    except _a3.BackendUnavailableError as exc:
        return JSONResponse(status_code=503, content={"status": "error", "detail": str(exc)})
    except _a3.Convergence3DError as exc:
        return JSONResponse(status_code=422, content={
            "status": "error", "detail": str(exc), "log_tail": exc.log_tail,
            "convergence": {"converged": False, "history": exc.history}})
    except EvaluationError as exc:          # includes a missing mesh
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logging.getLogger(__name__).exception("3D CFD solve crashed")
        raise HTTPException(status_code=500, detail=f"3D solve crashed: {exc!r}")


@router.post("/api/cfd/solve")
def api_cfd_solve(req: CFDSolveRequest):
    from ..engine import cfd as _cfd
    from ..engine.errors import EvaluationError

    if _wants_3d(req.payload):
        return _solve_3d(req.payload)
    if "dimension" in req.payload or "compressible" in req.payload:      # dispatch keys only
        req.payload = {k: v for k, v in req.payload.items() if k not in ("dimension", "compressible")}
    kind = str(req.payload.get("kind") or "").strip().lower() or "?"
    try:
        return _cfd.solve_cfd(req.payload)
    except _cfd.ConvergenceError as exc:
        return JSONResponse(status_code=422, content={
            "status": "error", "detail": str(exc),
            "convergence": {"converged": False, "history": exc.history}})
    except EvaluationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except (ValueError, np.linalg.LinAlgError) as exc:
        raise HTTPException(status_code=400, detail=f"{kind} solve failed: {exc}")
    except Exception as exc:
        logging.getLogger(__name__).exception("CFD solve crashed")
        raise HTTPException(status_code=500, detail=f"{kind} solve crashed: {exc!r}")


@router.post("/api/cfd/plot")
def api_cfd_plot(req: CFDPlotRequest):
    from ..engine import cfd_plots as _plots
    if req.result.get("dimension") == "3d":
        raise HTTPException(status_code=400, detail="plot a 3D result by sending result['slice']")
    try:
        png = _plots.render_png(req.result, req.kind, **req.options)
    except _plots.PlotLimitError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except TypeError as exc:          # unexpected option name
        raise HTTPException(status_code=400, detail=f"bad plot options: {exc}")
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=f"not a CFD result (missing {exc})")
    return {"kind": req.kind,
            "image": "data:image/png;base64," + base64.b64encode(png).decode("ascii")}


@router.get("/api/cfd/limits")
def api_cfd_limits():
    from ..engine import cfd as _cfd
    from ..engine import cfd_plots as _plots
    out = _cfd.limits()
    out["plot_limits"] = {k: {n: list(v) for n, v in d.items()} for k, d in _plots.PLOT_LIMITS.items()}
    from ..engine import cfd_3d_adapter as _a3
    out["3d"] = _a3.limits_3d() if _a3.is_available() else {"available": False}
    return out


def _static_text(name: str) -> str:
    from importlib.resources import files
    res = files("calcbook.static").joinpath(name)
    if not res.is_file():
        raise HTTPException(status_code=500, detail=f"{name} is missing from the installed package")
    return res.read_text(encoding="utf-8")


@router.get("/cfd-core.js")
def serve_cfd_core():
    """Shared CFD renderer, loaded by cfd.html and by worksheet.html (cfd(...) blocks)."""
    return Response(_static_text("cfd-core.js"), media_type="application/javascript; charset=utf-8")


@router.get("/cfd", response_class=HTMLResponse)
def serve_cfd(dim: str = "2d"):
    """Standalone page: states the scope limits, meshes a polygon, tags edges, solves, and draws the
    geometry and results. Embedded in the worksheet's CFD modal with ?embed=1."""
    return HTMLResponse(_static_text("cfd3d.html" if dim == "3d" else "cfd.html"))


def register(app) -> None:
    """Add the CFD routes directly to ``app`` (visible to ``app.routes`` introspection)."""
    app.add_api_route("/api/cfd/solve", api_cfd_solve, methods=["POST"])
    app.add_api_route("/api/cfd/plot", api_cfd_plot, methods=["POST"])
    app.add_api_route("/api/cfd/limits", api_cfd_limits, methods=["GET"])
    app.add_api_route("/cfd-core.js", serve_cfd_core, methods=["GET"])
    app.add_api_route("/cfd", serve_cfd, methods=["GET"], response_class=HTMLResponse)
