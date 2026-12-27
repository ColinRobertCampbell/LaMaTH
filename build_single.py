"""Build app + 3-D solver from ONE environment into ONE zip.

    python build_single.py --solver pybaram      (from the repo root or tools/) [--lib path/to/metis.dll --lib path/to/cgns.dll]

Install LaMaTH, the solver and pyinstaller first.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import platform
import re
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE if (HERE / "calcbook").is_dir() else HERE.parent
SEP = ";" if sys.platform == "win32" else ":"


def helper(name: str) -> Path:
    """launcher.py / check_notices.py, wherever they were copied (tools/ or the root)."""
    for path in (ROOT / "tools" / name, ROOT / name):
        if path.is_file():
            return path
    raise SystemExit(f"{name} not found: copy it to {ROOT / 'tools'}")
LICENSE_FILE = re.compile(r"(licen[sc]e|copying|notice|authors)", re.I)


def licences(target: Path) -> None:
    """Copy the licence files of every installed distribution (a superset of what is bundled)."""
    for dist in metadata.distributions():
        for entry in dist.files or []:
            if LICENSE_FILE.match(entry.name) and not entry.name.endswith((".py", ".pyc")):
                source = Path(dist.locate_file(entry))
                if source.is_file():
                    folder = target / str(dist.metadata["Name"])
                    folder.mkdir(parents=True, exist_ok=True)
                    shutil.copy(source, folder / entry.name)


def mpi_files() -> list[tuple[Path, str]]:
    """(file, folder in the bundle) for a pip MPI runtime; it is loaded at run time, so
    PyInstaller cannot find it. impi-rt keeps its Library/bin layout, providers included."""
    prefix, found = Path(sys.prefix).resolve(), {}
    for dist in metadata.distributions():
        name = str(dist.metadata["Name"]).lower().replace("_", "-")
        if name not in ("mpich", "openmpi", "impi-rt"):
            continue
        for entry in dist.files or []:
            path = Path(dist.locate_file(entry)).resolve()
            if not path.is_file() or not path.is_relative_to(prefix):
                continue
            rel = path.relative_to(prefix)
            if name == "impi-rt" and rel.parts[0] == "Library" and path.suffix.lower() in (".dll", ".exe"):
                found[path] = str(rel.parent)
            elif re.match(r"libmpi(\.so.*|\..*dylib)?$", path.name):
                found[path] = "."
    return sorted(found.items())


def notices(solver: str, licence_dir: Path, out: Path) -> None:
    text = (ROOT / "THIRD_PARTY_NOTICES").read_text("utf-8")
    block = re.compile(r"=+\npyHANEU .*?(?==+\npyBaram )", re.S)
    if solver != "pyhaneu":
        text = block.sub("", text)
    elif "<<UNFILLED" in text:
        lines = [ln.strip() for f in licence_dir.glob("*/*") if f.parent.name.lower() == "pyhaneu"
                 for ln in f.read_text("utf-8", "replace").splitlines()
                 if ln.strip().lower().startswith("copyright (c)")]
        if not lines:
            raise SystemExit("No copyright line found in pyHANEU's licence; fill THIRD_PARTY_NOTICES")
        text = re.sub(r"<<UNFILLED.*?>>", lambda _: "\n".join(dict.fromkeys(lines)), text)
    out.write_text(text, encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--solver", choices=("pyhaneu", "pybaram"), default="pyhaneu")
    ap.add_argument("--lib", action="append", default=[], help="native library to bundle (repeat)")
    args = ap.parse_args()
    for name in ("calcbook", args.solver, "PyInstaller", "mpi4py"):
        if not importlib.util.find_spec(name):
            raise SystemExit(f"{name} is not installed in this environment")
    launcher, gate = helper("launcher.py"), helper("check_notices.py")   # fail before the long build
    if not (ROOT / "THIRD_PARTY_NOTICES").is_file():
        raise SystemExit(f"THIRD_PARTY_NOTICES not found in {ROOT}")
    if subprocess.run([sys.executable, "-c", "from mpi4py import MPI"]).returncode:
        raise SystemExit("MPI cannot load, so 3-D solves would fail. Run: pip install impi-rt "
                         "(or install Microsoft MPI), then build again.")

    cmd = [sys.executable, "-m", "PyInstaller", str(launcher), "--name", "LaMaTH", "--console",
           "--noconfirm", "--clean", "--onedir", "--workpath", str(ROOT / "build"),
           "--distpath", str(ROOT / "dist"), "--specpath", str(ROOT / "build"), "--paths", str(ROOT)]
    # Carried over from build_windows.cmd
    if (ROOT / "launch_lamath.py").is_file():
        cmd += ["--hidden-import", "launch_lamath"]
    for mod in ("matplotlib.backends.backend_svg", "matplotlib.backends.backend_pdf", "scipy.signal",
                "scipy.integrate", "scipy.optimize", "scipy.interpolate", "scipy.special",
                "scipy.stats", "scipy.constants", "scipy._lib.array_api_compat.numpy"):
        cmd += ["--hidden-import", mod]
    for pkg in ("uvicorn", "pint", "scipy", "numpy", "sympy", "fluids", "CoolProp",
                "spellchecker", "fastapi", "pydantic"):
        if importlib.util.find_spec(pkg):
            cmd += ["--collect-all", pkg]
    cmd += ["--recursive-copy-metadata", "LaMaTH"]
    for src in ("LICENSE", "README.md", "calcbook/legal/COMMERCIAL.md", "calcbook/legal/CLA.md",
                "calcbook/legal/LEGAL-NOTICES.md"):
        if (ROOT / src).is_file():
            cmd += ["--add-data", f"{ROOT / src}{SEP}calcbook/legal"]
    # The solver reads its own source at runtime (inspect.getsource), so its .py files must ship.
    cmd += ["--collect-submodules", args.solver, "--collect-data", args.solver]
    spec = importlib.util.find_spec(args.solver)
    cmd += ["--add-data", f"{Path(spec.origin).parent}{';' if sys.platform == 'win32' else ':'}{args.solver}"]
    for pkg in ("apscheduler", "auditchain", "mpi4py", "python_multipart"):
        if importlib.util.find_spec(pkg):
            cmd += ["--collect-submodules", pkg]
    for pkg in ("skfem", "matplotlib"):
        if importlib.util.find_spec(pkg):
            cmd += ["--collect-data", pkg]
    templates = importlib.util.find_spec("calcbook.templates")
    if templates:                       # read from disk by discover_templates()
        cmd += ["--add-data", f"{Path(templates.origin).parent}{';' if sys.platform == 'win32' else ':'}calcbook/templates"]
    mpi = mpi_files()
    if not mpi:
        print("WARNING: no pip MPI runtime to bundle; every target PC needs MPI installed")
    for path, folder in mpi:
        cmd += ["--add-binary", f"{path}{SEP}{folder}"]
    cmd += ["--collect-data", "mpi4py"]
    cmd += ["--collect-data", "calcbook", "--collect-submodules", "calcbook"]
    cmd += ["--collect-data", "calcbook", "--collect-submodules", "calcbook"]
    cmd += ["--hidden-import", "_mpi_dll_path"]   # mpi4py loads it with __import__()
    # mpi4py picks MPI.<abi> at run time, so add every variant explicitly
    mpi4py_dir = Path(importlib.util.find_spec("mpi4py").origin).parent
    for ext in [*mpi4py_dir.glob("MPI.*.so"), *mpi4py_dir.glob("MPI.*.pyd")]:
        cmd += ["--add-binary", f"{ext}{';' if sys.platform == 'win32' else ':'}mpi4py"]
    cmd += ["--exclude-module", "numba.tests", "--exclude-module", "numba.cuda.tests"]
    for lib in args.lib:
        if not Path(lib).is_file():
            raise SystemExit(f"--lib {lib}: not found")
        cmd += ["--add-binary", f"{Path(lib).resolve()}{';' if sys.platform == 'win32' else ':'}."]
    # many-core PCs: stops PyInstaller's child processes running out of memory
    env = dict(os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    subprocess.run(cmd, check=True, cwd=ROOT, env=env)

    app = ROOT / "dist" / "LaMaTH"
    exe = str(app / ("LaMaTH.exe" if sys.platform == "win32" else "LaMaTH"))
    tests = [["--selftest-mpi"], ["--solver", args.solver, "--help"]]
    if (ROOT / "launch_lamath.py").is_file():
        tests.append(["--selftest-scipy"])
    for test in tests:
        clean = dict(env)
        if sys.platform == "win32":          # do not borrow DLLs from the build PC's PATH
            root = os.environ.get("SystemRoot", r"C:\Windows")
            clean["PATH"] = f"{root}\\System32;{root}"
        if subprocess.run([exe, *test], env=clean).returncode != 0:
            raise SystemExit(f"Self-test {' '.join(test)} failed. Do NOT distribute this build.")
    licences(app / "licenses")
    notices(args.solver, app / "licenses", app / "THIRD_PARTY_NOTICES")
    for name in ("LICENSE", "README.md"):
        if (ROOT / name).is_file():
            shutil.copy(ROOT / name, app / name)
    version = metadata.version("LaMaTH")
    archive = shutil.make_archive(str(ROOT / "dist" / f"LaMaTH-{version}-{platform.system().lower()}"),
                                  "zip", ROOT / "dist", "LaMaTH")
    check = subprocess.run([sys.executable, str(gate), archive])
    print("built", archive)
    return check.returncode


if __name__ == "__main__":
    sys.exit(main())
