import pytest

from lib.contexts.workflows.domain.tutor_calculation import calculate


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
