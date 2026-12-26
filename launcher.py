"""Frozen entry point: the worksheet server, or (as a child process) the CFD solver."""
from __future__ import annotations

import importlib.util
import multiprocessing
import os
import runpy
import sys
from pathlib import Path


def main() -> int:
    multiprocessing.freeze_support()
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:                                   # bundled METIS / CGNS libraries
        os.environ.setdefault("PYBARAM_LIB_PATH", bundle)
    if bundle and sys.platform == "win32":
        library = Path(bundle) / "Library"       # bundled Intel MPI, if any
        folders = {p.parent for p in library.rglob("*.dll")}
        for folder in folders:
            os.environ["PATH"] = f"{folder}{os.pathsep}{os.environ.get('PATH', '')}"
            os.add_dll_directory(str(folder))
        provider = next(library.rglob("*-fi.dll"), None)
        if provider:
            os.environ.setdefault("FI_PROVIDER_PATH", str(provider.parent))
    if "--selftest-mpi" in sys.argv:
        from mpi4py import MPI
        print("MPI ok:", MPI.Get_library_version().splitlines()[0])
        return 0
    if len(sys.argv) > 2 and sys.argv[1] == "--solver":
        module = sys.argv[2]
        sys.argv = [module, *sys.argv[3:]]
        runpy.run_module(module, run_name="__main__", alter_sys=True)
        return 0
    if importlib.util.find_spec("launch_lamath"):     # the project's own entry point
        runpy.run_module("launch_lamath", run_name="__main__", alter_sys=True)
        return 0
    from calcbook.api.app import _cli
    return _cli()


if __name__ == "__main__":
    sys.exit(main())
