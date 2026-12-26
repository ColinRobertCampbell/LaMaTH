"""Drive the engine the way worksheet.html does.

Mirrors the frontend's parseRaw() + tagSolveGroups() for the line types the engine
cares about. Like the real frontend, a one-line `name = expr` is NOT supported
(parseRaw returns an array that evaluate() skips): write `name : expr`, then `name =`.
"""
from __future__ import annotations

import re
from typing import Any

import pint

from calcbook.engine.blocks import Block, BlockResult
from calcbook.engine.evaluator import evaluate_worksheet

_SOLVER = re.compile(r"^\s*(find|minerr|minimize|maximize|odesolve|stiffsolve)\s*\(", re.I)
_FUNC = re.compile(r"^([a-zA-Z_]\w*)\s*\(([^)]+)\)\s*(:=|:)(.*)$")
_ASSIGN = re.compile(r"^([^:=<>!]+?)\s*(:=|:|=(?!=))(.*)$")


def parse_line(i: int, text: str) -> Block | None:
    t = text.strip()
    bid = f"L{i}"
    if re.fullmatch(r"given", t, re.I):
        return Block(id=bid, type="given")
    m = _FUNC.match(t)
    if m:
        return Block(id=bid, type="function", name=m.group(1),
                     params=[p.strip() for p in m.group(2).split(",")], expr=m.group(4).strip())
    m = _ASSIGN.match(t)
    if m:
        name, op, expr = m.group(1).strip(), m.group(2), m.group(3).strip()
        if op == "=":
            if expr:
                raise ValueError(f"{text!r}: one-line 'name = expr' is not sent by the frontend; "
                                 f"use 'name : expr' then 'name ='")
            return Block(id=bid, type="result", name=name)
        return Block(id=bid, type="variable", name=name, expr=expr)
    if re.search(r"==|<=|>=|!=|<|>", t):
        return Block(id=bid, type="check", expr=t)
    return None


def tag_solve_groups(blocks: list[Block]) -> list[Block]:
    """Checks between `given` and a solver call become constraints."""
    inside = False
    for b in blocks:
        if b.type == "constraint":
            b.type = "check"
        if b.type == "given":
            inside = True
            continue
        if not inside:
            continue
        if b.type == "check":
            b.type = "constraint"
        elif b.type == "variable" and _SOLVER.match(b.expr or ""):
            inside = False
        elif b.type in ("variable", "function", "result"):
            inside = False
    return blocks


class Run:
    def __init__(self, lines: tuple[str, ...]):
        self.lines = lines
        blocks = []
        for i, line in enumerate(lines):
            b = parse_line(i, line)
            if b is not None:
                blocks.append(b)
        self.per_block, self.scope = evaluate_worksheet(tag_solve_groups(blocks))

    def result(self, i: int) -> BlockResult:
        return self.per_block[f"L{i}"]

    def ok(self, i: int) -> bool:
        return self.result(i).status == "ok"

    def error(self, i: int) -> str:
        r = self.result(i)
        assert r.status == "error", f"line {i} ({self.lines[i]!r}) did not fail: {r.display}"
        return r.error

    def error_type(self, i: int) -> str:
        self.error(i)
        return self.result(i).error_type

    def display(self, i: int) -> str:
        r = self.result(i)
        assert r.status == "ok", f"line {i} ({self.lines[i]!r}) failed: [{r.error_type}] {r.error}"
        return r.display["display"]

    def latex(self, i: int) -> str:
        r = self.result(i)
        assert r.status == "ok", f"line {i} ({self.lines[i]!r}) failed: [{r.error_type}] {r.error}"
        return r.display["latex"]

    def value(self, name: str) -> Any:
        return self.scope[name]

    def num(self, name: str, unit: str | None = None) -> float:
        q = self.scope[name]
        assert isinstance(q, pint.Quantity), f"{name} is {type(q).__name__}, not a Quantity"
        return float(q.to(unit).magnitude) if unit else float(q.magnitude)

    def flat(self, name: str, unit: str | None = None) -> list[float]:
        """Matrix entries, row-major, as plain floats (handy with pytest.approx)."""
        return [x for row in self.matrix(name, unit) for x in row]

    def matrix(self, name: str, unit: str | None = None) -> list[list[float]]:
        v = self.scope[name]
        if isinstance(v, pint.Quantity):
            v = v.to(unit).magnitude if unit else v.magnitude
        return [[float(x) for x in row] for row in v.tolist()]


def evaluate(*lines: str) -> Run:
    return Run(tuple(lines))
