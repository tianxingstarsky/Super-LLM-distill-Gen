import pytest

from lib.contexts.workflows.domain.tutor_calculation import calculate, inconsistent_table_total


def test_revised_intersection_table_checks_both_columns_with_rounding():
    table = r"""
| x | first | second |
|---|---|---|
| -2.4811943 | $13.5999073$ | $13.5999073$ |
| -0.6888922 | $2.5412491$ | $2.5412491$ |
| 1.1700865 | $-2.1411571$ | $-2.1411571$ |
| 2 | $-2$ | $-2$ |
| **sum** | $\mathbf{11.9999993}$ | $\mathbf{11.9999939}$ |
"""
    assert inconsistent_table_total(table)
    assert not inconsistent_table_total(table.replace("11.9999939", "11.9999994"))
    assert not inconsistent_table_total("\n".join("> " + line for line in table.splitlines()))


def test_exact_area_and_probability_checks():
    assert calculate("(8**2 / 17) * (8 * 15 / 17) / 2") == "3840/289"
    assert calculate("comb(10, 3) * 2**-10") == "15/128"
    assert calculate("0.1 + 0.2") == "3/10"
    assert calculate("2*3^2") == "18"


def test_geometry_functions_use_radians_and_return_numeric_approximations():
    assert float(calculate("sin(pi/6) * sqrt(8**2 + 15**2)")) == pytest.approx(8.5)
    assert float(calculate("degrees(acos(0))")) == pytest.approx(90)


def test_rejects_non_arithmetic_undefined_and_excessive_checks():
    for expression in ("print(1)", "math.sin(0)", "sin.__class__", "True", "1/0", "sqrt(-1)",
                       "(-1)**0.5", "1e999", "2**(2**32)", "factorial(10**9)", "comb(1/3,1)",
                       "(2**256)**8", "1+" * 60 + "1", "0" * 513):
        with pytest.raises(ValueError):
            calculate(expression)
