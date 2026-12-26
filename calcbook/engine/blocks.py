"""Block dataclasses (03_worksheet_interface_requirements.md section 3)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional



CHECK_STATUSES = (
    "requirement_satisfied",   # passes AND a criterion is recorded on the block
    "within_tolerance",        # passes, no criterion recorded
    "review_required",         # fails (with or without a criterion)
)
# Reserved, not emitted (do not add without an emitter): matches_reference,
# dimensionally_valid, calculated, no_acceptance_criterion.


@dataclass
class Block:
    """One evaluable block. `type` drives dispatch in the evaluator."""
    id: str
    type: str                                # "variable" | "result" | "check" | "template" | "function" | "given" | "constraint" | "solve"
    name: Optional[str] = None
    expr: Optional[str] = None
    unit: Optional[str] = None
    label: Optional[str] = None
    template_id: Optional[str] = None
    template_inputs: dict[str, Any] = field(default_factory=dict)
    params: list[str] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)  # Given-block constraint expressions (type == "solve")
    # ---- v2 fields (schema version 2) -------------------------------------
    key: Optional[str] = None                               # ASCII evaluation identity (never LaTeX)
    symbol: dict[str, Any] = field(default_factory=dict)    # {"base","subscripts","latex"} display structure
    display_unit: Optional[str] = None                      # preferred display unit, e.g. "kN*m"
    quantity_role: Optional[str] = None                     # "length","force","moment","stress",...
    source: dict[str, Any] = field(default_factory=dict)    # provenance: {"kind","library","formula_id"}
    formula_id: Optional[str] = None                        # stable formula-library ID
    formula_mapping: dict[str, str] = field(default_factory=dict)  # {formula_symbol -> worksheet key}
    layout: dict[str, Any] = field(default_factory=dict)
    scenario: Optional[str] = None
    criterion: Optional[str] = None  # free-text acceptance-criterion source
    tolerance: Optional[dict[str, Any]] = None  # reserved: no evaluator reads this yet (see TODO P2.8)


@dataclass
class BlockResult:
    """The engine's verdict on one block."""
    status: str                              # "ok" | "error"
    value: Any = None
    error: Optional[str] = None
    error_type: Optional[str] = None

    # Variable / result fields
    display: Optional[dict] = None
    deps: Optional[list[str]] = None

    # Check fields
    pass_: Optional[bool] = None
    lhs: Optional[dict] = None
    rhs: Optional[dict] = None
    op: Optional[str] = None
    check_status: Optional[str] = None      # one of CHECK_STATUSES

    @classmethod
    def ok(cls, *, value=None, display=None, deps=None) -> "BlockResult":
        return cls(status="ok", value=value, display=display, deps=deps or [])

    @classmethod
    def check_ok(cls, *, pass_, lhs=None, rhs=None, op=None, check_status=None) -> "BlockResult":
        return cls(status="ok", pass_=pass_, lhs=lhs, rhs=rhs, op=op, check_status=check_status)

    @classmethod
    def err(cls, exc: Exception) -> "BlockResult":
        return cls(status="error", error=str(exc), error_type=type(exc).__name__)