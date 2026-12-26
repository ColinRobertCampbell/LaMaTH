"""Regression, statistics, curve fitting, smoothing, and interpolation.

All functions are DIMENSIONLESS: normalise units before calling, exactly
as the ODE solvers already require. This keeps a regression slope
meaningless-but-well-defined instead of guessing which column owns
which unit.

SciPy is imported lazily (see ``_scipy``), matching odes.py. NumPy alone is
enough for the original set, fit/fit_exp/fit_power/fit_log, the moving-average
branch of ``smooth``, fft/ifft/fftfreq, convolve, number theory and finance.
"""
from __future__ import annotations
import math
import numpy as np
import pint
import sympy as sp
from .errors import EvaluationError
from .units import ureg


def _arr(v, label: str) -> np.ndarray:
    """A worksheet value -> 1-D float array. Rejects units and 2-D."""
    if isinstance(v, pint.Quantity):
        if isinstance(v.magnitude, sp.MatrixBase):
            # A dimensionless Quantity(Matrix) is the wrapper that
            # _stack_values() puts on for(...) results: unwrap it. Only a
            # Quantity with actual units is a unit-tagged matrix.
            if not v.dimensionless:
                raise EvaluationError(
                    f"{label} must be a vector of scalars, not a unit-tagged "
                    f"matrix; divide by its unit first")
            v = v.magnitude
        else:
            if not v.dimensionless:
                raise EvaluationError(
                    f"{label} must be dimensionless (got {v.units}); data analysis "
                    f"functions do not support units yet")
            v = v.magnitude
    if isinstance(v, sp.MatrixBase):
        if v.cols != 1 and v.rows != 1:
            raise EvaluationError(f"{label} must be a column or row vector, got {v.shape}")
        # iterating a SymPy Matrix yields every entry in row-major order,
        # so column and row vectors both flatten correctly
        return np.asarray([float(c) for c in v], dtype=float)
    if isinstance(v, (int, float)):
        return np.asarray([float(v)], dtype=float)
    if isinstance(v, (list, tuple)):
        return np.asarray([float(x) for x in v], dtype=float)
    raise EvaluationError(f"{label} must be a vector, got {type(v).__name__}")


def _pair(xs, ys):
    x = _arr(xs, "x"); y = _arr(ys, "y")
    if x.size != y.size:
        raise EvaluationError(f"x has {x.size} points but y has {y.size}")
    if x.size < 2:
        raise EvaluationError("Need at least two (x, y) points")
    m = np.isfinite(x) & np.isfinite(y)
    if not m.all():
        raise EvaluationError(f"{(~m).sum()} non-finite point(s) in the data")
    return x, y


# ---- regression ---------------------------------------------------------
def _f_slope(y, x):
    x, y = _pair(x, y)
    return ureg.Quantity(float(np.polyfit(x, y, 1)[0]))

def _f_intercept(y, x):
    x, y = _pair(x, y)
    return ureg.Quantity(float(np.polyfit(x, y, 1)[1]))

def _f_regress(y, x):
    """Least-squares (m, b, r²) for y = m*x + b, as a 3-vector."""
    x, y = _pair(x, y)
    m, b = np.polyfit(x, y, 1)
    yhat = m * x + b
    ss_res = float(np.sum((y - yhat) ** 2))
    ss_tot = float(np.sum((y - np.mean(y)) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else (1.0 if ss_res == 0 else 0.0)
    return sp.Matrix([float(m), float(b), r2])

def _f_polyfit(y, x, degree):
    x, y = _pair(x, y)
    d = int(round(float(degree.magnitude if isinstance(degree, pint.Quantity) else degree)))
    if d < 1 or d > 10:
        raise EvaluationError("polyfit degree must be 1..10")
    if x.size <= d:
        raise EvaluationError(f"polyfit needs more than {d} points (got {x.size})")
    return sp.Matrix([float(c) for c in np.polyfit(x, y, d)])


# ---- statistics ---------------------------------------------------------
def _f_mean(data):
    a = _arr(data, "data")
    if a.size == 0: raise EvaluationError("mean of an empty vector")
    return ureg.Quantity(float(np.mean(a)))

def _f_median(data):
    a = _arr(data, "data")
    if a.size == 0: raise EvaluationError("median of an empty vector")
    return ureg.Quantity(float(np.median(a)))

def _f_stdev(data):
    a = _arr(data, "data")
    if a.size < 2: raise EvaluationError("stdev needs at least two values")
    return ureg.Quantity(float(np.std(a, ddof=1)))

def _f_histogram(data, bins=10):
    a = _arr(data, "data")
    n = int(round(float(bins.magnitude if isinstance(bins, pint.Quantity) else bins)))
    if n < 1: raise EvaluationError("histogram needs at least one bin")
    counts, edges = np.histogram(a, bins=n)
    rows = [[float(edges[i]), float(edges[i + 1]), float(counts[i])] for i in range(n)]
    return sp.Matrix(rows)


# ---- interpolation ------------------------------------------------------
def _f_interp(x_new, x, y):
    x, y = _pair(x, y)
    order = np.argsort(x)
    xn = _arr(x_new, "x_new")
    out = np.interp(xn, x[order], y[order])
    if out.size == 1 and not isinstance(x_new, sp.MatrixBase):
        return ureg.Quantity(float(out[0]))
    return sp.Matrix([float(v) for v in out])


# ---- shared helpers for the extended set --------------------------------
def _scipy(module: str):
    """Lazy SciPy submodule import with the same hint odes.py gives."""
    import importlib
    try:
        return importlib.import_module(module)
    except ImportError:
        raise EvaluationError(
            f"This function needs SciPy (pip install scipy); {module} is unavailable") from None


def _sc(v, label: str) -> float:
    """Dimensionless real scalar -> float."""
    if isinstance(v, pint.Quantity):
        if isinstance(v.magnitude, sp.MatrixBase):
            raise EvaluationError(f"{label} must be a scalar, got a matrix")
        if not v.dimensionless:
            raise EvaluationError(
                f"{label} must be dimensionless (got {v.units}); data analysis "
                f"functions do not support units yet")
        v = v.magnitude
    if isinstance(v, sp.MatrixBase):
        raise EvaluationError(f"{label} must be a scalar, got a matrix")
    if isinstance(v, complex) and v.imag != 0:
        raise EvaluationError(f"{label} must be real")
    return float(getattr(v, "real", v))


def _int(v, label: str, lo: int | None = None, hi: int | None = None) -> int:
    x = _sc(v, label)
    if not math.isfinite(x) or x != int(x):
        raise EvaluationError(f"{label} must be a whole number, got {x:g}")
    n = int(x)
    if (lo is not None and n < lo) or (hi is not None and n > hi):
        raise EvaluationError(f"{label} must be in [{lo}, {hi}], got {n}")
    return n


def _is_vec(v) -> bool:
    if isinstance(v, pint.Quantity):
        v = v.magnitude
    return isinstance(v, (sp.MatrixBase, list, tuple, np.ndarray))


def _carr(v, label: str) -> np.ndarray:
    """Like _arr but keeps complex entries (for fft/ifft)."""
    if isinstance(v, pint.Quantity):
        if not v.dimensionless:
            raise EvaluationError(f"{label} must be dimensionless (got {v.units})")
        v = v.magnitude
    if isinstance(v, sp.MatrixBase):
        if v.cols != 1 and v.rows != 1:
            raise EvaluationError(f"{label} must be a column or row vector, got {v.shape}")
        return np.asarray([complex(c) for c in v], dtype=complex)
    if isinstance(v, (int, float, complex)):
        return np.asarray([complex(v)], dtype=complex)
    if isinstance(v, (list, tuple, np.ndarray)):
        return np.asarray([complex(x) for x in v], dtype=complex)
    raise EvaluationError(f"{label} must be a vector, got {type(v).__name__}")


def _col(a: np.ndarray) -> sp.Matrix:
    a = np.asarray(a).ravel()
    if np.iscomplexobj(a):
        return sp.Matrix([complex(x) for x in a])
    return sp.Matrix([float(x) for x in a])


def _stacked_col(a: np.ndarray) -> pint.Quantity:
    """Column vector wrapped the way _stack_values() wraps for(...) results.

    Analysis helpers receive a dimensionless Quantity(Matrix) from for(),
    so they must return one; otherwise x : lowpass(for(...), …) has a
    different type from for(...) and the next analysis call sees a
    different branch.
    """
    return ureg.Quantity(_col(a), ureg.dimensionless)


def _out(a: np.ndarray, vector: bool):
    """Scalar Quantity for scalar inputs, stacked column otherwise."""
    a = np.asarray(a)
    if not vector and a.size == 1:
        x = a.ravel()[0]
        return ureg.Quantity(complex(x) if np.iscomplexobj(a) else float(x))
    return _stacked_col(a)


def _finite(a: np.ndarray, name: str) -> np.ndarray:
    if not np.all(np.isfinite(a)):
        raise EvaluationError(f"{name} is undefined (non-finite) for these arguments")
    return a


def _bcast(name: str, func, *args):
    """Apply func elementwise over scalars / vectors (NumPy broadcasting)."""
    vector = any(_is_vec(a) for a in args)
    arrs = [_arr(a, f"{name} argument {i + 1}") for i, a in enumerate(args)]
    try:
        res = np.asarray(func(*arrs), dtype=float)
    except ValueError as exc:
        raise EvaluationError(f"{name}: {exc}") from None
    return _out(_finite(res, name), vector)


def _sorted_xy(x, y):
    x, y = _pair(x, y)
    order = np.argsort(x, kind="stable")
    x, y = x[order], y[order]
    if np.any(np.diff(x) <= 0):
        raise EvaluationError("x values must be distinct (strictly increasing after sorting)")
    return x, y


# ---- curve fitting ------------------------------------------------------
def _fit_core(y, x, model: str, degree: int) -> np.ndarray:
    """Parameters of the chosen model.

    linear  y = m*x + b                  -> [m, b]
    poly    y = c_d x^d + ... + c_0      -> [c_d, ..., c_0]   (np.polyfit order)
    exp     y = a*exp(b*x)               -> [a, b]   (least squares on ln y)
    power   y = a*x^b                    -> [a, b]   (least squares on ln y vs ln x)
    log     y = a + b*ln(x)              -> [a, b]
    exp/power minimise error in log space, as plot(..., fit=...) does.
    """
    x, y = _pair(x, y)
    if model == "linear":
        return np.polyfit(x, y, 1)
    if model == "poly":
        if degree < 1 or degree > 10:
            raise EvaluationError("fit degree must be 1..10")
        if x.size <= degree:
            raise EvaluationError(f"poly fit of degree {degree} needs more than {degree} points (got {x.size})")
        return np.polyfit(x, y, degree)
    if model == "exp":
        if np.any(y <= 0):
            raise EvaluationError("exp fit requires all y > 0")
        b, ln_a = np.polyfit(x, np.log(y), 1)
        return np.array([math.exp(ln_a), b])
    if model == "power":
        if np.any(x <= 0) or np.any(y <= 0):
            raise EvaluationError("power fit requires all x > 0 and y > 0")
        b, ln_a = np.polyfit(np.log(x), np.log(y), 1)
        return np.array([math.exp(ln_a), b])
    if model == "log":
        if np.any(x <= 0):
            raise EvaluationError("log fit requires all x > 0")
        b, a = np.polyfit(np.log(x), y, 1)
        return np.array([a, b])
    raise EvaluationError(f"Unknown fit model {model!r}; valid: linear, poly, exp, power, log (or polyN)")


def _snap(a: np.ndarray) -> np.ndarray:
    """Zero out round-off residue (-1.9e-16 next to coefficients of order 1)."""
    a = np.array(a, dtype=float)
    a[np.abs(a) < 1e-12 * max(1.0, float(np.max(np.abs(a))))] = 0.0
    return a


def _f_fit(y, x, model="linear", degree=2):
    """fit(y, x, "linear"|"poly"|"exp"|"power"|"log", degree) -> parameter vector.

    "poly3" is shorthand for model poly with degree 3. A string model needs ``fit``
    registered with ``register_selector_functions`` in the parser; the string-free
    ``fit_exp`` / ``fit_power`` / ``fit_log`` / ``polyfit`` always work.
    """
    if not isinstance(model, str):
        raise EvaluationError('fit model must be a quoted name: "linear", "poly", "exp", "power" or "log"')
    m = model.strip().lower()
    d = _int(degree, "degree")
    if m.startswith("poly") and m[4:]:
        try:
            d = int(m[4:])
        except ValueError:
            raise EvaluationError(f"Unknown fit model {model!r}") from None
        m = "poly"
    return _col(_snap(_fit_core(y, x, m, d)))


def _f_fit_exp(y, x):   return _col(_snap(_fit_core(y, x, "exp", 0)))
def _f_fit_power(y, x): return _col(_snap(_fit_core(y, x, "power", 0)))
def _f_fit_log(y, x):   return _col(_snap(_fit_core(y, x, "log", 0)))


# ---- smoothing ----------------------------------------------------------
def _f_smooth(v, window, order=0):
    """smooth(v, window, order=0): order 0 = centred moving average (edges use the
    points available); order >= 1 = Savitzky-Golay (odd window > order, SciPy)."""
    a = _arr(v, "v")
    n = _int(window, "window", 1)
    p = _int(order, "order", 0, 10)
    if a.size == 0:
        raise EvaluationError("smooth of an empty vector")
    if n > a.size:
        raise EvaluationError(f"window ({n}) is longer than the data ({a.size})")
    if p == 0:
        k = np.ones(n)
        out = np.convolve(a, k, "same") / np.convolve(np.ones_like(a), k, "same")
    else:
        if n % 2 == 0 or n <= p:
            raise EvaluationError("Savitzky-Golay needs an odd window larger than the order")
        sig = _scipy("scipy.signal")
        out = sig.savgol_filter(a, n, p, mode="interp")
    return _stacked_col(out)


# ---- interpolation (cubic / monotone) -----------------------------------
def _interp_with(name, builder, x_new, x, y):
    x, y = _sorted_xy(x, y)
    xn = _arr(x_new, "x_new")
    if xn.size and (xn.min() < x[0] or xn.max() > x[-1]):
        raise EvaluationError(
            f"{name}: x_new must lie within the data range [{x[0]:g}, {x[-1]:g}] "
            f"(cubic extrapolation is unreliable; use interp to hold the end values)")
    out = builder(x, y)(xn)
    return _out(np.asarray(out, dtype=float), _is_vec(x_new))


def _f_spline(x_new, x, y):
    interp = _scipy("scipy.interpolate")
    return _interp_with("spline", lambda a, b: interp.CubicSpline(a, b, bc_type="not-a-knot"), x_new, x, y)


def _f_pchip(x_new, x, y):
    interp = _scipy("scipy.interpolate")
    return _interp_with("pchip", lambda a, b: interp.PchipInterpolator(a, b, extrapolate=False), x_new, x, y)


# ---- signal processing --------------------------------------------------
MAX_FFT = 2 ** 22


def _f_fft(v):
    a = _carr(v, "v")
    if a.size < 1 or a.size > MAX_FFT:
        raise EvaluationError(f"fft length must be 1..{MAX_FFT}")
    return _stacked_col(np.fft.fft(a))


def _f_ifft(v):
    a = _carr(v, "v")
    if a.size < 1 or a.size > MAX_FFT:
        raise EvaluationError(f"ifft length must be 1..{MAX_FFT}")
    r = np.fft.ifft(a)
    if np.max(np.abs(r.imag)) <= 1e-12 * max(1.0, float(np.max(np.abs(r.real)))):
        r = r.real
    return _stacked_col(r)


def _f_fftfreq(n, d=1.0):
    k = _int(n, "n", 1, MAX_FFT)
    step = _sc(d, "d")
    if step <= 0:
        raise EvaluationError("fftfreq sample spacing d must be > 0")
    return _stacked_col(np.fft.fftfreq(k, step))


def _f_convolve(a, b):
    x, h = _arr(a, "a"), _arr(b, "b")
    if x.size == 0 or h.size == 0:
        raise EvaluationError("convolve of an empty vector")
    return _stacked_col(np.convolve(x, h))


def _f_filter(b, a, v):
    """filter(b, a, v): causal IIR/FIR filter (scipy.signal.lfilter), a[0] != 0."""
    sig = _scipy("scipy.signal")
    bb, aa, x = _arr(b, "b"), _arr(a, "a"), _arr(v, "v")
    if aa.size == 0 or bb.size == 0 or aa[0] == 0:
        raise EvaluationError("filter needs non-empty b and a, with a[0] != 0")
    return _stacked_col(sig.lfilter(bb, aa, x))


def _butter(v, kind, wn, fs, order):
    sig = _scipy("scipy.signal")
    x = _arr(v, "v")
    f = _sc(fs, "fs")
    n = _int(order, "order", 1, 12)
    if f <= 0:
        raise EvaluationError("fs must be > 0")
    for w in np.atleast_1d(wn):
        if not 0 < w < f / 2:
            raise EvaluationError(f"cutoff {w:g} must be between 0 and fs/2 = {f / 2:g}")
    sos = sig.butter(n, wn, btype=kind, fs=f, output="sos")
    try:
        return _stacked_col(sig.sosfiltfilt(sos, x))   # zero-phase (forward-backward)
    except ValueError as exc:
        raise EvaluationError(f"{kind}: {exc}") from None


def _f_lowpass(v, fc, fs, order=4):
    return _butter(v, "lowpass", _sc(fc, "fc"), fs, order)

def _f_highpass(v, fc, fs, order=4):
    return _butter(v, "highpass", _sc(fc, "fc"), fs, order)

def _f_bandpass(v, f_lo, f_hi, fs, order=4):
    lo, hi = _sc(f_lo, "f_lo"), _sc(f_hi, "f_hi")
    if lo >= hi:
        raise EvaluationError("bandpass needs f_lo < f_hi")
    return _butter(v, "bandpass", [lo, hi], fs, order)


# ---- special functions (SciPy) ------------------------------------------
def _special(name):
    def call(order, x):
        fn = getattr(_scipy("scipy.special"), name)
        return _bcast(name, fn, order, x)
    call.__name__ = name
    call.__doc__ = f"{name}(order, x): scipy.special.{name}, elementwise over vectors."
    return call


# ---- probability --------------------------------------------------------
def _pos(v, label):
    s = _sc(v, label)
    if s <= 0:
        raise EvaluationError(f"{label} must be > 0")
    return s


def _f_norm_pdf(x, mu=0.0, sigma=1.0):
    s, m = _pos(sigma, "sigma"), _sc(mu, "mu")
    return _bcast("norm_pdf", lambda a: np.exp(-0.5 * ((a - m) / s) ** 2) / (s * math.sqrt(2 * math.pi)), x)

def _f_norm_cdf(x, mu=0.0, sigma=1.0):
    s, m = _pos(sigma, "sigma"), _sc(mu, "mu")
    ndtr = _scipy("scipy.special").ndtr
    return _bcast("norm_cdf", lambda a: ndtr((a - m) / s), x)

def _f_norm_inv(p, mu=0.0, sigma=1.0):
    s, m = _pos(sigma, "sigma"), _sc(mu, "mu")
    ndtri = _scipy("scipy.special").ndtri
    def f(a):
        if np.any((a <= 0) | (a >= 1)):
            raise ValueError("p must be strictly between 0 and 1")
        return m + s * ndtri(a)
    return _bcast("norm_inv", f, p)

def _bin_args(n, p):
    nn = _int(n, "n", 0)
    pp = _sc(p, "p")
    if not 0 <= pp <= 1:
        raise EvaluationError("p must be in [0, 1]")
    return nn, pp

def _f_binom_pmf(k, n, p):
    nn, pp = _bin_args(n, p)
    st = _scipy("scipy.stats")
    return _bcast("binom_pmf", lambda a: st.binom.pmf(np.round(a), nn, pp), k)

def _f_binom_cdf(k, n, p):
    nn, pp = _bin_args(n, p)
    st = _scipy("scipy.stats")
    return _bcast("binom_cdf", lambda a: st.binom.cdf(np.floor(a), nn, pp), k)

def _f_poisson_pmf(k, lam):
    l = _sc(lam, "lam")
    if l < 0:
        raise EvaluationError("lam must be >= 0")
    st = _scipy("scipy.stats")
    return _bcast("poisson_pmf", lambda a: st.poisson.pmf(np.round(a), l), k)

def _f_poisson_cdf(k, lam):
    l = _sc(lam, "lam")
    if l < 0:
        raise EvaluationError("lam must be >= 0")
    st = _scipy("scipy.stats")
    return _bcast("poisson_cdf", lambda a: st.poisson.cdf(np.floor(a), l), k)


# ---- number theory ------------------------------------------------------
MAX_PRIME_LIMIT = 10_000_000


def _ints(args, name):
    vals = []
    for i, a in enumerate(args):
        if _is_vec(a):
            vals += [_int(x, f"{name} entry") for x in _arr(a, name)]
        else:
            vals.append(_int(a, f"{name} argument {i + 1}"))
    if not vals:
        raise EvaluationError(f"{name} needs at least one integer")
    return vals


def _f_gcd(*args):
    return ureg.Quantity(float(math.gcd(*_ints(args, "gcd"))))

def _f_lcm(*args):
    return ureg.Quantity(float(math.lcm(*_ints(args, "lcm"))))

def _f_primes(n):
    lim = _int(n, "n", 0, MAX_PRIME_LIMIT)
    if lim < 2:
        raise EvaluationError("There are no primes below 2")
    sieve = np.ones(lim + 1, dtype=bool)
    sieve[:2] = False
    for i in range(2, int(lim ** 0.5) + 1):
        if sieve[i]:
            sieve[i * i::i] = False
    return _stacked_col(np.nonzero(sieve)[0].astype(float))

def _f_isprime(n):
    k = _int(n, "n", 0)
    if k < 2:
        return ureg.Quantity(0.0)
    if k % 2 == 0:
        return ureg.Quantity(1.0 if k == 2 else 0.0)
    i = 3
    while i * i <= k:
        if k % i == 0:
            return ureg.Quantity(0.0)
        i += 2
    return ureg.Quantity(1.0)


# ---- finance (numpy-financial sign convention: outflows negative) --------
def _f_fv(rate, nper, pmt, pv=0.0, when=0):
    r, n, p, v = _sc(rate, "rate"), _sc(nper, "nper"), _sc(pmt, "pmt"), _sc(pv, "pv")
    w = _int(when, "when", 0, 1)
    if r == 0:
        return ureg.Quantity(-(v + p * n))
    g = (1 + r) ** n
    return ureg.Quantity(-(v * g + p * (1 + r * w) * (g - 1) / r))

def _f_pv(rate, nper, pmt, fv=0.0, when=0):
    r, n, p, f = _sc(rate, "rate"), _sc(nper, "nper"), _sc(pmt, "pmt"), _sc(fv, "fv")
    w = _int(when, "when", 0, 1)
    if r == 0:
        return ureg.Quantity(-(f + p * n))
    g = (1 + r) ** n
    return ureg.Quantity(-(f + p * (1 + r * w) * (g - 1) / r) / g)

def _f_npv(rate, cashflows):
    """npv(rate, cashflows): sum of cf[t]/(1+rate)^t with t = 0 for the FIRST entry
    (numpy-financial convention; Excel's NPV starts at t = 1)."""
    r = _sc(rate, "rate")
    cf = _arr(cashflows, "cashflows")
    if r <= -1:
        raise EvaluationError("rate must be > -1")
    return ureg.Quantity(float(np.sum(cf / (1 + r) ** np.arange(cf.size))))

def _f_irr(cashflows):
    """irr(cashflows): rate making npv zero (t = 0 for the first entry)."""
    cf = _arr(cashflows, "cashflows")
    if cf.size < 2 or not (np.any(cf > 0) and np.any(cf < 0)):
        raise EvaluationError("irr needs at least one positive and one negative cash flow")
    nz = np.nonzero(cf)[0]
    cf = cf[nz[0]: nz[-1] + 1]               # trim zero ends
    roots = np.roots(cf)                     # sum c_t y^(n-t) = 0, y = 1 + rate
    real = roots[np.abs(roots.imag) < 1e-9].real
    real = real[real > 0]
    if real.size == 0:
        raise EvaluationError("irr has no real solution for these cash flows")
    rates = real - 1.0
    return ureg.Quantity(float(rates[np.argmin(np.abs(rates))]))


APPROVED_ANALYSIS = {
    "slope":     _f_slope,
    "intercept": _f_intercept,
    "regress":   _f_regress,
    "polyfit":   _f_polyfit,
    "mean":      _f_mean,
    "median":    _f_median,
    "stdev":     _f_stdev,
    "histogram": _f_histogram,
    "interp":    _f_interp,
    # curve fitting / smoothing / interpolation
    "fit":       _f_fit,
    "fit_exp":   _f_fit_exp,
    "fit_power": _f_fit_power,
    "fit_log":   _f_fit_log,
    "smooth":    _f_smooth,
    "spline":    _f_spline,
    "pchip":     _f_pchip,
    # signal processing
    "fft":       _f_fft,
    "ifft":      _f_ifft,
    "fftfreq":   _f_fftfreq,
    "convolve":  _f_convolve,
    "filter":    _f_filter,
    "lowpass":   _f_lowpass,
    "highpass":  _f_highpass,
    "bandpass":  _f_bandpass,
    # special functions
    "jv": _special("jv"), "yv": _special("yv"),
    "iv": _special("iv"), "kv": _special("kv"),
    # probability (norm is already the matrix norm, hence norm_*)
    "norm_pdf":    _f_norm_pdf,
    "norm_cdf":    _f_norm_cdf,
    "norm_inv":    _f_norm_inv,
    "binom_pmf":   _f_binom_pmf,
    "binom_cdf":   _f_binom_cdf,
    "poisson_pmf": _f_poisson_pmf,
    "poisson_cdf": _f_poisson_cdf,
    # number theory
    "gcd": _f_gcd, "lcm": _f_lcm, "primes": _f_primes, "isprime": _f_isprime,
    # finance
    "fv": _f_fv, "pv": _f_pv, "npv": _f_npv, "irr": _f_irr,
}