@echo off
rem usage: build_single.cmd C:\path\to\solver-source pybaram
setlocal
cd /d "%~dp0"
if "%~2"=="" (echo usage: build_single.cmd SOLVER_SOURCE pyhaneu^|pybaram ^& exit /b 1)
if not exist .venv-dist python -m venv .venv-dist || exit /b 1
call .venv-dist\Scripts\activate.bat
pip install ".[all]" "pyinstaller>=6" mpi4py impi-rt python-multipart "%~1" || exit /b 1
if exist tools\build_single.py (python tools\build_single.py --solver %2) else (python build_single.py --solver %2)
