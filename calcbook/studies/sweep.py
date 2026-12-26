"""Declarative parametric studies (10_parametric_studies_requirements.md).

A sweep is a grid of input overrides. For each cell of the grid the engine
evaluates the worksheet, records every declared output, and returns a table.

Key constraints from 10 section 3:
  - The user cannot submit arbitrary Python -- only a grid spec.
  - A hard cap prevents runaway combinatorial explosion.
  - Failed cases are recorded, not dropped.
"""
from __future__ import annotations

from ..engine.parser import canonicalise_greek

import itertools
import os
from dataclasses import dataclass
from typing import Any

import numpy as np
import pint

from ..engine.units import ureg, format_quantity
from ..engine.blocks import Block
from ..engine.evaluator import evaluate_worksheet


MAX_CASES = int(os.environ.get("CALCBOOK_MAX_STUDY_CASES", "10000"))


@dataclass
class SweepSpec:
    """User-provided grid definition.

    `inputs` maps a Variable name to one of:
        {"mode": "list",  "values": ["8 mm", "10 mm", "12 mm"]}
        {"mode": "range", "start": "8 mm", "stop": "20 mm", "step": "2 mm"}
        {"mode": "fixed", "value": "10 mm"}

    `outputs` is the list of Variable / Result names to record per case.
    """
    inputs: dict[str, dict]
    outputs: list[str]
    max_cases: int = MAX_CASES


def run_sweep(spec: SweepSpec, blocks: list[Block], profile: str = "engineering-metric") -> dict:
    """Run the sweep. Returns {cases: [...], summary: {...}}.

    Each case is {inputs: {name: display}, outputs: {name: display},
                  status: "ok"|"error", error?: str}.
    """
    names, grids = [], []
    for name, definition in spec.inputs.items():
        names.append(canonicalise_greek(name))
        grids.append(_enumerate(definition, spec.max_cases))

    total = 1
    for g in grids:
        total *= len(g)
    if total > spec.max_cases:
        raise ValueError(
            f"Sweep expands to {total} cases (cap {spec.max_cases}). "
            f"Reduce a dimension."
        )

    cases: list[dict] = []
    for combo in itertools.product(*grids):
        overrides = dict(zip(names, combo))
        case = _run_one(spec, blocks, overrides, profile)
        cases.append(case)

    ok = sum(1 for c in cases if c["status"] == "ok")
    return {
        "cases": cases,
        "summary": {
            "n_cases": total,
            "n_ok": ok,
            "n_error": total - ok,
        },
    }


def _enumerate(definition: dict, cap: int) -> list[pint.Quantity]:
    mode = definition.get("mode", "list")

    if mode == "list":
        values = definition.get("values", [])
        return [_coerce(v) for v in values]

    if mode == "range":
        start = _coerce(definition["start"])
        stop = _coerce(definition["stop"])
        step = _coerce(definition["step"])
        if step.magnitude == 0:
            raise ValueError("Range step must not be zero")
        # Iterate in base units so unit-converted values (e.g. mm range)
        # step correctly.
        s, e, d = (
            float(start.to_base_units().magnitude),
            float(stop.to_base_units().magnitude),
            float(step.to_base_units().magnitude),
        )
        if (d > 0 and s > e) or (d < 0 and s < e):
            raise ValueError("Range direction inconsistent with step sign")
        out: list[pint.Quantity] = []
        x = s
        while (d > 0 and x <= e + d * 1e-9) or (d < 0 and x >= e + d * 1e-9):
            out.append(ureg.Quantity(x, start.to_base_units().units))
            x += d
            if len(out) > cap:
                raise ValueError(f"Range expands to more than {cap} values")
        return out

    if mode == "fixed":
        return [_coerce(definition["value"])]

    raise ValueError(f"Unknown sweep mode: {mode}")


def _coerce(v):
    if isinstance(v, pint.Quantity):
        return v
    if isinstance(v, str):
        return ureg(v)
    if isinstance(v, (int, float)):
        return ureg.Quantity(float(v))
    raise TypeError(f"Cannot coerce sweep value {v!r}")


def _run_one(spec: SweepSpec, blocks: list[Block], overrides: dict, profile: str = "engineering-metric") -> dict:
    # Replace the matching Variable blocks with fixed-value blocks.
    patched_blocks: list[Block] = []
    overrides_applied: dict[str, Any] = {}
    for block in blocks:
        canon = canonicalise_greek(block.name or "")
        if block.type == "variable" and canon in overrides:
            overrides_applied[block.name] = overrides[canon]
            patched_blocks.append(Block(
                id=block.id,
                type="variable",
                name=block.name,
                expr=_quantity_to_expr(overrides[canon]),
                unit=block.unit,
            ))
        else:
            patched_blocks.append(block)

    per_block, scope = evaluate_worksheet(patched_blocks, profile=profile)

    inputs_display = {
        name: format_quantity(q, profile=profile).get("display", str(q))
        for name, q in overrides_applied.items()
    }

    status = "ok"
    error = None
    outputs: dict[str, str] = {}
    for name in spec.outputs:
        key = canonicalise_greek(name)          # scope keys are ASCII; the caller's spelling labels the result
        if key not in scope:
            outputs[name] = "<undefined>"
            status = "error"
            error = f"Output not found: {name}"
            continue
        outputs[name] = format_quantity(scope[key], profile=profile).get("display", str(scope[key]))

    return {
        "inputs": inputs_display,
        "outputs": outputs,
        "status": status,
        "error": error,
    }


def _quantity_to_expr(q: pint.Quantity) -> str:
    """Convert a pint.Quantity to a plain-text expression the parser accepts.

    Numbers are written positionally (never 1e-05): the implicit-multiplication preprocessor
    reads exponent notation as ``1*e-05``. Dimensionless values are bare numbers (str(units) is
    empty, so "1.0 * " would be a syntax error).
    """
    mag = np.format_float_positional(float(q.magnitude), trim="-")
    return mag if str(q.units) == "" else f"{mag} * {format(q.units, 'D')}"