"""Exception taxonomy for the calculation engine.

Mirrors 15_security_reliability_and_errors.md section 4 (error taxonomy).
Each exception carries enough context for the UI to point at the right
block and column.
"""

class CalcbookError(Exception):
    """Base class. All engine errors inherit from this."""


class ParseError(CalcbookError):
    """Syntax error in a worksheet expression."""


class EvaluationError(CalcbookError):
    """Expression parsed but could not evaluate (undefined name, unknown func, ...)."""


class DimensionalError(CalcbookError):
    """Unit or dimension mismatch."""


class CycleError(CalcbookError):
    """Variable dependency graph has a cycle or unresolved reference."""