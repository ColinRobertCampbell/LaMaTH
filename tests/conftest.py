"""Make the project root importable when running `pytest` from anywhere."""
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
TESTS = pathlib.Path(__file__).resolve().parent
for p in (ROOT, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


def pytest_configure(config):
    """Pin calcbook's `ureg` as pint's application registry before any test or
    module-scoped fixture runs. test_templates.py has a module-scoped `registry`
    fixture that calls discover_templates() → compute(); a function-scoped
    autouse fixture would run too late for it."""
    import pint
    from calcbook.engine.units import ureg
    pint.set_application_registry(ureg)


@pytest.fixture(autouse=True)
def _pin_calcbook_pint_registry():
    """Re-pin calcbook's `ureg` before every test (safety net for any test that
    temporarily reloaded or replaced pint's application registry)."""
    import pint
    from calcbook.engine.units import ureg
    pint.set_application_registry(ureg)
    yield
