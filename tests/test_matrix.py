"""Matrix math: element access, unit-tagged matrices, scalars from matrix functions,
symbolic-path safety, error messages, trig, display."""
import math

import pint
import pytest
import sympy as sp

from calcbook.engine.units import ureg
from helpers import evaluate

A = "A : [[1,2],[3,4]]"


# --------------------------------------------------------------- M1 element access
def test_element_access_and_result_block():
    r = evaluate(A, "a01 : A[0,1]", "a01 =", "A[1,1] =", "v : [7,8,9]", "v1 : v[1]", "v1 =")
    assert r.num("a01") == 2 and r.num("v1") == 8
    assert r.display(2) == "2" and r.display(3) == "4" and r.display(6) == "8"


def test_element_access_scalar_is_a_pint_quantity_usable_with_units():
    r = evaluate(A, "q : A[0,1]*3 mm", "q =")
    assert r.num("q", "mm") == 6


@pytest.mark.parametrize("expr", ["A[5,5]", "A[0,1,2]"])
def test_bad_index_is_a_clear_error(expr):
    r = evaluate(A, f"z : {expr}")
    assert "Cannot index" in r.error(1)


def test_indexing_a_scalar_is_an_error():
    r = evaluate("s : 5", "z : s[0]")
    assert "Cannot index" in r.error(1)


# --------------------------------------------------------------- M5 unary minus
def test_unary_minus_matrix_and_exact_scalar():
    r = evaluate(A, "nA : -A", "nd : -det(A)", "x : 3", "nx : -x")
    assert r.matrix("nA") == [[-1, -2], [-3, -4]]
    assert r.num("nd") == 2 and r.num("nx") == -3


# --------------------------------------------------------------- M3 unit-tagged matrices
def test_unit_tag_by_multiplication_is_stored_and_displayed():
    r = evaluate(A, "F : A[] * N", "F =")
    F = r.value("F")
    assert isinstance(F, pint.Quantity) and isinstance(F.magnitude, sp.MatrixBase)
    assert F.units == ureg.newton
    assert r.latex(2).endswith(r"\textcolor{#1d4ed8}{\mathrm{N}}")
    assert r.display(2).endswith(" N")


def test_unit_tag_either_side_and_with_scalar_quantity():
    r = evaluate(A, "F : A[] * N", "G : N * A", "H : A * (2 m)")
    assert r.matrix("F", "N") == r.matrix("G", "N") == [[1, 2], [3, 4]]
    assert r.matrix("H", "m") == [[2, 4], [6, 8]]


def test_unit_tagged_arithmetic_and_conversion():
    r = evaluate(A, "F : A[] * N", "S : F + F", "K : F * 2", "kN1 : A[] * kN", "T : F + kN1")
    assert r.matrix("S", "N") == [[2, 4], [6, 8]]
    assert r.matrix("K", "N") == [[2, 4], [6, 8]]
    assert r.matrix("T", "N") == [[1001, 2002], [3003, 4004]]


def test_unit_tagged_plus_plain_matrix_is_a_dimension_error():
    r = evaluate(A, "F : A[] * N", "bad : F + A")
    assert r.error_type(2) == "DimensionalError"


def test_dividing_by_the_unit_returns_a_plain_matrix():
    r = evaluate(A, "F : A[] * N", "P : F / N")
    assert isinstance(r.value("P"), sp.MatrixBase)
    assert r.matrix("P") == [[1, 2], [3, 4]]


def test_element_of_tagged_matrix_carries_the_unit():
    r = evaluate(A, "F : A[] * N", "f01 : F[0,1]", "f01 =")
    assert r.num("f01", "N") == 2
    assert r.display(3).endswith("N") or "kg" in r.display(3)  # base-unit display of newtons


def test_tagged_matrix_matrix_product_squares_the_unit():
    r = evaluate(A, "F : A[] * N", "P : F * F")
    assert r.matrix("P", "N**2") == [[7, 10], [15, 22]]


def test_unit_tagged_matrix_entry_literals_are_still_rejected_with_guidance():
    r = evaluate("q : [1 m, 2 m]")
    assert "unit" in r.error(0).lower()


def test_plain_matrix_with_unit_bearing_operands_goes_through_pint():
    r = evaluate("A : [[2,1],[1,3]]", "u : [1,2] * m", "p : A * u", "s : transpose(u) * A",
                 "t : A * u + u", "w : A * (2 N)", "z : A + (2 N)")
    assert r.flat("p", "m") == [4, 7]
    assert r.flat("s", "m") == [4, 7]
    assert r.flat("t", "m") == [5, 9]
    assert r.flat("w", "N") == [4, 2, 2, 6]
    assert r.error_type(6) == "DimensionalError"


# --------------------------------------------------------------- unit-propagating matrix functions
def test_matrix_functions_propagate_units():
    r = evaluate(A, "F : A[] * N",
                 "d : det(F)", "I2 : inv(F)", "Ft : transpose(F)", "tr : trace(F)", "ad : adj(F)")
    assert r.num("d", "N**2") == pytest.approx(-2)
    assert r.flat("I2", "1/N") == pytest.approx([-2, 1, 1.5, -0.5])
    assert r.matrix("Ft", "N") == [[1, 3], [2, 4]]
    assert r.num("tr", "N") == 5
    assert r.matrix("ad", "N") == [[4, -2], [-3, 1]]


def test_vector_functions_propagate_units():
    r = evaluate("w : [3,4] * m", "u : [1,2,3] * m", "v : [4,5,6] * N",
                 "n : norm(w)", "d : dot(w, w)", "c : cross(u, v)", "rk : rank(w)")
    assert r.num("n", "m") == pytest.approx(5)
    assert r.num("d", "m**2") == pytest.approx(25)
    assert r.matrix("c", "N*m") == [[-3], [6], [-3]]
    assert r.num("rk") == 1


def test_adj_of_1x1_tagged_matrix_is_dimensionless():
    r = evaluate("M : [[5]] * N", "a : adj(M)")
    assert isinstance(r.value("a"), sp.MatrixBase)  # N**0 collapses to a plain matrix


def test_to_matrix_guard_explains_how_to_remove_the_unit():
    from calcbook.engine.errors import EvaluationError
    from calcbook.engine.evaluator import _to_matrix
    F = evaluate(A, "F : A[] * N").value("F")
    with pytest.raises(EvaluationError, match="divide by the unit"):
        _to_matrix(F)


# --------------------------------------------------------------- M4 scalars from matrix functions
def test_matrix_function_scalars_work_in_unit_math():
    r = evaluate(A, "s : det(A) * 3 mm", "v : [1,2,3]", "L : norm(v) * 2 mm",
                 "t : trace(A) * 1 m", "d : dot(v,v) * 1 N", "rk : rank(A) * 2 m")
    assert r.num("s", "mm") == pytest.approx(-6)
    assert r.num("L", "mm") == pytest.approx(2 * math.sqrt(14))
    assert r.num("t", "m") == 5
    assert r.num("d", "N") == 14
    assert r.num("rk", "m") == 4


def test_matrix_function_scalars_are_pint_quantities():
    r = evaluate(A, "d : det(A)", "t : trace(A)", "v : [1,2,3]", "n : norm(v)", "k : rank(A)")
    for name in ("d", "t", "n", "k"):
        q = r.value(name)
        assert isinstance(q, pint.Quantity) and isinstance(q.magnitude, float)


# --------------------------------------------------------------- documented functions keep working
def test_documented_matrix_functions_unchanged():
    r = evaluate(A, "inv(A) =", "transpose(A) =", "adj(A) =", "A*A =", "A^2 =", "A^-1 =",
                 "A+A =", "A-A =", "2*A =", "A/2 =", "eye(2) =", "zeros(2,3) =", "ones(2) =",
                 "b : [5,6]", "x : inv(A)*b")
    assert r.display(1) == "Matrix([[-2, 1], [3/2, -1/2]])"
    assert r.display(2) == "Matrix([[1, 3], [2, 4]])"
    assert r.display(4) == "Matrix([[7, 10], [15, 22]])"      # A*A
    assert r.display(5) == r.display(4)                       # A^2
    assert r.display(6) == r.display(1)                       # A^-1 == inv(A)
    assert r.flat("x") == pytest.approx([-4, 4.5])


# --------------------------------------------------------------- M2 symbolic path never treats a matrix as a Symbol
def test_symbolic_path_uses_the_real_matrix():
    r = evaluate(A, "y : det(A)*x", "y =")
    assert r.ok(1) and "x" in r.latex(2) and "2" in r.latex(2)


def test_matrix_in_solve_is_an_error_not_a_wrong_answer():
    r = evaluate(A, "b : [5,6]", "s : solve(A*x - b, x)")
    assert not r.ok(2)  # previously silently returned [b/A]


def test_unit_tagged_matrix_in_symbolic_expression_is_refused():
    r = evaluate(A, "F : A[] * N", "y : det(F)*x", "z : F*x")
    assert "Unit-tagged matrix" in r.error(3)


# --------------------------------------------------------------- M6 error messages
def test_matrix_division_errors_are_explained():
    r = evaluate(A, "d1 : A/A", "d2 : 2/A", "d1r : A/A")
    assert "Cannot divide by a matrix" in r.error(1)
    assert "Cannot divide by a matrix" in r.error(2)


def test_result_block_reports_the_real_error():
    r = evaluate(A, "A/A =", "undefined_name =")
    assert "Cannot divide by a matrix" in r.error(1)
    assert "Undefined variable" in r.error(2)


def test_scalar_plus_matrix_error():
    r = evaluate(A, "bad : A + 1")
    assert "scalar and a matrix" in r.error(1)


def test_shape_mismatch_is_reported():
    r = evaluate("u : [1,2]", "w : [3,4]", "p : u*w")
    assert "size mismatch" in r.error(2).lower()


def test_singular_inverse_is_reported():
    r = evaluate("s : inv([[1,2],[2,4]])")
    assert r.ok(0) is False


# --------------------------------------------------------------- M7 misc
@pytest.mark.parametrize("fn", ["min", "max"])
def test_min_max_without_arguments_raise(fn):
    r = evaluate(f"z : {fn}()")
    assert f"{fn} needs args" in r.error(0)


def test_float_matrices_display_four_significant_digits_but_keep_full_precision():
    r = evaluate("Af : [[0.1,0.2],[0.3,1/3]]", "Af =")
    assert "0.3333" in r.latex(1) and "0.333333333333333" not in r.latex(1)
    assert r.value("Af")[1, 1] == pytest.approx(1 / 3, rel=1e-15)


def test_variable_unit_argument_tags_a_matrix():
    from calcbook.engine.blocks import Block
    from calcbook.engine.evaluator import evaluate_worksheet
    per, scope = evaluate_worksheet([Block(id="a", type="variable", name="M", expr="[[1,2],[3,4]]", unit="mm")])
    assert per["a"].status == "ok"
    assert scope["M"].to("m").magnitude.tolist() == [[0.001, 0.002], [0.003, 0.004]]


# --------------------------------------------------------------- trig on current pint
@pytest.mark.parametrize("expr, expected", [
    ("sin(1)", math.sin(1)), ("cos(0)", 1.0), ("tan(0.5 rad)", math.tan(0.5)),
    ("sin(30 deg)", 0.5), ("sin(30 degree)", 0.5), ("sin(pi/2)", 1.0), ("cos(pi)", -1.0),
])
def test_trig_accepts_plain_numbers_and_angles(expr, expected):
    r = evaluate(f"z : {expr}")
    assert r.num("z") == pytest.approx(expected, abs=1e-12)


def test_trig_rejects_non_angles():
    r = evaluate("z : sin(3 m)")
    assert "angle or dimensionless" in r.error(0)


def test_function_definition_with_trig_and_matrices():
    r = evaluate("h(t) : [cos(t), sin(t)]", "p : h(0)", "f(M) : det(M)", A, "d : f(A)")
    assert r.flat("p") == pytest.approx([1, 0])
    assert r.num("d") == pytest.approx(-2)
