"""Packaging contract (Phase 1, item 8).

Required: everything the engine and API import unconditionally, including
pyspellchecker and matplotlib. Optional: the fluids and CoolProp backends, which the
code already degrades without. Extras test and dev exist for CI.
"""
import pathlib
import re
import tomllib

ROOT = pathlib.Path(__file__).resolve().parents[1]
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def _names(reqs):
    return {re.split(r"[<>=!~\[ ;]", r, maxsplit=1)[0].lower() for r in reqs}


def test_required_dependencies_include_spellchecker_and_matplotlib():
    required = _names(PROJECT["dependencies"])
    assert {"pyspellchecker", "matplotlib"} <= required


def test_fluids_and_coolprop_are_optional_not_required():
    required = _names(PROJECT["dependencies"])
    assert not ({"fluids", "coolprop"} & required)
    extras = PROJECT["optional-dependencies"]
    assert {"fluids", "coolprop"} <= _names(extras["fx"])
    assert {"fluids", "coolprop"} <= _names(extras["all"])


def test_test_and_dev_extras_exist_with_the_tools_ci_uses():
    extras = PROJECT["optional-dependencies"]
    assert {"pytest", "pytest-cov", "httpx"} <= _names(extras["test"])
    assert {"ruff", "mypy", "pip-audit"} <= _names(extras["dev"])


def test_the_test_extra_installs_the_optional_backends_the_tests_exercise():
    assert {"fluids", "coolprop"} <= _names(PROJECT["optional-dependencies"]["test"])
