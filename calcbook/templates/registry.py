"""Template registry (06_template_library_requirements.md).

A template is a Python module with two module-level names:

    TEMPLATE : dict    -- metadata + schema
    compute(**inputs)  -- returns {output_name: pint.Quantity}

The registry:
  - discovers templates from a directory
  - validates each against the schema (06 section 3)
  - runs the template's own test case, once, at registration time (06
    section 4 -- "tested before registration")
  - returns the template only if the test passes

If the test fails, the template is refused with a clear error. That is
the whole point of 06 section 5 -- unauthorised or under-tested templates
cannot reach the UI.
"""
from __future__ import annotations

import importlib
import importlib.util
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


from ..engine.units import ureg


REQUIRED_META_KEYS = {
    "id", "version", "title", "domain", "source",
    "inputs", "outputs", "test",
}


@dataclass
class Template:
    meta: dict
    compute: Callable[..., dict[str, Any]]
    validated: bool
    validation_error: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def id(self) -> str:
        return self.meta["id"]

    @property
    def version(self) -> str:
        return self.meta["version"]


def discover_templates(directory: str | Path) -> dict[str, Template]:
    """Import every *.py in `directory` that declares TEMPLATE. Validate each."""
    import logging
    log = logging.getLogger(__name__)

    directory = Path(directory)
    registry: dict[str, Template] = {}
    if not directory.is_dir():
        log.warning("[templates] directory does not exist: %s", directory)
        return registry

    # Only load files that are NOT module files inside the package.
    # Templates live alongside registry.py and __init__.py; those two must
    # not be imported as templates (they have relative imports that only
    # resolve when loaded as part of the calcbook.templates package).
    _SKIP = frozenset({"registry.py", "__init__.py"})
    for path in sorted(directory.glob("*.py")):
        if path.name in _SKIP or path.name.startswith("_"):
            continue
        try:
            spec = importlib.util.spec_from_file_location(
                f"calcbook_tpl_{path.stem}", str(path)
            )
            if spec is None or spec.loader is None:
                log.warning("[templates] could not build spec for %s", path.name)
                continue
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            spec.loader.exec_module(mod)
        except Exception as exc:
            log.warning("[templates] failed to import %s: %s: %s",
                        path.name, type(exc).__name__, exc)
            continue

        meta = getattr(mod, "TEMPLATE", None)
        compute = getattr(mod, "compute", None)
        if not isinstance(meta, dict) or not callable(compute):
            log.warning("[templates] %s has no TEMPLATE dict or compute()", path.name)
            continue

        tpl = _validate(meta, compute)
        if tpl.validated:
            log.info("[templates] registered %s v%s", tpl.id, tpl.version)
        else:
            log.warning("[templates] %s failed validation: %s",
                        tpl.id, tpl.validation_error)
        registry[tpl.id] = tpl
    return registry


def get_template(registry: dict[str, Template], template_id: str) -> Template:
    if template_id not in registry:
        raise KeyError(f"Template not found: {template_id}")
    tpl = registry[template_id]
    if not tpl.validated:
        raise ValueError(f"Template {template_id} failed validation: {tpl.validation_error}")
    return tpl


# -----------------------------------------------------------------------------
# Validation
# -----------------------------------------------------------------------------
def _validate(meta: dict, compute: Callable) -> Template:
    missing = REQUIRED_META_KEYS - meta.keys()
    if missing:
        return Template(meta=meta, compute=compute, validated=False,
                        validation_error=f"Missing metadata keys: {sorted(missing)}")

    # Inputs / outputs / test are dicts.
    if not isinstance(meta["inputs"], dict):
        return Template(meta=meta, compute=compute, validated=False,
                        validation_error="'inputs' must be a dict")
    if not isinstance(meta["outputs"], dict):
        return Template(meta=meta, compute=compute, validated=False,
                        validation_error="'outputs' must be a dict")
    if not isinstance(meta["test"], dict):
        return Template(meta=meta, compute=compute, validated=False,
                        validation_error="'test' must be a dict")

    # Run the test case.
    try:
        err = _run_test(meta, compute)
    except Exception as exc:
        return Template(meta=meta, compute=compute, validated=False,
                        validation_error=f"Test crashed: {exc}")
    if err:
        return Template(meta=meta, compute=compute, validated=False,
                        validation_error=err)

    return Template(meta=meta, compute=compute, validated=True)


def _run_test(meta: dict, compute: Callable) -> str | None:
    """Run the template's declared test case. Returns an error string or None."""
    test = meta["test"]
    inputs_spec = test.get("inputs")
    expected_spec = test.get("expected")
    tol = test.get("tol", 1e-6)
    if not isinstance(inputs_spec, dict):
        return "test.inputs must be a dict"
    if not isinstance(expected_spec, dict):
        return "test.expected must be a dict"

    # Coerce inputs to pint Quantities. Any value that is not already a
    # Quantity gets wrapped as a dimensionless one -- a plain number is
    # legal for templates whose inputs are dimensionless.
    kwargs = {k: _coerce_input(v) for k, v in inputs_spec.items()}

    try:
        result = compute(**kwargs)
    except Exception as exc:
        return f"compute() raised: {exc}"

    if not isinstance(result, dict):
        return "compute() must return a dict"

    for out_name, expected in expected_spec.items():
        if out_name not in result:
            return f"compute() did not return declared output {out_name!r}"
        actual = result[out_name]
        if not isinstance(actual, ureg.Quantity):
            return f"output {out_name!r} is not a ureg.Quantity"

        expected_q = _coerce_input(expected)

        # Dimensional check first -- incompatible units is an immediate fail.
        if not actual.check(expected_q.dimensionality):
            return (
                f"output {out_name!r} has wrong dimension: "
                f"{actual.units} vs expected {expected_q.units}"
            )

        actual_base = actual.to_base_units().magnitude
        expected_base = expected_q.to_base_units().magnitude
        if expected_base == 0:
            ok = abs(actual_base) < tol
        else:
            ok = abs(actual_base - expected_base) / abs(expected_base) < tol
        if not ok:
            return (
                f"output {out_name!r} failed benchmark: "
                f"got {actual_base} (base units), expected {expected_base}, tol {tol}"
            )
    return None


def _coerce_input(v: Any) -> ureg.Quantity:
    if isinstance(v, ureg.Quantity):
        return v
    if isinstance(v, str):
        return ureg(v)
    if isinstance(v, (int, float)):
        return ureg.Quantity(float(v))
    raise TypeError(f"Cannot coerce {v!r} to a Quantity")