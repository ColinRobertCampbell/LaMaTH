"""FastAPI wrapper (02_architecture_requirements.md section 3).

Endpoints:
    POST /api/evaluate   -- evaluate a worksheet
    POST /api/sweep      -- run a parametric study
    GET  /api/templates  -- list supplied templates (with self-check status)
    GET  /api/health     -- liveness + version info
"""
from __future__ import annotations

import asyncio as _asyncio
import weakref as _weakref
from pathlib import Path
from typing import Any, Optional
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi import FastAPI, HTTPException, Request, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field
import matplotlib
matplotlib.use('Agg') # Prevents GUI backend errors
import matplotlib.pyplot as plt
import numpy as np
import pint
import io, base64, re, logging
from .. import __version__
from ..engine.blocks import Block, BlockResult
from ..engine.evaluator import evaluate_worksheet, _parse_expression, _eval_node
from ..engine.parser import collect_variable_refs
from ..engine.plotdata import engine_series
from ..engine.formulas import list_formulas
from ..engine.units import ureg
from ..engine.fbd_equilibrium import (
    UnsupportedFBDError,
    build_equilibrium_system,
)
from ..engine.fea_mesh import triangulate_polygon as _cdt_triangulate, refine_mesh as _cdt_refine
from ..engine.fea_quality import check_quality as _check_mesh_quality
from ..studies.sweep import SweepSpec, run_sweep
from ..templates.registry import discover_templates
from .plotkinds import (  PLOT_OPTION_KEYS, PLOT_EXPR_KEYS, PlotError, fit_overlay, render_kind, _grid_legend_flags, _COLOURS,_as_opt_float,)
from importlib.resources import files, files as _pkg_files
from . import charts as _charts
from . import spelling as _spelling      # calcbook/api/spelling.py: pyspellchecker wrapper for prose blocks
from .plotkinds import OUTPUT_FORMAT, OUTPUT_FORMATS, current_format, data_url, mime_for, save_kwargs
from contextlib import asynccontextmanager
import os as _os
import tarfile as _tarfile
import tempfile as _tempfile
import shutil as _shutil
from pathlib import Path as _Path
from auditchain import AuditLog, SqliteBackend as _AuditSqliteBackend
from apscheduler.schedulers.asyncio import AsyncIOScheduler as _AsyncIOScheduler
_log = logging.getLogger(__name__)

# Tamper-evident audit log (auditchain) and change-detected JSON backups.
#
# Both are optional. Set CALCBOOK_AUDIT_PATH="" to disable audit logging;
# set CALCBOOK_BACKUP_INTERVAL=0 to disable the backup scheduler.
#
# Backups contain only valid JSON files listed in CALCBOOK_BACKUP_SOURCES.
# A backup is created only when the file contents change. At most 15 JSON
# snapshots are retained in CALCBOOK_BACKUP_DIR.

_AUDIT_PATH = _os.environ.get("CALCBOOK_AUDIT_PATH", "audit.sqlite")
_AUDIT_SEAL_HEX = _os.environ.get("CALCBOOK_AUDIT_SEAL_KEY", "")
_AUDIT_CHECKPOINT_DIR = _os.environ.get("CALCBOOK_AUDIT_CHECKPOINT_DIR", "./checkpoints")
_BACKUP_INTERVAL = int(_os.environ.get("CALCBOOK_BACKUP_INTERVAL", "60"))
_BACKUP_DIR = _os.environ.get("CALCBOOK_BACKUP_DIR", "./backups")
_BACKUP_SOURCES = [p for p in _os.environ.get("CALCBOOK_BACKUP_SOURCES", "").split(",") if p]
_BACKUP_RETAIN = min(
    15,
    max(1, int(_os.environ.get("CALCBOOK_BACKUP_RETAIN", "15")))
)

audit_log: Optional[AuditLog] = None
_backup_scheduler: Optional[_AsyncIOScheduler] = None
_backup_last_archive: Optional[str] = None

_OPTION_RE = re.compile(r"^([A-Za-z_]\w*)\s*=\s*([\s\S]+)$")
# Prefer the installed package location so the wheel and a frozen Windows
# bundle both resolve the template directory; fall back to the source-tree
# layout if importlib.resources cannot see the package (e.g. an unusual
# editable install). The directory is the *package* calcbook.templates,
# not the repo root.
try:
    _TEMPLATES_DIR = Path(str(files("calcbook.templates")))
except Exception:
    _TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
_TEMPLATE_REGISTRY = discover_templates(_TEMPLATES_DIR)


def _audit_seal_key() -> Optional[bytes]:
    return bytes.fromhex(_AUDIT_SEAL_HEX) if _AUDIT_SEAL_HEX else None


_audit_locks: _weakref.WeakKeyDictionary = _weakref.WeakKeyDictionary()


def _audit_lock() -> _asyncio.Lock:
    loop = _asyncio.get_running_loop()
    lock = _audit_locks.get(loop)
    if lock is None:
        lock = _audit_locks[loop] = _asyncio.Lock()
    return lock


async def _append_audit(actor: str, action: str, subject: str,
                        metadata: Optional[dict] = None) -> None:
    if audit_log is None:
        return
    try:
        # auditchain numbers a record before inserting it, so concurrent appends collide on
        # audit_records.seq and all but one are lost. Serialise them (one lock per event loop).
        async with _audit_lock():
            await audit_log.append(actor, action, subject, metadata=metadata or {})
    except Exception:
        _log.exception("auditchain append failed")


def _snapshot_sqlite_to(src: str, dest: str) -> None:
    """Consistent SQLite copy, even while another connection is writing.

    Uses sqlite3's online backup API (Python 3.7+). Falls back to a file
    copy if the source is not a SQLite database (e.g. a JSON config that
    someone put in CALCBOOK_BACKUP_SOURCES).
    """
    import sqlite3
    try:
        src_con = sqlite3.connect(src)
        dst_con = sqlite3.connect(dest)
        try:
            src_con.backup(dst_con)
        finally:
            dst_con.close()
            src_con.close()
    except sqlite3.DatabaseError:
        if _os.path.exists(dest):
            _os.remove(dest)
        _shutil.copy2(src, dest)



def _run_backup_once() -> Optional[str]:
    """Save changed JSON files only. Keep at most 15 snapshots."""
    global _backup_last_archive

    import hashlib
    import json

    try:
        sources: set[_Path] = set()

        # Only JSON files are eligible. Never back up the audit database.
        for src in _BACKUP_SOURCES:
            p = _Path(src).expanduser()

            if p.is_file() and p.suffix.lower() == ".json":
                sources.add(p.resolve())

            elif p.is_dir():
                sources.update(
                    f.resolve()
                    for f in p.rglob("*")
                    if f.is_file() and f.suffix.lower() == ".json"
                )

        if not sources:
            return None

        _os.makedirs(_BACKUP_DIR, exist_ok=True)
        backup_dir = _Path(_BACKUP_DIR)

        for src in sorted(sources):
            try:
                data = src.read_bytes()

                # Reject invalid JSON rather than saving an invalid backup.
                json.loads(data.decode("utf-8-sig"))

                digest = hashlib.sha256(data).hexdigest()

                # Unique identity for each source path.
                source_id = hashlib.sha256(
                    str(src).casefold().encode("utf-8")
                ).hexdigest()[:10]

                prefix = f"lamath-{source_id}-"

                # Compare against the latest backup of this source.
                previous = sorted(
                    backup_dir.glob(f"{prefix}*.json"),
                    key=lambda f: f.stat().st_mtime,
                    reverse=True,
                )

                if previous:
                    old_digest = hashlib.sha256(
                        previous[0].read_bytes()
                    ).hexdigest()

                    if old_digest == digest:
                        continue

                stamp = __import__("datetime").datetime.now(
                    __import__("datetime").timezone.utc
                ).strftime("%Y%m%dT%H%M%S%fZ")

                backup = backup_dir / (
                    f"{prefix}{src.stem}-{stamp}.json"
                )

                # Atomic write: never leave an incomplete JSON backup.
                partial = backup.with_suffix(".json.partial")

                partial.write_bytes(data)
                _os.replace(partial, backup)

                _backup_last_archive = str(backup)

                _log.info("JSON backup written: %s", backup)

            except Exception:
                _log.exception("JSON backup failed for %s", src)

        # Retain only the newest 15 JSON backups in total.
        backups = sorted(
            backup_dir.glob("lamath-*.json"),
            key=lambda f: f.stat().st_mtime,
            reverse=True,
        )

        for old in backups[_BACKUP_RETAIN:]:
            old.unlink(missing_ok=True)

        return _backup_last_archive

    except Exception:
        _log.exception("Backup process failed")
        return None

    # Tamper-evident audit log (auditchain) and 60-second snapshot backups.

    # Both are optional. Set CALCBOOK_AUDIT_PATH="" to disable audit logging;
    # set CALCBOOK_BACKUP_INTERVAL=0 to disable the backup scheduler. When disabled
    # the corresponding endpoint reports the reason instead of raising.

    # Backups are plain .tar.gz archives of the audit log and the paths in
    # CALCBOOK_BACKUP_SOURCES. They are NOT signed and NOT encrypted. Restrict
    # filesystem access to CALCBOOK_BACKUP_DIR accordingly. (StateCrate was
    # considered and rejected: it is POSIX-only and calls os.open() on a
    # directory, which fails on Windows with PermissionError.)


@asynccontextmanager
async def _lifespan(_app):
    global audit_log, _backup_scheduler
    if _AUDIT_PATH:
        audit_log = AuditLog(_AuditSqliteBackend(_AUDIT_PATH),
                            seal_key=_audit_seal_key())
        await audit_log.__aenter__()
        _log.info("auditchain log opened at %s (sealed=%s)",
                  _AUDIT_PATH, bool(_AUDIT_SEAL_HEX))
    if _BACKUP_INTERVAL > 0:
        _backup_scheduler = _AsyncIOScheduler()
        _backup_scheduler.add_job(
            _run_backup_once, "interval", seconds=_BACKUP_INTERVAL,
            id="lamath_backup", replace_existing=True,
            max_instances=1, coalesce=True,
        )
        _backup_scheduler.start()
        _log.info("backup scheduled every %ss into %s",
                  _BACKUP_INTERVAL, _BACKUP_DIR)
    try:
        yield
    finally:
        if _backup_scheduler is not None:
            try:
                _backup_scheduler.shutdown(wait=False)
            except Exception:
                pass
            _backup_scheduler = None
        if audit_log is not None:
            try:
                await audit_log.__aexit__(None, None, None)
            except Exception:
                pass
            audit_log = None


app = FastAPI(title="CalcBook API", version=__version__, lifespan=_lifespan)
from .cfd_routes import register as _register_cfd_routes   # 2-D incompressible fluids
_register_cfd_routes(app)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[],
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$",
    allow_methods=["*"],
    allow_headers=["*"],
)


# -----------------------------------------------------------------------------
# Wire models
# -----------------------------------------------------------------------------
class BlockModel(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    type: str = Field(..., pattern="^(heading|prose|assumption|variable|result|check|template|study|function|given|constraint|unitdef)$")
    name: Optional[str] = None
    expr: Optional[str] = None
    unit: Optional[str] = None
    label: Optional[str] = None
    level: Optional[int] = None
    text: Optional[str] = None
    template_id: Optional[str] = None
    template_inputs: dict[str, Any] = Field(default_factory=dict)
    params: Optional[list[str]] = None
    # ---- v2 fields -----------------------------------------------------
    key: Optional[str] = None
    symbol: dict[str, Any] = Field(default_factory=dict)
    display_unit: Optional[str] = None
    quantity_role: Optional[str] = None
    source: dict[str, Any] = Field(default_factory=dict)
    formula_id: Optional[str] = None
    formula_mapping: dict[str, str] = Field(default_factory=dict)
    layout: dict[str, Any] = Field(default_factory=dict)
    scenario: Optional[str] = None
    criterion: Optional[str] = None
    tolerance: Optional[dict[str, Any]] = None

class WorksheetModel(BaseModel):
    schemaVersion: int = 2
    title: str = "Untitled"
    settings: dict[str, Any] = Field(default_factory=dict)   # {"unitProfile","pagination",...}
    symbols: dict[str, Any] = Field(default_factory=dict)    # nomenclature table
    blocks: list[BlockModel]


class EvaluateRequest(BaseModel):
    worksheet: WorksheetModel


class EvaluateResponse(BaseModel):
    results: dict[str, Any]
    errors: list[dict]


class PlotRequest(BaseModel):
    expr: str
    xmin: float = -10.0
    xmax: float = 10.0
    worksheet: WorksheetModel

class SweepInputSpec(BaseModel):
    mode: str
    values: Optional[list[Any]] = None
    start: Optional[Any] = None
    stop: Optional[Any] = None
    step: Optional[Any] = None
    value: Optional[Any] = None

class SweepRequest(BaseModel):
    worksheet: WorksheetModel
    inputs: dict[str, SweepInputSpec]
    outputs: list[str]
    max_cases: int = 10000


class FEARunRequest(BaseModel):
    # ``payload`` is passed verbatim to fea.solve_elasticity / solve_conduction.
    # New boundary-condition keys (``pressure`` for elasticity, ``robin`` for
    # conduction) are read by the spec parsers in engine/fea.py; no separate
    # model fields are needed and none should be added — the route is a thin
    # dispatcher and the payload shape is owned by the engine.
    payload: dict[str, Any]


_SYMBOLIC_SOLVERS = {"nsolve", "solve", "find", "minerr", "minimize", "maximize",
                     "odesolve", "stiffsolve", "rkfixed", "rkadapt", "stiffr"}

# -----------------------------------------------------------------------------
# Translation
# -----------------------------------------------------------------------------

def _split_top_level_args(text: str) -> list[str]:
    """Split on top-level commas, respecting (), [], and quoted strings."""
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    quote = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            buf.append(ch); buf.append(text[i + 1]); i += 2; continue
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
        elif ch in ('"', "'"):
            quote = ch; buf.append(ch)
        elif ch in "([":
            depth += 1; buf.append(ch)
        elif ch in ")]":
            depth -= 1; buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip()); buf = []
        else:
            buf.append(ch)
        i += 1
    if buf:
        parts.append("".join(buf).strip())
    return parts
import threading as _threading
_PLOT_SCOPE_CACHE: dict = {}
_PLOT_SCOPE_LOCK = _threading.Lock()
_PLOT_SCOPE_MAX = 4


def _build_scope_for_plot(worksheet: dict) -> tuple[dict, Any, Any]:
    """Turn a worksheet payload into (scope, eval_node, parse_fn) for plotting."""
    ws = WorksheetModel.model_validate(worksheet) if isinstance(worksheet, dict) else worksheet
    engine_blocks = [_to_engine_block(b) for b in ws.blocks]
    profile = (ws.settings or {}).get("unitProfile", "engineering-metric")
    _key = ws.model_dump_json()
    with _PLOT_SCOPE_LOCK:
        _cached = _PLOT_SCOPE_CACHE.get(_key)
        if _cached is None:
            _, _cached = evaluate_worksheet(engine_blocks, profile=profile)   # raises exactly as before; nothing cached on failure
            if len(_PLOT_SCOPE_CACHE) >= _PLOT_SCOPE_MAX:
                _PLOT_SCOPE_CACHE.pop(next(iter(_PLOT_SCOPE_CACHE)))
            _PLOT_SCOPE_CACHE[_key] = _cached
    scope = dict(_cached)


    return scope, _eval_node, _parse_expression

def _to_engine_block(m: BlockModel) -> Block:
    return Block(
        id=m.id, type=m.type, name=m.name, expr=m.expr, unit=m.unit,
        label=m.label, template_id=m.template_id, template_inputs=dict(m.template_inputs or {}),
        params=m.params or [],
        # ---- v2 passthrough ------------------------------------------------
        key=m.key,
        symbol=dict(m.symbol or {}),
        display_unit=m.display_unit,
        quantity_role=m.quantity_role,
        source=dict(m.source or {}),
        formula_id=m.formula_id,
        formula_mapping=dict(m.formula_mapping or {}),
        layout=dict(m.layout or {}),
        scenario=m.scenario,
        criterion=m.criterion,
        tolerance=dict(m.tolerance) if m.tolerance else None,
    )


# Only these check statuses may leave the engine. See blocks.py CHECK_STATUSES.
_ALLOWED_CHECK_STATUSES = (
    None, "requirement_satisfied", "within_tolerance", "review_required",
)


def _serialize_result(r: BlockResult) -> dict:
    if r.check_status not in _ALLOWED_CHECK_STATUSES:
        raise RuntimeError(
            f"Unexpected check_status {r.check_status!r} from the engine; "
            f"only {_ALLOWED_CHECK_STATUSES[1:]} may be emitted "
            f"(see blocks.py CHECK_STATUSES)."
        )
    out: dict[str, Any] = {"status": r.status}
    if r.status == "error":
        out["error"] = r.error
        out["error_type"] = r.error_type
        return out
    if r.pass_ is not None:
        out["pass"] = r.pass_
        out["lhs"] = r.lhs
        out["rhs"] = r.rhs
        out["op"] = r.op
        if r.check_status:
            out["check_status"] = r.check_status
    if r.display is not None:
        out["display"] = r.display
    if r.deps:
        out["deps"] = r.deps
    return out


# -----------------------------------------------------------------------------
# Routes
# -----------------------------------------------------------------------------
_CFD_MESH_DIR = Path(_tempfile.gettempdir()) / "lamath-meshes"
_CFD_MESH_DIR.mkdir(parents=True, exist_ok=True)


@app.post("/api/cfd/upload-mesh")
async def api_cfd_upload_mesh(file: UploadFile = File(...)):
    """Save a picked 3-D mesh so the solver child process can open it by path."""
    name = Path(file.filename or "mesh").name          # strip any client path
    if Path(name).suffix.lower() not in (".msh", ".cgns"):
        raise HTTPException(status_code=400, detail="mesh must be a .msh or .cgns file")
    dest = _CFD_MESH_DIR / name
    with dest.open("wb") as out:
        while chunk := await file.read(1 << 20):
            out.write(chunk)
    return {"path": str(dest), "name": name}


@app.get("/api/health")
def health():
    try:
        import skfem as _skfem
        fea_health = {
            "available": True,
            "scikit_fem_version": getattr(_skfem, "__version__", None),
        }
    except Exception:
        fea_health = {
            "available": False,
            "scikit_fem_version": None,
        }

    fea_missing = _fea_editor_assets()
    return {
        "status": "ok",
        "version": __version__,
        "templates_loaded": len(_TEMPLATE_REGISTRY),
        "fea": {
            **fea_health,
            "editor_missing": fea_missing,   # empty list = all three present
        },
        "audit": {
            "enabled": audit_log is not None,
            "path": _AUDIT_PATH or None,
            "sealed": bool(_AUDIT_SEAL_HEX),
        },
        "backup": {
            "interval_seconds": _BACKUP_INTERVAL,
            "directory": _BACKUP_DIR,
            "retain": _BACKUP_RETAIN,
            "last_archive": _backup_last_archive,
        },
    }


@app.post("/api/shutdown")
def api_shutdown():
    """Stop the server after the current request completes.

    Local-only by design: the server binds to 127.0.0.1 (see _cli), and this
    route exists so the worksheet's Exit button can close the process the
    same way Ctrl+C would. It is not an authentication boundary — anyone
    already on the loopback interface can stop the app — which is consistent
    with a single-user desktop tool. A shared deployment must not expose this.
    """
    import os
    import signal
    import threading
    import time

    def _stop():
        time.sleep(0.25)          # let the response flush first
        try:
            os.kill(os.getpid(), signal.SIGINT)   # same path as Ctrl+C
        except Exception:
            os._exit(0)

    threading.Thread(target=_stop, daemon=True).start()
    return {"status": "shutting down"}
@app.get("/api/profiles")
def api_profiles():
    from ..engine.units import list_profiles, list_custom_units
    return {
        "profiles":     list_profiles(),
        "custom_units": list_custom_units(),
    }


@app.get("/api/audit/verify")
async def api_audit_verify():
    """Run auditchain.verify() on the live log.

    Reports the first broken sequence number and reason when the chain has
    been modified, extended out of order, or has a gap. Does not detect tail
    truncation unless the caller also passes an expected count (see the
    /api/audit/checkpoint route and the README's verification section).
    """
    if audit_log is None:
        return {"ok": None, "reason": "audit logging disabled"}
    try:
        report = await audit_log.verify()
    except Exception as exc:
        return {"ok": False, "reason": f"verify failed: {exc}"}
    return {
        "ok": report.ok,
        "records_checked": getattr(report, "records_checked", None),
        "first_broken_seq": getattr(report, "first_broken_seq", None),
        "first_broken_reason": getattr(report, "first_broken_reason", None),
    }


@app.post("/api/audit/checkpoint")
async def api_audit_checkpoint():
    """Write a signed checkpoint anchor for the audit log.

    A checkpoint is the only way to detect tail truncation: verify()
    alone cannot tell "the chain ends here" from "someone deleted the
    last N records". Store the anchor outside the audited filesystem.
    """
    if audit_log is None:
        return {"ok": False, "reason": "audit logging disabled"}
    try:
        _os.makedirs(_AUDIT_CHECKPOINT_DIR, exist_ok=True)
        stamp = __import__("datetime").datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
        path = _os.path.join(_AUDIT_CHECKPOINT_DIR, f"audit-{stamp}.checkpoint")
        await audit_log.save_checkpoint(path)
        return {"ok": True, "path": path}
    except Exception as exc:
        return {"ok": False, "reason": str(exc)}
@app.get("/")
def serve_index():
    """Serve the frontend worksheet when accessing the root URL."""
    from importlib.resources import files as _pkg_files
    html_res = _pkg_files("calcbook.static").joinpath("worksheet.html")
    html_path = Path(str(html_res))
    if html_path.is_file():
        return FileResponse(html_path, media_type="text/html; charset=utf-8")
    return JSONResponse(
        status_code=500,
        content={
            "error": "worksheet.html is missing from the installed package",
            "hint": "Expected calcbook/static/worksheet.html. "
                    "Rebuild/reinstall the wheel, or place the file there "
                    "in a source checkout.",
        },
    )

# --- Legal documents linked from the licence gate (fixed allow-list; no user-supplied paths) ---
# Files live inside calcbook/legal/ and are read via importlib.resources so the
# wheel is self-contained. Do not point this at the repo root — parents[2] is
# site-packages/ when installed from a wheel, and the _MEIPASS extraction dir
# in a PyInstaller --onefile bundle is ephemeral (wiped on exit).
from importlib.resources import as_file

_LEGAL_FILES = {
    "LICENSE":         "text/plain; charset=utf-8",
    "COMMERCIAL.md":   "text/markdown; charset=utf-8",
    "CLA.md":          "text/markdown; charset=utf-8",
    "LEGAL-NOTICES.md": "text/markdown; charset=utf-8",
    "README.md":       "text/markdown; charset=utf-8",
}


def _legal_ref(name: str):
    # Package copy first (COMMERCIAL.md, CLA.md, LEGAL-NOTICES.md).
    pkg = _pkg_files("calcbook.legal").joinpath(name)
    try:
        if Path(str(pkg)).is_file():
            return pkg
    except Exception:
        pass
    # LICENSE and README.md live at the repository root, not in the package.
    # In a frozen --onefile bundle, --add-data copies them to the same
    # destination (calcbook/legal), so this fallback only matters for a
    # plain source checkout / editable install.
    repo_root = Path(__file__).resolve().parents[2]
    return repo_root / name


def _make_legal_handler(name: str, media_type: str):
    def handler():
        ref = _legal_ref(name)
        # A real path (source checkout fallback, or the extraction dir in a
        # --onefile bundle) is served directly. A Traversable that isn't a
        # real file goes through as_file, which materialises it.
        if isinstance(ref, Path):
            if not ref.is_file():
                raise HTTPException(status_code=404,
                                    detail=f"{name} not found")
            return FileResponse(ref, media_type=media_type)
        try:
            with as_file(ref) as path:
                if not Path(path).is_file():
                    raise HTTPException(status_code=404,
                                        detail=f"{name} not found in package")
                return FileResponse(path, media_type=media_type)
        except FileNotFoundError:
            raise HTTPException(status_code=404,
                                detail=f"{name} not found in package")
    return handler


for _legal_name, _legal_media in _LEGAL_FILES.items():
    app.add_api_route(f"/{_legal_name}", _make_legal_handler(_legal_name, _legal_media),
                      methods=["GET"], include_in_schema=False)


@app.get("/api/formulas")
def api_formulas():
    """The ƒx library: constants and conversion factors generated from scipy.constants."""
    return list_formulas()


@app.get("/api/templates")
def list_templates():
    return [
        {
            "id": t.id,
            "version": t.version,
            "title": t.meta.get("title"),
            "domain": t.meta.get("domain"),
            "validated": t.validated,  # internal self-check only: NOT independent verification or approval
            "validation_error": t.validation_error,
            "inputs":     t.meta.get("inputs", {}),
            "outputs":    t.meta.get("outputs", {}),
            "assumptions": t.meta.get("assumptions", []),
            "limits":     t.meta.get("limits", []),
            "source":     t.meta.get("source", {}),
            "test":       t.meta.get("test", {}),
        }
        for t in _TEMPLATE_REGISTRY.values()
    ]


@app.post("/api/evaluate", response_model=EvaluateResponse)
async def api_evaluate(req: EvaluateRequest, request: Request):
    # Tamper-evident record of who evaluated what. `x-actor` is
    # caller-supplied; wire it from a verified JWT claim once an auth layer
    # exists (see README "Verification and audit" limitations).
    await _append_audit(
        actor=request.headers.get("x-actor", "anonymous"),
        action="worksheet.evaluate",
        subject=req.worksheet.title or "(untitled)",
        metadata={
            "block_count": len(req.worksheet.blocks),
            "schema_version": req.worksheet.schemaVersion,
        },
    )

    # Translate each block independently. A schema/dataclass drift on one block
    # becomes an error result on that block; the rest of the sheet still evaluates.
    blocks: list[Block] = []
    model_errors: dict[str, str] = {}
    for b in req.worksheet.blocks:
        try:
            blocks.append(_to_engine_block(b))
        except Exception as exc:
            model_errors[b.id] = f"Block model error: {exc}"

    profile = (req.worksheet.settings or {}).get("unitProfile", "engineering-metric")
    per_block, _scope = evaluate_worksheet(blocks, profile=profile)
    results: dict[str, Any] = {}
    for bid, r in per_block.items():
        try:
            results[bid] = _serialize_result(r)
        except RuntimeError as exc:
            # e.g. _ALLOWED_CHECK_STATUSES guard — confine to this block.
            results[bid] = {"status": "error", "error": str(exc),
                            "error_type": "SerializationError"}
            model_errors[bid] = str(exc)
    for bid, msg in model_errors.items():
        results[bid] = {"status": "error", "error": msg,
                        "error_type": "BlockModelError"}
    errors = [
        {"id": bid, "error": r.error, "error_type": r.error_type}
        for bid, r in per_block.items() if r.status == "error"
    ]
    errors.extend({"id": bid, "error": msg, "error_type": "BlockModelError"}
                  for bid, msg in model_errors.items())
    return EvaluateResponse(results=results, errors=errors)

# LEGAL-NOTICES.md is registered by the _LEGAL_FILES loop above; no
# hand-written route is needed. Kept as a comment so a future reader does
# not re-add it.




# -----------------------------------------------------------------------------
# Plot rendering helpers
# -----------------------------------------------------------------------------
PLOT_KWARG_NAMES = frozenset({
    "xmin", "xmax", "ymin", "ymax", "zmin", "zmax",
    "title", "xlabel", "ylabel", "zlabel",
})


def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
        inner = v[1:-1]
        # Undo the JS-side escape: \\ -> \ then \" -> "
        inner = inner.replace('\\\\', '\\').replace('\\"', '"')
        return inner
    return v


def _split_plot_request(text: str) -> dict:
    """Parse a raw ``plot(...)`` argument string into structured form.

    Never joins an empty list into an expression string.
    """
    parts = _split_top_level_args(text)
    exprs: list[str] = []
    options: dict = {}
    for arg in parts:
        m = _OPTION_RE.match(arg)
        if m and m.group(1) in PLOT_OPTION_KEYS:
            options[m.group(1)] = _unquote(m.group(2))
        elif m and m.group(1) in PLOT_EXPR_KEYS:
            v = _unquote(m.group(2))
            if v:
                exprs.append(v)
        elif arg.strip():
            exprs.append(arg.strip())
    kind = (options.pop("kind", None) or "xy").lower()
    return {"kind": kind, "exprs": exprs, "options": options}

def _normalise_plot_request(payload: dict) -> dict:
    """Accept the structured shape and (for one release) the legacy shape."""
    if "exprs" in payload:
        return {
            "kind": (payload.get("kind") or "xy").lower(),
            "exprs": list(payload.get("exprs") or []),
            "options": dict(payload.get("options") or {}),
        }
    if "expr" in payload:
        _log.warning(
            "Legacy /api/plot request shape {expr: str} is deprecated; "
            "send {kind, exprs, options} instead."
        )
        return _split_plot_request(payload["expr"])
    raise PlotError("request", "Request must include 'exprs' (or legacy 'expr').")


def render_plot(request: dict, scope: dict, *, eval_node, parse_fn) -> dict:
    """Validate the chart options, apply the requested theme, render."""
    options = request.get("options") or {}
    if (request.get("kind") or "xy").lower() == "xy":
        _charts.parse_style(options)                 # PlotError before any drawing
    with _charts.theme(options):
        return _render_plot_inner(request, scope, eval_node=eval_node, parse_fn=parse_fn)


def _render_plot_inner(request: dict, scope: dict, *, eval_node, parse_fn) -> dict:
    kind = (request.get("kind") or "xy").lower()

    if kind == "xy":
        return _render_2d_plot(
            request,
            scope,
            eval_node=eval_node,
            parse_fn=parse_fn,
        )

    return render_kind(
        kind,
        request,
        scope,
        eval_node=eval_node,
        parse_fn=parse_fn,
    )

def _render_sympy_expr(ax, expr, scope, eval_node, parse_fn, xmin, xmax):
    """Plot a scalar expression of x over [xmin, xmax].

    Used when engine_series() can't interpret the expression as data
    series — the normal case for e.g. plot(x^2), plot(sin(x)), plot(F/m).
    """
    try:
        tree = parse_fn(expr)
    except Exception as exc:
        raise PlotError("expr", f"Could not parse {expr!r}: {exc}") from exc

    # Default window matches engine_series / _render_3d_plot.
    lo = -10.0 if xmin is None else float(xmin)
    hi =  10.0 if xmax is None else float(xmax)
    if not np.isfinite(lo) or not np.isfinite(hi) or hi <= lo:
        raise PlotError("expr", f"Invalid x-range: xmin={lo}, xmax={hi}.")

    try:
        free = {r for r in collect_variable_refs(tree)
                if r not in scope or isinstance(scope.get(r), pint.Unit)}
    except Exception:
        free = {"x"}

    if len(free) > 1:
        raise PlotError(
            "expr",
            f"Expression {expr!r} has free variables {sorted(free)}; "
            f"a 2-D plot needs at most one (usually x).",
        )

    # A bare single-letter name that happens to be a unit (t = tonne,
    # s = second, …) is treated as the swept variable here, not as a
    # constant. In a plot, `t` means "the x-axis", the same way `x` does;
    # otherwise plot(exp(-t)) would try to exponentiate a mass.
    if not free:
        unit_named = {r for r in collect_variable_refs(tree)
                      if isinstance(scope.get(r), pint.Unit)}
        if len(unit_named) == 1:
            free = unit_named

    xs = np.linspace(lo, hi, 400)
    try:
        if not free:
            # Constant — single y-value across the window.
            v = eval_node(tree, scope)
            if isinstance(v, pint.Quantity):
                v = v.magnitude
            ys = np.full_like(xs, float(v))
        else:
            ys = np.empty_like(xs)
            for k, xv in enumerate(xs):
                local = dict(scope)
                for name in free:
                    local[name] = ureg.Quantity(float(xv))
                y = eval_node(tree, local)
                if isinstance(y, pint.Quantity):
                    y = y.magnitude
                ys[k] = float(y)
    except Exception as exc:
        raise PlotError("expr", f"Could not evaluate {expr!r}: {exc}") from exc

    ys = np.asarray(ys, dtype=float)
    ys[~np.isfinite(ys)] = np.nan          # gaps, not spikes, at asymptotes
    if np.all(np.isnan(ys)):
        raise PlotError("expr", f"{expr!r} is undefined over the entire range.")

    ax.plot(xs, ys, label=expr)

def _render_2d_plot(request: dict, scope: dict, *, eval_node, parse_fn) -> dict:
    exprs = request.get("exprs") or []
    options = request.get("options") or {}
    cs = _charts.parse_style(options)             # per-series styling, scales, annotations, size
    xmin = _as_opt_float(options.get("xmin"))
    xmax = _as_opt_float(options.get("xmax"))

    fig, ax = plt.subplots(figsize=cs.figure_size(), dpi=cs.dpi())

    fit_caption = None
    fit_dict    = None
    n_series    = 0
    plotted: list = []                            # (label, xs, ys) kept for annotations

    for i, expr in enumerate(exprs):
        series = engine_series(expr, scope, eval_node, parse_fn, xmin, xmax)
        if series is None:
            if options.get("fit") and i == 0:
                raise PlotError(
                    "fit",
                    "fit= needs a table variable, e.g. plot(S, fit=\"linear\")",
                )
            # --- unchanged SymPy path ---------------------------------------
            before = len(ax.lines)
            _render_sympy_expr(ax, expr, scope, eval_node, parse_fn, xmin, xmax)
            for line in ax.lines[before:]:
                _charts.restyle_line(line, cs, n_series)
                plotted.append((line.get_label(), np.asarray(line.get_xdata(), dtype=float),
                                np.asarray(line.get_ydata(), dtype=float)))
            n_series += 1
            continue

        if options.get("fit") and i == 0:
            # If the plot has two expressions and the first is a bare
            # vector (xs), pair it with the second (ys) so
            #   plot(xs, ys, fit="linear")
            # computes a scatter+fit across the two vectors.
            second = exprs[1] if len(exprs) > 1 else None
            fit_caption, fit_dict = fit_overlay(
                ax, expr, scope, eval_node, parse_fn, options,
                second_expr=second,
            )
            plotted.extend(series[:1])        # the data the fit was made on
            series = series[1:]                # scatter+fit replaces series[0]

        for label, xs, ys in series:
            kw = _charts.line_kwargs(cs, n_series, _COLOURS[n_series % len(_COLOURS)])
            ax.plot(xs, ys, label=_charts.label_for(cs, n_series, label), **kw)
            plotted.append((label, np.asarray(xs, dtype=float), np.asarray(ys, dtype=float)))
            n_series += 1

    if options.get("title"):  ax.set_title(options["title"])
    if options.get("xlabel"): ax.set_xlabel(options["xlabel"])
    if options.get("ylabel"): ax.set_ylabel(options["ylabel"])
    if options.get("xmin") or options.get("xmax"):
        ax.set_xlim(xmin, xmax)
    if options.get("ymin") or options.get("ymax"):
        ax.set_ylim(_as_opt_float(options.get("ymin")),
                    _as_opt_float(options.get("ymax")))

    warnings = _charts.finish_axes(ax, cs, plotted, n_series)

    show_grid, show_legend = _grid_legend_flags(
        options, n_series, bool(fit_dict), "xy"
    )
    if show_grid:   ax.grid(True)
    if show_legend: ax.legend()

    fmt = current_format()
    buf = io.BytesIO()
    try:
        fig.savefig(buf, format=fmt, dpi=cs.dpi(), bbox_inches="tight", **save_kwargs(fmt))
    finally:
        plt.close(fig)

    out = {
        "status": "ok",
        "kind": "xy",
        "image": data_url(buf.getvalue(), fmt),
        # The chart JSON spec (charts.py:spec_from_request) and the numeric
        # series let the client re-theme, zoom, and show data on hover
        # without a server round-trip. The `image` field is kept as the
        # canonical render for print and export.
        "spec": _charts.spec_from_request(request),
        "series": [
            {"label": str(lbl), "xs": list(map(float, xs)), "ys": list(map(float, ys))}
            for lbl, xs, ys in plotted
        ],
    }
    if fit_caption: out["caption"] = fit_caption
    if fit_dict:    out["fit"]     = fit_dict
    if warnings:    out["warnings"] = warnings
    return out

def _run_plot(payload: dict) -> dict:
    """Shared by /api/plot and /api/plot/export. Accepts {kind, exprs, options},
    the legacy {expr}, or a chart {spec}."""
    try:
        if "spec" in payload:
            request = _charts.request_from_spec(payload["spec"])
        else:
            request = _normalise_plot_request(payload)
    except PlotError as exc:
        return exc.to_response()

    exprs = [e.strip() for e in request["exprs"] if (e or "").strip()]
    if not exprs:
        return {"status": "placeholder"}
    request["exprs"] = exprs

    # A request without a worksheet (the legacy {expr} shape) plots against an empty one.
    worksheet = payload.get("worksheet") or {"blocks": []}
    scope, eval_node, parse_fn = _build_scope_for_plot(worksheet)

    try:
        return render_plot(request, scope, eval_node=eval_node, parse_fn=parse_fn)
    except PlotError as exc:
        return exc.to_response()
    except Exception as exc:  # last-resort; PlotError already covers the expected cases
        _log.exception("plot rendering failed")
        return {"status": "error", "error": f"Plot rendering failed: {exc}"}


@app.post("/api/plot")
def api_plot(payload: dict):
    return _run_plot(payload)


@app.post("/api/plot/export")
async def api_plot_export(payload: dict, request: Request):
    """Download one chart as png, svg or pdf: same body as /api/plot plus {format, filename}."""
    fmt = str(payload.get("format") or "png").lower()
    await _append_audit(
        actor=request.headers.get("x-actor", "anonymous"),
        action="chart.export",
        subject=str(payload.get("filename") or "chart"),
        metadata={"format": fmt},
    )
    if fmt not in OUTPUT_FORMATS:
        return JSONResponse({"status": "error",
                             "error": f"Unknown export format {fmt!r}; use {', '.join(OUTPUT_FORMATS)}."},
                            status_code=400)
    token = OUTPUT_FORMAT.set(fmt)
    try:
        result = _run_plot(payload)
    finally:
        OUTPUT_FORMAT.reset(token)
    if result.get("status") != "ok" or "image" not in result:
        return JSONResponse(result, status_code=400)
    raw = base64.b64decode(result["image"].split(",", 1)[1])
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(payload.get("filename") or "chart")).strip("._")[:60] or "chart"
    return Response(content=raw, media_type=mime_for(fmt),
                    headers={"Content-Disposition": f'attachment; filename="{name}.{fmt}"'})


# ---- Spell check (prose blocks) ------------------------------------------
# worksheet.html POSTs {"words": [...]} in batches and underlines every word the
# server reports as incorrect. A 404 here makes the page disable spell check for
# the session, so this route must exist. When pyspellchecker is not installed the
# response is still 200 with "available": false, and the page shows one notice.
_SPELL_MAX_WORDS = 500
_SPELL_MAX_LEN = 64


class SpellCheckRequest(BaseModel):
    words: list[str] = Field(default_factory=list, max_length=_SPELL_MAX_WORDS)


@app.post("/api/spellcheck")
def api_spellcheck(req: SpellCheckRequest):
    ok = [w for w in req.words if len(w) <= _SPELL_MAX_LEN]
    results = _spelling.check_words(ok)
    for w in req.words:                                    # over-long tokens are not words: never flagged
        if len(w) > _SPELL_MAX_LEN:
            results[w] = {"correct": True, "suggestions": []}
    return {"status": "ok", "available": _spelling.available(), "results": results}


@app.get("/api/plot/option-keys")
def api_plot_option_keys():
    """The plot() argument manifest: option names, quoted-value names, expr names.

    worksheet.html fetches this at boot so its PLOT_OPTION_KEYS cannot drift
    from PLOT_OPTION_KEYS in plotkinds.py. See plot_key_manifest().
    """
    from .plotkinds import plot_key_manifest
    return plot_key_manifest()


@app.get("/api/chart/schema")
def api_chart_schema():
    return _charts.CHART_SCHEMA


@app.post("/api/chart/validate")
def api_chart_validate(payload: dict):
    """{spec} -> canonical spec and the plot(...) line that stores it in a worksheet."""
    try:
        spec = _charts.normalize_spec(payload.get("spec") or {})
        return {"status": "ok", "spec": spec, "plot": _charts.plot_line(spec)}
    except PlotError as exc:
        return exc.to_response()


@app.post("/api/chart/from-plot")
def api_chart_from_plot(payload: dict):
    """{raw: "plot(...)"} or {kind, exprs, options} -> canonical chart spec."""
    try:
        if "raw" in payload:
            raw = str(payload["raw"]).strip()
            m = re.fullmatch(r"plot\((.*)\)", raw, flags=re.S)
            if not m:
                raise PlotError("chart", "raw must look like plot(...).")
            request = _split_plot_request(m.group(1))
        else:
            request = _normalise_plot_request(payload)
        return {"status": "ok", "spec": _charts.spec_from_request(request)}
    except PlotError as exc:
        return exc.to_response()


@app.post("/api/sweep")
def api_sweep(req: SweepRequest):
    try:
        blocks = [_to_engine_block(b) for b in req.worksheet.blocks]
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Block model error: {exc}")

    spec = SweepSpec(
        inputs={name: s.model_dump(exclude_none=True) for name, s in req.inputs.items()},
        outputs=req.outputs,
        max_cases=req.max_cases,
    )
    try:
        return run_sweep(spec, blocks, profile=(req.worksheet.settings or {}).get("unitProfile", "engineering-metric"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/fea")
def serve_fea():
    """Serve the standalone FEA page.  Mirrors GET / for worksheet.html."""
    from importlib.resources import files as _pkg_files
    html_res = _pkg_files("calcbook.static").joinpath("fea.html")
    html_path = Path(str(html_res))
    if html_path.is_file():
        return FileResponse(html_path, media_type="text/html; charset=utf-8")
    return JSONResponse(
        status_code=500,
        content={
            "error": "fea.html is missing from the installed package",
            "hint": "Expected calcbook/static/fea.html. "
                    "Rebuild/reinstall the wheel, or place the file there "
                    "in a source checkout.",
        },
    )


def _serve_static(name: str, media_type: str):
    """Serve one file from calcbook/static. Shared by the FEA editor
    assets so a missing file names the file and the fix, not a generic
    404. The path is fixed here; nothing user-supplied reaches it."""
    from importlib.resources import files as _pkg_files
    asset = _pkg_files("calcbook.static").joinpath(name)
    asset_path = Path(str(asset))
    if asset_path.is_file():
        return FileResponse(asset_path, media_type=media_type)
    return JSONResponse(
        status_code=404,
        content={
            "error": f"{name} is missing from the installed package",
            "hint": f"Expected calcbook/static/{name}. "
                    f"Rebuild/reinstall the wheel, or place the file there "
                    f"in a source checkout.",
        },
    )


@app.get("/fea-core.js")
def serve_fea_core():
    """Shared field renderer and colormap, loaded by fea.html and
    worksheet.html. One copy, so a constant field (vmax == vmin) renders
    the same in the editor and in the worksheet figure."""
    return _serve_static("fea-core.js", "application/javascript; charset=utf-8")


@app.get("/fea-editor.js")
def serve_fea_editor():
    """Editor logic (canvas events, palette, buildPayload, solve). Loaded
    by fea.html for the standalone page and by worksheet.html for the
    modal, so both shells drive the same editor."""
    return _serve_static("fea-editor.js", "application/javascript; charset=utf-8")


@app.get("/fea-modal.html")
def serve_fea_modal():
    """The editor's DOM fragment (fea.html's .layout subtree, minus the
    topbar). Loaded into #fea-modal by worksheet.html. One source of
    truth for the editor's markup, two shells around it."""
    return _serve_static("fea-modal.html", "text/html; charset=utf-8")


def _fea_editor_assets():
    """Health check the CLI and the smoke test call after import.

    The modal refactor split fea.html into fea-core.js, fea-editor.js and
    fea-modal.html. A partial application (one file created, the other two
    still stubs) is common and it fails at click time with a TDZ error
    that reads like a code bug. This function names the missing file so
    the smoke test can surface it at startup, not on the first click.
    """
    from importlib.resources import files as _pkg_files
    missing = []
    for name in ("fea-core.js", "fea-editor.js", "fea-modal.html"):
        asset = _pkg_files("calcbook.static").joinpath(name)
        if not Path(str(asset)).is_file():
            missing.append(name)
    return missing


@app.post("/api/fea/mesh")
def api_fea_mesh(req: dict):
    """Triangulate either a rectangle or a user-drawn polygon (optionally with holes).

    Body for a rectangle:
        {"kind": "rectangle", "width": float, "height": float, "refine": int}

    Body for a polygon:
        {"kind": "polygon", "polygon": [[x, y], ...], "refine": int,
         "holes": [[[x, y], ...], ...]}          # "holes" is optional

    Returns ``nodes``, ``elements`` and ``boundary_facets``. Polygon responses
    also carry ``mesh_quality`` = {min_angle_deg, max_aspect_ratio}.

    Facet contract -- every facet is {id, midpoint, nodes, edge}:
      * ``id`` is scikit-fem's facet index (engine/fea.py rebuilds the mesh and
        looks boundary conditions up by it);
      * ``nodes`` are the facet's two node ids;
      * ``edge`` is the persistent edge tag:
          - rectangle: a string, "left" | "right" | "top" | "bottom";
          - polygon: an integer index into the combined outer + holes edge
            list in input order -- 0..len(polygon)-1 for the outline (edge i
            runs from vertex i to vertex i+1, wrapping), then len(polygon)..
            for hole 0's edges, hole 1's edges, and so on -- or -1 if
            classification failed (numerical edge case; a warning is logged).
        Phase 2b will replace the integer with a named tag from DXF layer
        mapping; until then the integer index is the stable key.

    Refine is applied *after* the base triangulation, by 4-way midpoint
    subdivision, so the boundary facets of the refined mesh lie on the same
    polygon edges as the base mesh. This is what makes a BC applied at
    refine=1 survive a remesh at refine=3.

    The editor sends rectangles as 4-vertex polygons, so they take this path.
    The base polygon mesh is first improved (Steiner points inserted until its
    smallest angle is >= 20 deg where the geometry allows), so a long thin
    rectangle meshes fine; ``refine`` then subdivides uniformly.

    Polygon meshes pass a quality gate (engine/fea_quality.py) after
    triangulation and again after refinement. A failing mesh is not returned:
    the response is HTTP 422 with ``detail`` (message naming the thresholds and
    measured values), ``mesh_quality`` and ``failures``.
    """
    kind = str((req or {}).get("kind") or "").strip().lower()

    try:
        refine = int(req.get("refine", 0))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="refine must be an integer")
    if refine < 0 or refine > 6:
        raise HTTPException(status_code=400, detail="refine must be 0..6")

    if kind == "rectangle":
        try:
            width = float(req.get("width"))
            height = float(req.get("height"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="width, height must be numbers")
        if not (width > 0 and height > 0):
            raise HTTPException(status_code=400, detail="width and height must be positive")

        try:
            import skfem as _skfem
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=f"scikit-fem is not available ({exc!r})",
            ) from None

        try:
            if refine > 0:
                mesh = _skfem.MeshTri().init_tensor(
                    np.linspace(0.0, width, 2 ** refine + 1),
                    np.linspace(0.0, height, 2 ** refine + 1),
                )
            else:
                mesh = _skfem.MeshTri().init_tensor(
                    np.array([0.0, width]), np.array([0.0, height])
                )
        except Exception as exc:
            raise HTTPException(
                status_code=400, detail=f"could not build the rectangle mesh: {exc!r}"
            ) from None

        nodes = [[float(x), float(y)] for x, y in mesh.p.T]
        elements = [[int(i), int(j), int(k)] for i, j, k in mesh.t.T]

        facets = []
        for fid in mesh.boundary_facets():
            pts = mesh.p[:, mesh.facets[:, int(fid)]]
            mx = float(pts[0, :].mean())
            my = float(pts[1, :].mean())
            if abs(mx - 0.0) < 1e-12:
                edge = "left"
            elif abs(mx - width) < 1e-12:
                edge = "right"
            elif abs(my - 0.0) < 1e-12:
                edge = "bottom"
            elif abs(my - height) < 1e-12:
                edge = "top"
            else:
                raise HTTPException(
                    status_code=500,
                    detail=f"could not classify boundary facet {int(fid)}",
                )
            facets.append({
                "id": int(fid),
                "edge": edge,
                "midpoint": [mx, my],
                "nodes": [int(mesh.facets[0, fid]), int(mesh.facets[1, fid])],
            })
        facets.sort(key=lambda f: f["id"])
        return {
            "status": "ok",
            "nodes": nodes,
            "elements": elements,
            "boundary_facets": facets,
        }

    if kind == "polygon":
        poly = _parse_loop(req.get("polygon"), "polygon")
        raw_holes = req.get("holes") or []
        if not isinstance(raw_holes, list):
            raise HTTPException(status_code=400, detail="holes must be a list of polygons")
        holes = [_parse_loop(h, f"holes[{i}]") for i, h in enumerate(raw_holes)]
        # Reject bad geometry up front so the client never gets a silently
        # inverted mesh, and so PythonCDT's TRY_RESOLVE never "repairs" a
        # crossing by splitting constraint edges (which would break edge tags).
        _validate_polygon_with_holes(poly, holes)

        try:
            nodes_arr, tris = _cdt_triangulate(poly, holes)
        except (ImportError, ValueError) as exc:
            raise HTTPException(
                status_code=400, detail=f"could not triangulate the polygon: {exc}"
            ) from None
        except Exception as exc:
            raise HTTPException(
                status_code=400, detail=f"could not triangulate the polygon: {exc!r}"
            ) from None

        # The editor sends rectangles as 4-vertex polygons, and the coarse CDT
        # mesh of an elongated shape is only slivers (a 2-triangle rectangle has
        # min angle atan(h/w)). Insert Steiner points until the smallest angle
        # clears the gate with margin; uniform refinement below cannot do this,
        # it preserves angles. Only triangles that violate the target are split.
        try:
            nodes_arr, tris = _cdt_refine(nodes_arr, tris, min_angle_deg=_FEA_AUTO_MIN_ANGLE_DEG)
        except (ImportError, ValueError) as exc:
            raise HTTPException(
                status_code=400, detail=f"could not improve the polygon mesh: {exc}"
            ) from None

        # What the improvement cannot fix (e.g. a very sharp input corner) is
        # rejected here rather than returned as a bad mesh.
        quality = _check_mesh_quality(nodes_arr, tris)
        if not quality["ok"]:
            return _mesh_quality_422(quality, "triangulation")

        # 4-way midpoint refinement; boundary facets stay on the polygon edges.
        try:
            nodes_arr, tris = _cdt_refine(nodes_arr, tris, depth=refine)
        except (ImportError, ValueError) as exc:
            raise HTTPException(
                status_code=400, detail=f"could not refine the polygon mesh: {exc}"
            ) from None
        quality = _check_mesh_quality(nodes_arr, tris)
        if not quality["ok"]:
            return _mesh_quality_422(quality, "refinement")

        # Facet ids MUST be scikit-fem's own ids: engine/fea.py rebuilds
        # skfem.MeshTri from the nodes/elements we return and looks up
        # dirichlet/neumann/pressure/robin by ``mesh.facets`` index. Numbering
        # the facets ourselves (e.g. by edge-count order) would send every
        # boundary condition to the wrong facet or fail validation.
        try:
            import skfem as _skfem
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=f"scikit-fem is not available ({exc!r})",
            ) from None
        try:
            mesh = _skfem.MeshTri(
                np.asarray(nodes_arr, dtype=float).T.copy(),
                np.asarray(tris, dtype=int).T.copy(),
            )
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=f"could not build the polygon mesh: {exc!r}",
            ) from None

        nodes = [[float(x), float(y)] for x, y in mesh.p.T]
        elements = [[int(i), int(j), int(k)] for i, j, k in mesh.t.T]

        edge_index = _PolygonEdgeIndex(poly, holes)
        facets = []
        for fid in mesh.boundary_facets():
            a, b = (int(v) for v in mesh.facets[:, int(fid)])
            pa, pb = mesh.p[:, a], mesh.p[:, b]
            mx = float((pa[0] + pb[0]) / 2.0)
            my = float((pa[1] + pb[1]) / 2.0)
            edge_idx = edge_index.classify(mx, my)
            if edge_idx is None:
                _log.warning(
                    "FEA mesh: boundary facet %d (midpoint %.12g, %.12g) matches no "
                    "polygon edge; tagging it edge=-1", int(fid), mx, my,
                )
                edge_idx = -1
            facets.append({
                "id": int(fid),
                "midpoint": [mx, my],
                "nodes": [a, b],
                "edge": edge_idx,
            })
        facets.sort(key=lambda f: f["id"])
        return {
            "status": "ok",
            "nodes": nodes,
            "elements": elements,
            "boundary_facets": facets,
            "mesh_quality": {
                "min_angle_deg": quality["min_angle_deg"],
                "max_aspect_ratio": quality["max_aspect_ratio"],
            },
        }

    raise HTTPException(
        status_code=400,
        detail=f"Unknown mesh kind {kind!r}; expected 'rectangle' or 'polygon'",
    )


@app.post("/api/fea/run")
def api_fea_run(req: FEARunRequest):
    """Thin dispatcher to engine/fea.py. The payload shape is owned by the engine.

    ``payload["kind"]`` is ``"elasticity"`` or ``"conduction"``. User-input
    errors (unknown facet ids, singular stiffness, bad material values) come
    back as 400 with the engine's own message; anything else is a 500 that
    still names the exception so the UI can show it.
    """
    from ..engine import fea as _fea
    from ..engine.errors import EvaluationError

    payload = req.payload
    kind = str(payload.get("kind") or "").strip().lower()
    solvers = {
        "elasticity": _fea.solve_elasticity,
        "conduction": _fea.solve_conduction,
    }
    if kind not in solvers:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown FEA kind {kind!r}; expected 'elasticity' or 'conduction'",
        )
    try:
        return solvers[kind](payload)
    except EvaluationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except (ValueError, np.linalg.LinAlgError) as exc:
        raise HTTPException(status_code=400, detail=f"{kind} solve failed: {exc}")
    except Exception as exc:
        logging.getLogger(__name__).exception("FEA solve crashed")
        raise HTTPException(status_code=500, detail=f"{kind} solve crashed: {exc!r}")


class FEAConvergenceRequest(BaseModel):
    payload: dict[str, Any]
    levels: int = 3          # successive 4-way refinements of the stored mesh (1..5)


@app.post("/api/fea/convergence")
def api_fea_convergence(req: FEAConvergenceRequest):
    """Mesh-refinement study for a stored fea payload.

    Solves the model on the stored mesh and on ``levels`` midpoint refinements
    of it (BCs carried to the child facets) and reports energy and the peak
    field value per level, with an observed order and Richardson estimate
    where the sequence is in its asymptotic range. Elasticity and conduction.
    Estimates, not error bounds. Stops early rather than exceed 150k DOF.
    """
    from ..engine import fea as _fea
    from ..engine.errors import EvaluationError

    try:
        return _fea.convergence_study(req.payload, levels=req.levels)
    except EvaluationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except (ValueError, np.linalg.LinAlgError) as exc:
        raise HTTPException(status_code=400, detail=f"convergence study failed: {exc}")
    except Exception as exc:
        logging.getLogger(__name__).exception("FEA convergence study crashed")
        raise HTTPException(status_code=500, detail=f"convergence study crashed: {exc!r}")


class FEAAdaptiveRequest(BaseModel):
    payload: dict[str, Any]
    levels: int = 3          # uniform refinements for the comparison curve (1..5)
    theta: float = 0.5       # Dorfler marking fraction (0 < theta <= 1)


@app.post("/api/fea/adaptive")
def api_fea_adaptive(req: FEAAdaptiveRequest):
    """Adaptive vs uniform refinement for a stored elasticity payload.

    Runs the uniform mesh study and an adaptive sequence (ZZ estimate, Dorfler
    marking on the element error contribution, newest-vertex bisection, BCs
    carried by geometry with conservation checks) to the same final DOF, and
    returns both with a comparison summary. Elasticity only.
    """
    from ..engine import fea as _fea
    from ..engine.errors import EvaluationError

    try:
        return _fea.adaptive_comparison(req.payload, levels=req.levels, theta=req.theta)
    except EvaluationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except (ValueError, np.linalg.LinAlgError) as exc:
        raise HTTPException(status_code=400, detail=f"adaptive study failed: {exc}")
    except Exception as exc:
        logging.getLogger(__name__).exception("FEA adaptive study crashed")
        raise HTTPException(status_code=500, detail=f"adaptive study crashed: {exc!r}")


# -----------------------------------------------------------------------------
# Free-body diagram: equilibrium generator and closure check
#
# The FBD is the source of truth for the equilibrium system. The generator
# emits three equations (ΣFx=0, ΣFy=0, ΣM=0) in the user-named reaction
# symbols; the user pastes them into a Given block. The closure endpoint
# re-execs the exact residual source the generator produced, so a stale
# client-side copy cannot disagree with the sheet.
# -----------------------------------------------------------------------------
class FBDEquilibriumRequest(BaseModel):
    fbd: dict


class FBDClosureRequest(BaseModel):
    fbd: dict
    # Symbol values the closure check will substitute into the residuals.
    # Named here (not read from the worksheet) because the closure check is
    # a *post-solve* verification: the caller has already run `find(...)`
    # and is handing back the solved reaction values.
    values: dict[str, float] = Field(default_factory=dict)
    tol: float = 1e-3


@app.get("/api/fbd/supports")
def api_fbd_supports():
    """Support kinds the FBD editor offers: label, reaction components, hint.

    Single source of truth is engine/fbd_equilibrium.SUPPORT_SPECS; worksheet.html reads this at
    boot instead of keeping its own copy.
    """
    from ..engine.fbd_equilibrium import SUPPORT_SPECS, _components_for

    return {
        "kinds": {
            kind: {
                "name": spec.label or kind.title(),
                "components": list(_components_for(kind)),
                "hint": spec.hint,
                "note": spec.note,
            }
            for kind, spec in SUPPORT_SPECS.items()
        }
    }


@app.post("/api/fbd/equilibrium")
def api_fbd_equilibrium(req: FBDEquilibriumRequest):
    """Generate ΣFx=0, ΣFy=0, ΣM=0 for a free-body diagram.

    Returns the equation strings the user will paste into a Given block,
    plus the residual function source the closure endpoint re-execs. A
    geometry outside the scope of engine/fbd_equilibrium.py raises
    UnsupportedFBDError, which this route turns into a 400 with the
    actionable message the generator produced.
    """
    try:
        system = build_equilibrium_system(req.fbd)
    except UnsupportedFBDError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        "unknown_symbols": system.unknown_symbols,
        "equations": system.equations,
        "residual_fn_source": system.residual_fn_source,
        # The Given-block text the user pastes, ready to go. Three lines,
        # each the string form of one equation. A guess line for each
        # unknown is also included so the user does not have to type them.
        "given_block": "\n".join(
            [f"{s} : 1" for s in system.unknown_symbols]
            + ["Given"]
            + system.equations
            + [f"sol : find({', '.join(system.unknown_symbols)})"]
        ),
    }


@app.post("/api/fbd/closure")
def api_fbd_closure(req: FBDClosureRequest):
    """Check that a solved set of reactions closes the drawn geometry.

    The caller supplies the FBD and the solved reaction values. This route
    re-execs the exact residual source the generator produced (not a
    re-derived copy), substitutes the values, and reports the residual.
    A residual above tol is the `fbd-no-closure` warning: the reactions do
    not match the drawn forces, usually because the author edited a force
    after solving.
    """
    try:
        system = build_equilibrium_system(req.fbd)
    except UnsupportedFBDError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    ns: dict = {}
    # The residual source is generated by build_equilibrium_system from the
    # same geometry the equations came from, so it cannot disagree with the
    # Given block. Do not re-derive the equations here.
    exec(system.residual_fn_source, ns)
    missing = [s for s in system.unknown_symbols if s not in req.values]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"Closure check needs values for: {', '.join(missing)}",
        )
    scope = {s: float(req.values[s]) for s in system.unknown_symbols}
    try:
        fx, fy, mz = ns["_residuals"](scope)
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Residual evaluation failed: {exc}",
        )
    worst = max(abs(fx), abs(fy), abs(mz))
    return {
        "ok": worst <= req.tol,
        "residuals": {"fx": fx, "fy": fy, "mz": mz},
        "worst": worst,
        "tol": req.tol,
    }


# ---------------------------------------------------------------------------
# Console entry point for the installed wheel: `lamath`.
#
# Serves the *existing* `app` object through uvicorn. Binds to 127.0.0.1
# only, picks a free port when none is given, and optionally opens a browser
# once the socket is reachable. This is the same process uvicorn would run
# in development (`uvicorn calcbook.api.app:app`); nothing is reinitialised.
# ---------------------------------------------------------------------------
def _pick_free_port(host: str = "127.0.0.1") -> int:
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((host, 0))
        return s.getsockname()[1]
    finally:
        s.close()


def _wait_ready(host: str, port: int, timeout: float = 15.0) -> bool:
    import socket
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def _cli(argv: list[str] | None = None) -> int:
    import argparse
    import threading
    import webbrowser

    import uvicorn

    p = argparse.ArgumentParser(
        prog="lamath",
        description="Start the LaMaTH worksheet.",
        epilog="The bundled 3-D compressible CFD solver (pyBARAM) is a "
               "separate process launched by the frozen launcher; it is "
               "not a flag on this command. Build the single zip with "
               "build_single.cmd.",
    )
    p.add_argument("--host", default="127.0.0.1", help="Bind address (default 127.0.0.1).")
    p.add_argument("--port", type=int, default=0, help="Port (0 = pick a free port).")
    p.add_argument("--no-browser", action="store_true", help="Do not open a browser.")
    p.add_argument(
        "--workers", type=int, default=1,
        help="Uvicorn worker count. Must be 1: custom units are stored in a "
             "process-level registry (units.py:_CUSTOM_UNIT_DEFS), so a "
             "multi-worker deployment would evaluate the same worksheet "
             "differently on different workers. The 3-D CFD solver is a "
             "separate child process and is unaffected by this setting.",
    )
    args = p.parse_args(argv)
    if args.workers != 1:
        p.error("--workers must be 1 for the built-in launcher; custom units "
                "are per-process. Run behind an external load balancer with "
                "sticky sessions if you need more throughput.")

    host = args.host
    port = args.port or _pick_free_port(host)

    def _open_later():
        if not args.no_browser and _wait_ready(host, port):
            webbrowser.open(f"http://{host}:{port}/")

    threading.Thread(target=_open_later, daemon=True).start()

    # Pass the imported `app` object directly. `uvicorn.run("calcbook.api.app:app")`
    # would import this module a second time under a different name in some
    # launchers; passing the object avoids that.
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


def _polygon_self_intersects(poly: list[tuple[float, float]]) -> bool:
    """True if the closed outline is not simple.

    Catches proper crossings, a vertex touching a non-adjacent edge,
    coincident non-adjacent vertices, collinear overlap, and 180-degree
    spikes (an edge that doubles back on its predecessor).
    """
    pts = []
    for p in poly:                           # ignore repeated points
        if not pts or p != pts[-1]:
            pts.append(p)
    while len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    n = len(pts)
    if n < 3:
        return False
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    scale = max(max(xs) - min(xs), max(ys) - min(ys), 1e-300)
    tol = 1e-12 * scale * scale

    def orient(a, b, c):
        v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        return 0 if abs(v) <= tol else (1 if v > 0 else -1)

    def on_seg(a, b, p):                     # p collinear with a-b and inside its box
        return (min(a[0], b[0]) - 1e-12 * scale <= p[0] <= max(a[0], b[0]) + 1e-12 * scale
                and min(a[1], b[1]) - 1e-12 * scale <= p[1] <= max(a[1], b[1]) + 1e-12 * scale)

    def segs_touch(p1, p2, p3, p4) -> bool:
        o1, o2 = orient(p1, p2, p3), orient(p1, p2, p4)
        o3, o4 = orient(p3, p4, p1), orient(p3, p4, p2)
        if o1 != o2 and o3 != o4:
            return True
        return ((o1 == 0 and on_seg(p1, p2, p3)) or (o2 == 0 and on_seg(p1, p2, p4))
                or (o3 == 0 and on_seg(p3, p4, p1)) or (o4 == 0 and on_seg(p3, p4, p2)))

    for i in range(n):
        a, b, c = pts[i], pts[(i + 1) % n], pts[(i + 2) % n]
        # adjacent edges a-b, b-c: a spike folds back on itself
        if orient(a, b, c) == 0 and (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1]) < 0:
            return True
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue                     # edges n-1 and 0 are adjacent
            if segs_touch(a, b, pts[j], pts[(j + 1) % n]):
                return True
    return False

# Target min angle for the automatic improvement of the base polygon mesh. Above
# the 15 deg gate (fea_quality.MIN_ANGLE_THRESHOLD_DEG) for margin, and below the
# ~20.7 deg bound up to which Ruppert-style refinement is known to terminate.
_FEA_AUTO_MIN_ANGLE_DEG = 20.0


class _PolygonEdgeIndex:
    """Nearest-edge lookup over the combined outer + holes edge list.

    Edge indices: 0..len(poly)-1 for the outline (edge i = vertex i -> i+1,
    wrapping), then hole 0's edges, hole 1's edges, ... in input order.
    Built once per request so the per-facet cost is one vectorised pass.
    """

    def __init__(self, poly, holes=None):
        loops = [list(poly)] + [list(h) for h in (holes or [])]
        starts, ends = [], []
        for loop in loops:
            n = len(loop)
            for i in range(n):
                starts.append(loop[i])
                ends.append(loop[(i + 1) % n])
        self._a = np.asarray(starts, dtype=float).reshape(-1, 2)
        self._d = np.asarray(ends, dtype=float).reshape(-1, 2) - self._a
        self._len2 = (self._d ** 2).sum(axis=1)
        allp = self._a
        diag = float(np.hypot(*(allp.max(axis=0) - allp.min(axis=0)))) if len(allp) else 0.0
        self._tol2 = (1e-9 * max(1.0, diag)) ** 2

    def classify(self, mx: float, my: float) -> int | None:
        """Index of the edge nearest (mx, my) if within tolerance, else None."""
        m = np.array([mx, my], dtype=float)
        safe = np.where(self._len2 > self._tol2, self._len2, 1.0)
        t = np.clip(((m - self._a) * self._d).sum(axis=1) / safe, 0.0, 1.0)
        dist2 = ((m - (self._a + t[:, None] * self._d)) ** 2).sum(axis=1)
        dist2[self._len2 <= self._tol2] = np.inf     # zero-length edges own no facets
        i = int(np.argmin(dist2))
        return i if dist2[i] <= self._tol2 else None


def _classify_polygon_edge(
    mx: float,
    my: float,
    poly: list[tuple[float, float]],
    holes: list[list[tuple[float, float]]] | None = None,
) -> int | None:
    """Persistent edge index for a boundary-facet midpoint, or None.

    0..len(poly)-1 are outline edges; len(poly).. are hole edges (hole 0
    first). Tolerance is 1e-9 * max(1, bounding-box diagonal). Prefer
    ``_PolygonEdgeIndex`` when classifying many points.
    """
    return _PolygonEdgeIndex(poly, holes).classify(mx, my)


def _parse_loop(raw, name: str) -> list[tuple[float, float]]:
    try:
        pts = [(float(p[0]), float(p[1])) for p in (raw or [])]
    except (TypeError, ValueError, IndexError):
        raise HTTPException(status_code=400, detail=f"{name} must be a list of [x, y] pairs")
    if len(pts) < 3:
        raise HTTPException(status_code=400, detail=f"{name} must have at least 3 vertices")
    if not all(np.isfinite(c) for p in pts for c in p):
        raise HTTPException(status_code=400, detail=f"{name} contains a non-finite coordinate")
    return pts


def _loops_touch(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> bool:
    """True if any edge of closed loop ``a`` crosses, touches or overlaps any edge of ``b``."""
    pts = a + b
    scale = max(np.ptp([p[0] for p in pts]), np.ptp([p[1] for p in pts]), 1e-300)
    eps_area, eps_len = 1e-12 * scale * scale, 1e-12 * scale

    def orient(p, q, r):
        v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return 0 if abs(v) <= eps_area else (1 if v > 0 else -1)

    def on_seg(p, q, r):
        return (min(p[0], q[0]) - eps_len <= r[0] <= max(p[0], q[0]) + eps_len
                and min(p[1], q[1]) - eps_len <= r[1] <= max(p[1], q[1]) + eps_len)

    for i in range(len(a)):
        p1, p2 = a[i], a[(i + 1) % len(a)]
        for j in range(len(b)):
            p3, p4 = b[j], b[(j + 1) % len(b)]
            o1, o2, o3, o4 = orient(p1, p2, p3), orient(p1, p2, p4), orient(p3, p4, p1), orient(p3, p4, p2)
            if o1 != o2 and o3 != o4:
                return True
            if ((o1 == 0 and on_seg(p1, p2, p3)) or (o2 == 0 and on_seg(p1, p2, p4))
                    or (o3 == 0 and on_seg(p3, p4, p1)) or (o4 == 0 and on_seg(p3, p4, p2))):
                return True
    return False


def _point_in_loop(pt: tuple[float, float], loop: list[tuple[float, float]]) -> bool:
    """Even-odd ray cast. Callers guarantee pt is not on the loop's boundary."""
    x, y = pt
    inside = False
    n = len(loop)
    for i in range(n):
        (x1, y1), (x2, y2) = loop[i], loop[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def _validate_polygon_with_holes(poly, holes) -> None:
    """400 unless the outline is simple and every hole is a simple loop strictly
    inside it, disjoint from the outline and from every other hole."""
    if _polygon_self_intersects(poly):
        raise HTTPException(
            status_code=400,
            detail="polygon is self-intersecting; redraw without crossing edges",
        )
    for i, h in enumerate(holes):
        if _polygon_self_intersects(h):
            raise HTTPException(status_code=400, detail=f"holes[{i}] is self-intersecting")
        if _loops_touch(poly, h):
            raise HTTPException(
                status_code=400, detail=f"holes[{i}] crosses or touches the outline")
        if not _point_in_loop(h[0], poly):
            raise HTTPException(status_code=400, detail=f"holes[{i}] lies outside the outline")
        for j in range(i):
            if _loops_touch(holes[j], h):
                raise HTTPException(
                    status_code=400, detail=f"holes[{j}] and holes[{i}] overlap or touch")
            if _point_in_loop(h[0], holes[j]) or _point_in_loop(holes[j][0], h):
                raise HTTPException(
                    status_code=400, detail=f"holes[{i}] and holes[{j}] are nested")


def _mesh_quality_422(quality: dict, stage: str) -> JSONResponse:
    """422 for a mesh that fails the quality gate; the body keeps ``detail`` a string
    because the editor displays it verbatim."""
    return JSONResponse(
        status_code=422,
        content={
            "status": "error",
            "detail": f"mesh quality gate failed after {stage}: " + "; ".join(quality["failures"]),
            "mesh_quality": {
                "min_angle_deg": quality["min_angle_deg"],
                "max_aspect_ratio": quality["max_aspect_ratio"],
            },
            "failures": quality["failures"],
        },
    )


def _triangulate_polygon(poly):
    """Triangulate a simple polygon. Returns (nodes, tris).

    ``nodes`` is the input outline, de-duplicated and made counter-clockwise;
    every outline vertex (including collinear ones) is a node, so mesh
    boundary facets always lie on the drawn edges.

    Robustness rules (the old ear clipper failed on all of these):
      * consecutive duplicate points (a double-click, snapping) are dropped;
      * a closing point equal to the first is dropped;
      * vertices lying on a straight run are removed for ear clipping and
        re-inserted afterwards by fan-splitting the one triangle that owns
        that boundary edge, so no zero-area triangle is ever produced;
      * an ear is blocked only by a vertex that lies inside it or on its
        diagonal, never by a vertex coincident with the ear's corners.
    """
    pts = [(float(x), float(y)) for x, y in poly]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    scale = max(max(xs) - min(xs), max(ys) - min(ys), 1e-300)
    eps = 1e-12 * scale * scale          # area tolerance
    dtol = 1e-9 * scale                   # distance tolerance

    def same(p, q):
        return abs(p[0] - q[0]) <= dtol and abs(p[1] - q[1]) <= dtol

    clean = []
    for p in pts:
        if not clean or not same(p, clean[-1]):
            clean.append(p)
    while len(clean) > 1 and same(clean[0], clean[-1]):
        clean.pop()
    pts = clean
    if len(pts) < 3:
        raise ValueError("polygon has fewer than 3 distinct vertices")

    area2 = 0.0
    for i in range(len(pts)):
        j = (i + 1) % len(pts)
        area2 += pts[i][0] * pts[j][1] - pts[j][0] * pts[i][1]
    if abs(area2) <= eps:
        raise ValueError("polygon has zero area (all vertices are collinear)")
    if area2 < 0:
        pts.reverse()
    n = len(pts)

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    # --- peel off straight-through (collinear) vertices ---
    V = list(range(n))
    removed = []                           # original indices of collinear vertices
    changed = True
    while changed and len(V) > 3:
        changed = False
        for pos in range(len(V)):
            ip, ic, inx = V[pos - 1], V[pos], V[(pos + 1) % len(V)]
            a, b, c = pts[ip], pts[ic], pts[inx]
            dot = (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1])
            if abs(cross(a, b, c)) <= eps and dot > 0:
                removed.append(ic)
                V.pop(pos)
                changed = True
                break

    def in_or_on_tri(p, a, b, c):
        d1, d2, d3 = cross(a, b, p), cross(b, c, p), cross(c, a, p)
        neg = (d1 < -eps) or (d2 < -eps) or (d3 < -eps)
        posi = (d1 > eps) or (d2 > eps) or (d3 > eps)
        return not (neg and posi)

    # --- ear clipping on the reduced polygon ---
    tris = []
    W = list(V)
    guard = 3 * len(W) * len(W) + 10
    i = 0
    while len(W) > 3:
        guard -= 1
        if guard < 0:
            raise ValueError("polygon is not simple (or is degenerate)")
        m = len(W)
        ip, ic, inx = W[(i - 1) % m], W[i % m], W[(i + 1) % m]
        a, b, c = pts[ip], pts[ic], pts[inx]
        ear = cross(a, b, c) > eps
        if ear:
            for k in W:
                if k in (ip, ic, inx):
                    continue
                q = pts[k]
                if same(q, a) or same(q, b) or same(q, c):
                    continue
                if in_or_on_tri(q, a, b, c):
                    ear = False
                    break
        if ear:
            tris.append((ip, ic, inx))
            W.pop(i % m)
            i = (i - 1) % max(len(W), 1)
        else:
            i = (i + 1) % m
    if len(W) == 3:
        if cross(pts[W[0]], pts[W[1]], pts[W[2]]) <= eps:
            raise ValueError("polygon is not simple (or is degenerate)")
        tris.append((W[0], W[1], W[2]))

    # --- re-insert collinear vertices by fan-splitting the owning triangle ---
    if removed:
        remaining = list(V)
        # group removed vertices by the reduced-polygon edge they sit on
        by_edge = {}
        for r in removed:
            for e in range(len(remaining)):
                u, v = remaining[e], remaining[(e + 1) % len(remaining)]
                a, b, p = pts[u], pts[v], pts[r]
                if abs(cross(a, b, p)) <= eps * 4 + 1e-9 * scale * scale:
                    t = ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1]))
                    L2 = (b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2
                    if -1e-9 <= t / L2 <= 1 + 1e-9:
                        by_edge.setdefault((u, v), []).append((t / L2, r))
                        break
        for (u, v), items in by_edge.items():
            items.sort()
            chain = [u] + [r for _, r in items] + [v]
            owner = None
            for ti, (p0, p1, p2) in enumerate(tris):
                if (p0, p1) == (u, v):
                    owner, opp = ti, p2
                elif (p1, p2) == (u, v):
                    owner, opp = ti, p0
                elif (p2, p0) == (u, v):
                    owner, opp = ti, p1
                if owner is not None:
                    break
            if owner is None:
                raise ValueError("polygon is not simple (or is degenerate)")
            tris.pop(owner)
            for x, y in zip(chain[:-1], chain[1:]):
                tris.append((x, y, opp))

    # --- validate: positive areas that sum to the polygon area ---
    total = 0.0
    for (p, q, r) in tris:
        ar = cross(pts[p], pts[q], pts[r])
        if ar <= eps:
            raise ValueError("polygon is not simple (or is degenerate)")
        total += ar
    if abs(total - abs(area2)) > 1e-7 * abs(area2):
        raise ValueError("polygon is not simple (or is degenerate)")
    return pts, tris


def _refine_triangles(nodes, tris, depth):
    """4-way midpoint subdivision, `depth` times. Returns (nodes, tris)."""
    n = [(float(x), float(y)) for x, y in nodes]
    t = [list(tri) for tri in tris]
    for _ in range(max(0, int(depth))):
        new_t = []
        edge_map = {}
        def midpoint(a, b):
            key = (a, b) if a < b else (b, a)
            if key in edge_map:  # noqa: B023 (called in the iteration that defines it)
                return edge_map[key]  # noqa: B023
            mid = len(n)
            n.append(((n[a][0] + n[b][0]) / 2.0, (n[a][1] + n[b][1]) / 2.0))
            edge_map[key] = mid  # noqa: B023
            return mid
        for (i, j, k) in t:
            m1 = midpoint(i, j)
            m2 = midpoint(j, k)
            m3 = midpoint(k, i)
            new_t.extend([
                [i, m1, m3], [m1, j, m2], [m3, m2, k], [m1, m2, m3],
            ])
        t = new_t
    return n, t
