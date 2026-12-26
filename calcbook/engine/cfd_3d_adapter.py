"""Optional 3-D compressible backend: drives pyHANEU (BSD-3-Clause) as a SEPARATE PROCESS.

pyHANEU is never imported here. It may share this environment or live in its own; override with
    PYHANEU_BIN     path (or name on PATH) of the command-line entry point, default "pyhaneu"
    PYHANEU_PYTHON  alternative: that environment's interpreter, run as ``python -m pyhaneu``

Command line and file formats used (verified against pyBaram, NOT against pyHANEU itself):
    import <mesh.msh|.cgns> <mesh.pbrm>          export <mesh.pbrm> --list-surfaces
    partition <n> <mesh.pbrm> <out.pbrm>         run <mesh.pbrm> <config.ini> --ui none
    export <mesh.pbrm> <soln.pbrs> <out.vtu>

All quantities are non-dimensional: rho_inf = 1, |u_inf| = Mach, p_inf = 1/gamma.

Config values are eval()'d by the solver, so ONLY numbers formatted here and boundary names
matching _NAME may reach the config file. Never copy a payload string into it.
"""
from __future__ import annotations

import csv
import importlib.util
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Optional

import numpy as np

from .errors import EvaluationError

__all__ = ["is_available", "solve_3d_compressible", "limits_3d", "slice_3d", "solve_cached_3d",
           "output_value_3d", "MeshNotFoundError", "BackendUnavailableError", "Convergence3DError"]

SYSTEMS = {"inviscid": "euler", "laminar": "navier-stokes"}
TURBULENCE = {"sa": "rans-sa", "sa-neg": "rans-sa-neg", "sst": "rans-kwsst"}
MESH_FORMATS = (".msh", ".cgns")
BC_TYPES = ("far", "sup-in", "sup-out", "sub-outp", "slip-wall", "adia-wall", "isotherm-wall")
STEADY_STEPPERS = ("lu-sgs", "blu-sgs")
LIMITERS = ("mlp-u1", "mlp-u2", "none")
SCOPE = ["3-D compressible finite-volume solve by the external pyHANEU backend.",
         "Inviscid, laminar, or RANS (Spalart-Allmaras, Menter SST); ideal gas.",
         "Non-dimensional results: free-stream density 1, velocity = Mach, pressure 1/gamma.",
         "Values are cell-centred. Convergence of the residual is not mesh convergence."]
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class MeshNotFoundError(EvaluationError):
    pass


class BackendUnavailableError(EvaluationError):
    pass


class Convergence3DError(EvaluationError):
    def __init__(self, message: str, history: list, log_tail: str = "") -> None:
        super().__init__(message)
        self.history = history
        self.log_tail = log_tail


INSTALL_HINT = ("pyHANEU is not available. Install it in its own conda environment and set "
                "PYHANEU_BIN to its command (or PYHANEU_PYTHON to that environment's python). "
                "See docs/3d-compressible.md.")


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except ValueError:
        return default


def _child_env() -> dict:
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)          # keep the two environments separate
    env.pop("PYTHONHOME", None)
    env.setdefault("OMP_NUM_THREADS", "1")
    if getattr(sys, "frozen", False):
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def _command() -> Optional[list]:
    try:
        python = os.environ.get("PYHANEU_PYTHON")
        if python:
            exe = shutil.which(python)
            if exe:
                probe = subprocess.run(
                    [exe, "-c", "import importlib.util as u,sys;sys.exit(u.find_spec('pyhaneu') is None)"],
                    capture_output=True, timeout=20, env=_child_env())
                if probe.returncode == 0:
                    return [exe, "-m", "pyhaneu"]
            return None
        configured = os.environ.get("PYHANEU_BIN")
        exe = shutil.which(configured or "pyhaneu")
        if exe or configured:
            return [exe] if exe else None
        # same environment / single-folder build: run the solver as a child of ourselves
        for module in ("pyhaneu", "pybaram"):
            if importlib.util.find_spec(module):
                if getattr(sys, "frozen", False):
                    return [sys.executable, "--solver", module]      # see tools/launcher.py
                return [sys.executable, "-m", module]
        return None
    except Exception:
        return None


def is_available() -> bool:
    return _command() is not None


def limits_3d() -> dict:
    return {"available": is_available(), "scope": list(SCOPE),
            "physics": ["inviscid", "laminar", "rans"], "turbulence_models": list(TURBULENCE),
            "mesh_formats": list(MESH_FORMATS), "boundary_types": list(BC_TYPES),
            "steady_steppers": list(STEADY_STEPPERS), "limiters": list(LIMITERS),
            "max_mesh_mb": _env_int("CALCBOOK_3D_MAX_MESH_MB", 200),
            "max_result_cells": _env_int("CALCBOOK_3D_MAX_CELLS", 200_000),
            "max_iterations": _env_int("CALCBOOK_3D_MAX_ITER", 100_000),
            "timeout_s": _env_int("CALCBOOK_3D_TIMEOUT", 3600),
            "max_ranks": _env_int("CALCBOOK_3D_MAX_RANKS", os.cpu_count() or 1)}


# ---- validation -------------------------------------------------------------------------------

def _num(src: dict, key: str, default: Optional[float] = None, *, lo: float = -math.inf,
         hi: float = math.inf, positive: bool = False) -> float:
    value = src.get(key, default)
    if value is None:
        raise EvaluationError(f"3D solve: {key!r} is required")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EvaluationError(f"3D solve: {key!r} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value) or not lo <= value <= hi or (positive and value <= 0):
        raise EvaluationError(f"3D solve: {key!r} is out of range: {value!r}")
    return value


def _obj(src: dict, key: str) -> dict:
    value = src.get(key) or {}
    if not isinstance(value, dict):
        raise EvaluationError(f"3D solve: {key!r} must be an object")
    return value


def _mesh_path(payload: dict) -> Path:
    raw = payload.get("mesh")
    if not isinstance(raw, str) or not raw.strip():
        raise MeshNotFoundError("3D solve: 'mesh' (path to a .msh or .cgns file) is required")
    path = Path(raw).expanduser().resolve()
    root = os.environ.get("CALCBOOK_MESH_ROOT")
    if root and not path.is_relative_to(Path(root).expanduser().resolve()):
        raise EvaluationError("3D solve: the mesh must be inside CALCBOOK_MESH_ROOT")
    if path.suffix.lower() not in MESH_FORMATS:
        raise EvaluationError(f"3D solve: mesh format must be one of {', '.join(MESH_FORMATS)}")
    if not path.is_file():
        raise MeshNotFoundError(f"3D solve: mesh file not found: {raw}")
    if path.stat().st_size > limits_3d()["max_mesh_mb"] * 1024 * 1024:
        raise EvaluationError("3D solve: mesh file is larger than CALCBOOK_3D_MAX_MESH_MB")
    return path


def _validate(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise EvaluationError("3D solve: the payload must be an object")
    caps = limits_3d()
    case: dict[str, Any] = {"mesh": _mesh_path(payload)}
    physics = str(payload.get("physics") or "inviscid").lower()
    model = str(payload.get("turbulence") or "").lower()
    if physics == "rans":
        if model not in TURBULENCE:
            raise EvaluationError(f"3D solve: 'turbulence' must be one of {', '.join(TURBULENCE)}")
        case["system"] = TURBULENCE[model]
    elif physics in SYSTEMS:
        if model not in ("", "none"):
            raise EvaluationError("3D solve: 'turbulence' requires physics = 'rans'")
        case["system"] = SYSTEMS[physics]
    else:
        raise EvaluationError("3D solve: 'physics' must be inviscid, laminar or rans")
    case["physics"] = physics
    case["mach"] = _num(payload, "mach", hi=20.0, positive=True)
    case["aoa"] = math.radians(_num(payload, "aoa_deg", 0.0, lo=-180, hi=180))
    case["gamma"] = _num(payload, "gamma", 1.4, lo=1.01, hi=1.67)
    case["prandtl"] = _num(payload, "prandtl", 0.72, positive=True)
    if physics != "inviscid":
        case["re"] = _num(payload, "reynolds", positive=True)
        case["lref"] = _num(payload, "ref_length", positive=True)    # in mesh units

    bcs = _obj(payload, "boundaries")
    if not bcs:
        raise EvaluationError("3D solve: 'boundaries' must map each mesh boundary label to a type")
    case["bcs"] = {}
    for label, spec in bcs.items():
        name = str(label).lower()
        if not _NAME.match(name):
            raise EvaluationError(f"3D solve: invalid boundary label {label!r} (letters, digits, _)")
        if name in case["bcs"]:
            raise EvaluationError(f"3D solve: duplicate boundary label {name!r}")
        spec = {"type": spec} if isinstance(spec, str) else spec
        if not isinstance(spec, dict) or spec.get("type") not in BC_TYPES:
            raise EvaluationError(f"3D solve: boundary {label!r} type must be one of {', '.join(BC_TYPES)}")
        kind = spec["type"]
        if physics == "inviscid" and kind in ("adia-wall", "isotherm-wall"):
            raise EvaluationError(f"3D solve: {kind} needs a viscous model; use slip-wall")
        values = {}
        if kind == "isotherm-wall":
            values["cptw"] = _num(spec, "cptw", positive=True)
        if kind == "sub-outp":
            values["p"] = _num(spec, "p", positive=True)
        case["bcs"][name] = (kind, values)
    if physics == "rans" and not any(k.endswith("-wall") and k != "slip-wall" for k, _ in case["bcs"].values()):
        raise EvaluationError("3D solve: RANS needs at least one adia-wall or isotherm-wall boundary")

    case["limiter"] = payload.get("limiter", "mlp-u1")
    if case["limiter"] not in LIMITERS:
        raise EvaluationError(f"3D solve: limiter must be one of {', '.join(LIMITERS)}")
    time = _obj(payload, "time")
    mode = str(time.get("mode") or "steady").lower()
    case["mode"] = mode
    if mode == "steady":
        case["max_iter"] = int(_num(time, "max_iterations", 5000, lo=1, hi=caps["max_iterations"]))
        case["tol"] = _num(time, "tolerance", 1e-4, lo=1e-14, hi=0.5)
        case["cfl"] = _num(time, "cfl", 5.0, hi=1000.0, positive=True)
        case["stepper"] = time.get("stepper", "lu-sgs")
        if case["stepper"] not in STEADY_STEPPERS:
            raise EvaluationError(f"3D solve: steady stepper must be one of {', '.join(STEADY_STEPPERS)}")
    elif mode == "unsteady":
        if physics == "rans":
            raise EvaluationError("3D solve: this adapter supports RANS in steady mode only")
        case["t_end"] = _num(time, "t_end", positive=True)
        case["cfl"] = _num(time, "cfl", 0.9, hi=2.0, positive=True)
    else:
        raise EvaluationError("3D solve: time.mode must be 'steady' or 'unsteady'")
    case["ranks"] = int(_num(payload, "ranks", 1, lo=1, hi=caps["max_ranks"]))
    return case


_FIX_MESH = ('In Gmsh add Physical Volume("fluid") and one named Physical Surface per boundary, '
             're-mesh in 3D and export again (see docs/3d-compressible.md).')
_PHYS = re.compile(r'^(\d+)[ \t]+(\d+)[ \t]+"(.*)"[ \t]*$', re.M)


def _prepare_msh(path: Path, work: Path) -> tuple:
    """(mesh to import, warning or None). The solver needs a physical volume named "fluid":
    a mesh with exactly one differently-named volume is renamed in a temporary copy."""
    if path.suffix.lower() != ".msh":
        return path, None
    text = path.read_text(encoding="utf-8", errors="surrogateescape")
    section = re.search(r"^\$PhysicalNames\s*$(.*?)^\$EndPhysicalNames", text, re.M | re.S)
    names = list(_PHYS.finditer(text, section.start(1), section.end(1))) if section else []
    if any(m[3].lower() == "fluid" for m in names):
        return path, None
    volumes = [m for m in names if m[1] == "3"]
    if not volumes:
        raise EvaluationError(f"3D solve: the mesh has no physical volume. {_FIX_MESH}")
    if len(volumes) > 1:
        found = ", ".join(m[3] for m in volumes)
        raise EvaluationError(f"3D solve: several physical volumes ({found}); name one 'fluid'. {_FIX_MESH}")
    old = volumes[0]
    copy = work / "input.msh"
    copy.write_text(text[:old.start(3)] + "fluid" + text[old.end(3):],
                    encoding="utf-8", errors="surrogateescape")
    return copy, f"Physical volume '{old[3]}' was treated as the fluid region."


# ---- config -----------------------------------------------------------------------------------

def _config(case: dict) -> str:
    g, mach, aoa = case["gamma"], case["mach"], case["aoa"]
    free = {"rho": 1.0, "u": mach * math.cos(aoa), "v": 0.0, "w": mach * math.sin(aoa), "p": 1.0 / g}
    const = {"gamma": g, "Pr": case["prandtl"], "Prt": 0.9}
    if case["physics"] != "inviscid":
        const["mu"] = mach * case["lref"] / case["re"]
    if case["system"].startswith("rans-sa"):
        free["nut"] = 4.0 * const["mu"]
    elif case["system"] == "rans-kwsst":
        free["k"] = 0.01 * mach ** 2 / case["re"]
        free["omega"] = mach / case["lref"]

    def section(name: str, items: dict) -> str:
        return f"[{name}]\n" + "".join(
            f"{k} = {v!r}\n" if isinstance(v, float) else f"{k} = {v}\n" for k, v in items.items()) + "\n"

    solver = {"system": case["system"], "order": 2, "limiter": case["limiter"], "riemann-solver": "roem"}
    if case["limiter"] == "mlp-u2":
        solver["u2k"] = 5.0
    if case["physics"] != "inviscid":
        solver["viscosity"] = "constant"
    if case["mode"] == "steady":
        time = {"mode": "steady", "controller": "cfl", "cfl": case["cfl"], "stepper": case["stepper"],
                "max-iter": case["max_iter"], "tolerance": case["tol"]}
        writer = {"name": "out-{n}", "iter-out": case["max_iter"]}
    else:
        time = {"controller": "cfl", "stepper": "tvd-rk3", "time": f"0, {case['t_end']!r}",
                "cfl": case["cfl"]}
        writer = {"name": "out-{t:.8f}", "dt-out": case["t_end"]}
    text = section("backend-cpu", {"multi-thread": "single"}) + section("constants", const)
    text += section("solver", solver) + section("solver-time-integrator", time)
    text += section("soln-ics", free)
    for name, (kind, values) in case["bcs"].items():
        extra = dict(free) if kind in ("far", "sup-in") else dict(values)
        text += section(f"soln-bcs-{name}", {"type": kind, **extra})
    text += section("soln-plugin-writer", writer) + section("soln-plugin-stats", {"flushsteps": 1})
    return text


# ---- process handling -------------------------------------------------------------------------

def _tail(path: Path, limit: int = 4000) -> str:
    if not path.is_file():
        return ""
    with open(path, "rb") as fh:
        fh.seek(max(0, path.stat().st_size - limit))
        return fh.read().decode("utf-8", "replace")


def _run(argv: list, cwd: Path, log: Path, timeout: float) -> None:
    with open(log, "wb") as out:
        try:
            # A pipe, not DEVNULL: Windows reports NUL as a terminal, and the solver then
            # imports the Unix-only termios module.
            proc = subprocess.Popen(argv, cwd=cwd, env=_child_env(), stdin=subprocess.PIPE,
                                    stdout=out, stderr=subprocess.STDOUT,
                                    start_new_session=(os.name == "posix"))
        except OSError as exc:
            raise BackendUnavailableError(f"{INSTALL_HINT} ({exc})") from None
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)          # also stops MPI children
            else:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
            proc.wait()
            raise
        finally:
            proc.stdin.close()
    if code != 0:
        raise EvaluationError(f"pyHANEU failed (exit {code}): {_tail(log, 1500)}")


def _history(path: Path) -> list:
    """Density-residual history (normalised by the first iteration) from the stats plugin."""
    if not path.is_file():
        return []
    out = []
    with open(path, newline="") as fh:
        for row in csv.DictReader(fh):
            try:
                item = {"iteration": int(float(row["iter"])), "residual": float(row["rho"])}
            except (KeyError, TypeError, ValueError):
                continue
            if out and out[-1]["iteration"] == item["iteration"]:    # final row is written twice
                out.pop()
            out.append(item)
    return out


def _json_history(history: list) -> list:
    return [{**h, "residual": h["residual"] if math.isfinite(h["residual"]) else None} for h in history]


# ---- result parsing ---------------------------------------------------------------------------

_DTYPES = {"Float32": "<f4", "Float64": "<f8", "Int32": "<i4", "Int64": "<i8", "UInt8": "u1"}
_VTK_NODES = {10: 4, 12: 8, 13: 6, 14: 5}          # tet, hex, prism, pyramid


def _read_vtu(path: Path) -> tuple:
    """Reader for the solver's raw-appended .vtu (UInt32 block headers, cell data)."""
    blob = path.read_bytes()
    marker = b'<AppendedData encoding="raw">'
    cut = blob.find(marker)
    if cut < 0:
        raise EvaluationError("pyHANEU export is not a raw-appended .vtu file")
    header = blob[:cut].decode("utf-8", "replace")
    start = blob.index(b"_", cut + len(marker)) + 1
    arrays: dict[str, np.ndarray] = {}
    for tag in re.findall(r"<DataArray [^>]*>", header):
        attr = dict(re.findall(r'(\w+)="([^"]*)"', tag))
        at = start + int(attr["offset"])
        size = int(np.frombuffer(blob, "<u4", 1, at)[0])
        dtype = np.dtype(_DTYPES[attr["type"]])
        data = np.frombuffer(blob, dtype, size // dtype.itemsize, at + 4)
        ncomp = int(attr.get("NumberOfComponents") or 1)
        arrays[attr.get("Name") or "points"] = data.reshape(-1, ncomp) if ncomp > 1 else data
    types, offsets, conn = arrays.pop("types"), arrays.pop("offsets"), arrays.pop("connectivity")
    points = arrays.pop("points")
    if any(int(t) not in _VTK_NODES for t in np.unique(types)):
        raise EvaluationError("pyHANEU export contains non-3D cells")
    cells = [c.tolist() for c in np.split(conn, offsets[:-1])]
    return points.astype(float), cells, types, arrays


_EDGES = {10: ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)),
          12: ((0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)),
          13: ((0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)),
          14: ((0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (1, 4), (2, 4), (3, 4))}


def slice_3d(result: dict, axis: str = "y", value: Optional[float] = None) -> dict:
    """Planar cut as a 2-D result that cfd_plots.render_png() accepts (contour/quiver/streamline).

    Cell values are averaged to the nodes, then interpolated linearly along the cut edges.
    """
    if axis not in ("x", "y", "z"):
        raise EvaluationError("slice: axis must be x, y or z")
    k = "xyz".index(axis)
    keep = [i for i in range(3) if i != k]
    pts = np.asarray(result["nodes"], dtype=float)
    lo, hi = pts[:, k].min(), pts[:, k].max()
    value = float((lo + hi) / 2 if value is None else value)
    f = result["fields"]
    cellvals = np.column_stack([np.asarray(f["velocity"], float), f["pressure"], f["speed"], f["mach"]])
    acc, count = np.zeros((len(pts), cellvals.shape[1])), np.zeros(len(pts))
    for i, cell in enumerate(result["elements"]):
        acc[cell] += cellvals[i]
        count[cell] += 1
    nodal = acc / np.maximum(count, 1)[:, None]
    tol = 1e-9 * max(float(np.ptp(pts, axis=0).max()), 1.0)
    dist = pts[:, k] - value
    dist[np.abs(dist) < tol] = 0.0
    index: dict[tuple, int] = {}
    xy, vals, tris = [], [], []
    for cell, ctype in zip(result["elements"], result["cell_types"]):
        d = dist[cell]
        if (d < 0).all() or (d >= 0).all():
            continue
        poly = {}
        for a, b in _EDGES[ctype]:
            i, j = cell[a], cell[b]
            if (dist[i] < 0) == (dist[j] < 0):
                continue
            t = dist[i] / (dist[i] - dist[j])
            p = (pts[i] + t * (pts[j] - pts[i]))[keep]
            key = tuple(np.round(p / tol).astype(np.int64))
            if key not in index:
                index[key] = len(xy)
                xy.append(p)
                vals.append(nodal[i] + t * (nodal[j] - nodal[i]))
            poly[index[key]] = p
        if len(poly) < 3:
            continue
        ids = list(poly)
        ring = np.array([poly[i] for i in ids])
        rel = ring - ring.mean(axis=0)
        order = [ids[i] for i in np.argsort(np.arctan2(rel[:, 1], rel[:, 0]))]
        tris += [[order[0], order[m], order[m + 1]] for m in range(1, len(order) - 1)]
    if not tris:
        raise EvaluationError(f"slice: the plane {axis} = {value:g} does not cut the mesh")
    v = np.array(vals)
    return {"kind": "slice", "axis": axis, "value": value, "nodes": np.array(xy).tolist(),
            "elements": tris, "velocity": v[:, keep].tolist(), "pressure": v[:, 3].tolist(),
            "speed": v[:, 4].tolist(), "mach": v[:, 5].tolist(), "axis_names": ["xyz"[i] for i in keep], "length_unit": result.get("length_unit", "m"), "units": {}}


# ---- solve ------------------------------------------------------------------------------------

_SLOTS = threading.BoundedSemaphore(_env_int("CALCBOOK_3D_CONCURRENCY", 1))


def solve_3d_compressible(payload: dict) -> dict:
    base = _command()
    if base is None:
        raise BackendUnavailableError(INSTALL_HINT)
    case = _validate(payload)
    cut = _obj(payload, "slice")
    cut_value = None if cut.get("value") is None else _num(cut, "value")
    caps = limits_3d()
    with _SLOTS, tempfile.TemporaryDirectory(prefix="calcbook3d-") as tmp:
        work = Path(tmp)
        log, stats = work / "solver.log", work / "stats.csv"
        mesh = work / "mesh.pbrm"
        source, note = _prepare_msh(case["mesh"], work)
        try:
            _run(base + ["import", str(source), str(mesh)], work, log, caps["timeout_s"])
            _run(base + ["export", str(mesh), "--list-surfaces"], work, log, caps["timeout_s"])
            found = {ln.strip() for ln in _tail(log, 1 << 16).splitlines() if _NAME.match(ln.strip())}
            missing, extra = found - set(case["bcs"]), set(case["bcs"]) - found
            if missing or extra:
                raise EvaluationError(f"3D solve: boundary labels do not match the mesh; "
                                      f"missing {sorted(missing)}, unknown {sorted(extra)}")
            prefix: list = []
            run_mesh = mesh
            if case["ranks"] > 1:
                mpirun = shutil.which(os.environ.get("PYHANEU_MPIRUN") or "mpirun")
                if not mpirun:
                    raise BackendUnavailableError("ranks > 1 needs mpirun; set PYHANEU_MPIRUN")
                run_mesh = work / "mesh_p.pbrm"
                _run(base + ["partition", str(case["ranks"]), str(mesh), str(run_mesh)],
                     work, log, caps["timeout_s"])
                prefix = [mpirun, "-n", str(case["ranks"])]
            (work / "case.ini").write_text(_config(case), encoding="utf-8")
            _run(prefix + base + ["run", str(run_mesh), "case.ini", "--ui", "none"],
                 work, log, caps["timeout_s"])
        except subprocess.TimeoutExpired:
            raise Convergence3DError(f"3D solve exceeded {caps['timeout_s']} s",
                                     _json_history(_history(stats))[-500:], _tail(log)) from None

        history = _history(stats)
        warnings: list = [note] if note else []
        if case["mode"] == "steady":
            last = history[-1]["residual"] if history else float("nan")
            # The solver exits 0 even at max-iter, so convergence is judged here.
            if not (math.isfinite(last) and last < case["tol"]):
                raise Convergence3DError(
                    f"3D solve did not converge: density residual {last:.3g} after "
                    f"{len(history)} iterations (tolerance {case['tol']:g})",
                    _json_history(history)[-500:], _tail(log))

        solutions = sorted(work.glob("out-*.pbrs"),
                           key=lambda p: float(p.stem.split("-", 1)[1]))
        if not solutions:
            raise EvaluationError(f"pyHANEU wrote no solution file: {_tail(log, 1500)}")
        vtu = work / "solution.vtu"
        _run(base + ["export", str(run_mesh), str(solutions[-1]), str(vtu)], work, log, caps["timeout_s"])
        points, cells, types, data = _read_vtu(vtu)

    if len(cells) > caps["max_result_cells"]:
        raise EvaluationError(f"3D solve: {len(cells)} cells exceed CALCBOOK_3D_MAX_CELLS")
    try:
        rho, p, vel = data["Density"], data["Pressure"], data["Velocity"]
    except KeyError as exc:
        raise EvaluationError(f"pyHANEU export has no {exc} field") from None
    if not (np.isfinite(rho).all() and np.isfinite(p).all() and np.isfinite(vel).all()):
        raise Convergence3DError("3D solve diverged (non-finite values)", _json_history(history)[-500:])
    speed = np.linalg.norm(vel, axis=1)
    mach = speed / np.sqrt(case["gamma"] * np.maximum(p, 1e-300) / np.maximum(rho, 1e-300))
    fields = {"density": rho.tolist(), "pressure": p.tolist(), "velocity": vel.tolist(),
              "speed": speed.tolist(), "mach": mach.tolist()}
    for name, values in data.items():
        if name not in ("Density", "Pressure", "Velocity"):
            fields[name.lower()] = values.tolist()
    result = {"status": "ok", "kind": "compressible_" + case["mode"], "dimension": "3d",
              "nodes": points.tolist(), "elements": cells, "cell_types": [int(t) for t in types],
              "fields": fields, "field_location": "cell",
              "length_unit": str(payload.get("length_unit") or "m"),
              "convergence": {"converged": True if case["mode"] == "steady" else None,
                              "history": _json_history(history)[-500:]},
              "warnings": warnings, "scope": list(SCOPE)}
    try:
        result["slice"] = slice_3d(result, str(cut.get("axis") or "y"), cut_value)
    except EvaluationError as exc:
        if cut:
            raise
        warnings.append(str(exc))
    return result


# ---- worksheet helpers ------------------------------------------------------------------------

_CACHE: "OrderedDict[tuple, dict]" = OrderedDict()
_LOCK = threading.Lock()


def solve_cached_3d(payload_json: str, fn: str) -> tuple:
    """(result, output). One solve per payload-without-"output" and mesh file version."""
    try:
        payload = json.loads(payload_json)
        output = payload.pop("output", None)
    except (TypeError, ValueError, AttributeError):
        raise EvaluationError(f"{fn}(): the argument must be a JSON object string") from None
    mesh = _mesh_path(payload)
    stat = mesh.stat()
    key = (json.dumps(payload, sort_keys=True), str(mesh), stat.st_mtime_ns, stat.st_size)
    with _LOCK:
        if key not in _CACHE:
            _CACHE[key] = solve_3d_compressible(payload)
            while len(_CACHE) > 4:
                _CACHE.popitem(last=False)
        _CACHE.move_to_end(key)
        return _CACHE[key], output


def output_value_3d(result: dict, output: Any, fn: str) -> float:
    """"cells", "iterations", "residual", or "<field>.min|max" (density, pressure, speed, mach)."""
    history = result["convergence"]["history"]
    if output == "cells":
        return float(len(result["elements"]))
    if output in ("iterations", "residual") and history:
        return float(history[-1]["iteration" if output == "iterations" else "residual"])
    name, _, op = str(output).partition(".")
    if name in ("density", "pressure", "speed", "mach") and op in ("min", "max"):
        return float((min if op == "min" else max)(result["fields"][name]))
    raise EvaluationError(f"{fn}(): unknown output {output!r}")
