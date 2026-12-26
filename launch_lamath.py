"""Standalone LaMaTH launcher."""
import os
import sys
from pathlib import Path

# Set these before importing the numerical libraries.
for name in (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
):
    os.environ[name] = "4"

os.environ["OPENBLAS_VERBOSE"] = "0"
os.environ["MPLBACKEND"] = "Agg"

# Keep runtime caches in a writable, per-user location.
data_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "LaMaTH"
data_dir.mkdir(parents=True, exist_ok=True)
cache_dir = data_dir / "matplotlib"
cache_dir.mkdir(exist_ok=True)
os.environ["MPLCONFIGDIR"] = str(cache_dir)


def selftest_scipy():
    """Used by the build scripts: exercise SciPy, then exit without starting the server."""
    try:
        from scipy import constants, integrate, interpolate, linalg, optimize, signal, special, stats

        assert abs(integrate.quad(lambda x: x, 0, 1)[0] - 0.5) < 1e-9
        assert abs(optimize.brentq(lambda x: x * x - 2, 0, 2) - 2 ** 0.5) < 1e-9
        assert abs(float(interpolate.interp1d([0, 1], [0, 2])(0.5)) - 1) < 1e-9
        assert abs(linalg.solve([[2.0]], [4.0])[0] - 2) < 1e-9
        assert len(signal.convolve([1, 1], [1, 1])) == 3
        assert abs(special.gamma(5) - 24) < 1e-9
        assert abs(stats.norm.cdf(0) - 0.5) < 1e-9
        assert constants.g > 9.8
    except Exception:
        import traceback
        traceback.print_exc()
        return 1        # no input() prompt here: a build script is waiting
    print("SciPy self-test OK")
    return 0


def main():
    from multiprocessing import freeze_support
    freeze_support()

    if "--selftest-scipy" in sys.argv[1:]:
        return selftest_scipy()

    from calcbook.api.app import _cli

    # Fixed port preserves browser-local storage between launches.
    # The existing CLI otherwise selects a different port each time.
    return _cli(["--host", "127.0.0.1", "--port", "8190"])


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        import traceback
        traceback.print_exc()
        input("\nLaMaTH could not start. Press Enter to close.")
        sys.exit(1)