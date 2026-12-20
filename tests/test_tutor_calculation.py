import pytest

from lib.contexts.workflows.domain.tutor_calculation import calculate, inconsistent_table_total
from lib.contexts.workflows.domain.tutor_math_evidence import math_delivery_conflicts


def test_draft_calculator_distinguishes_comparisons_running_totals_and_partial_evidence():
    from lib.contexts.workflows.domain.draft_calculations import draft_calculations

    text = (r"8+10=18+14=32+16=48。\(36 \times 4096=\boxed{147456}\)。"
            r"163/271=60.148%。1/3≈0.33。6÷0=8。x+3=5。$2^4+1=**16**$。"
            r"2+3=5=6。4/7。")
    checks = list(draft_calculations([{"turn": 1, "answer": {"A1.1": text}, "reasoning": {}}]))
    assert [c["equation"] for c in checks if c["status"] == "mismatch"] == ["2^4+1=**16**", "5=6"]
    assert [c["status"] for c in checks[:7]] == ["match"] * 4 + ["rounded", "approximate", "unresolved"]
    assert checks[-1]["status"] == "computed" and checks[-1]["values"] == ["4/7"]


def test_draft_calculator_checks_explicit_denials_in_both_channels_only_for_new_goals():
    from lib.contexts.workflows.domain.draft_calculations import calculator_context

    turns = [{"turn": 1, "reasoning": {"R1.3": "界为 7+2=9，9>9 不成立，应返回“无答案”。"},
              "answer": {"A1.5": "9 > 9 不成立，按规则应返回“无答案”。"}}]
    assert [d["equation"] for d in calculator_context(turns)["differences"]] == ["9>9", "9 > 9"]
    assert calculator_context(turns, version=2) == {"counts": {"match": 3}, "differences": []}


def test_draft_calculator_preserves_false_denials_and_unrelated_errors():
    from lib.contexts.workflows.domain.draft_calculations import calculator_context

    turns = [{"turn": 1, "reasoning": {}, "answer": {
        "A1.1": "4 > 3 不成立。4 < 3 成立。",
        "A1.2": "2+3=5并不成立。6 < 5 < 4 不成立。7 < 3，不成立的是另一项。"}}]
    differences = calculator_context(turns, version=2)["differences"]
    assert [d["equation"] for d in differences] == [
        "4 > 3 不成立", "4 < 3", "2+3=5并不成立", "6 < 5", "5 < 4", "7 < 3"]


def test_teacher_checks_numeric_relations_inside_the_full_delivery():
    text = (r"$\gcd(144,35)=9$ ✓. Check the boundary: if $n = -1$, then $5n+3 = -2 < -10$. "
            r"$$\sum a_k\;\approx\; 0.2500+0.2727+0.0303+0.0030+0.0056+0.000002 = \boxed{1}$$")
    errors = math_delivery_conflicts("Check the calculation.", text)
    assert [e["values"] for e in errors] == [["1", "9"], ["-2", "-10"], ["280801/500000", "1"]]
    assert all(text[slice(*e["span"])] == e["equation"] for e in errors)


def test_teacher_checks_distinguish_claims_from_quotes_and_reductio():
    text = (r"$n + 2i - 2 = 789 + 1230 - 2$. $\tfrac{12000}{17}=705\tfrac{15}{17}$. "
            r'He wrote "$462-252=252$". $\gcd(144,35)=9$ is false. '
            "Therefore\n\n$$2016 \\le 44 \\times 44 = 1936,$$\n\na contradiction.")
    assert not math_delivery_conflicts("Find the largest possible value.", text)


def test_impossible_condition_is_not_asserted_in_a_proof_by_contradiction():
    equation = "两边约去相同项，得到\n\n$$8=136,$$\n\n"
    assert not math_delivery_conflicts("这样的三个数存在吗？", equation + "这显然不成立。")
    assert not math_delivery_conflicts("这样的三个数存在吗？", equation + "这个等式当然不成立。")
    assert math_delivery_conflicts("这样的三个数存在吗？", equation + "这显然成立。")
    proof = equation + "这是不可能的。验算如下。\n" + (
        r"取 $1,3,5$：$1+9+25=35$，而 $3\cdot 5^2+8=27+8=35$ ✓，但 $3\cdot 5^2+136=163\neq 35$。")
    assert [item["values"] for item in math_delivery_conflicts("这样的三个数存在吗？", proof)] == [
        ["83", "35"], ["211", "163"]]


def test_rounded_value_cannot_be_used_as_a_false_strict_bound():
    assert not math_delivery_conflicts("Estimate.", "27/7 = 3.86")
    assert math_delivery_conflicts("Add.", "$0.1+0.1=0.25$")
    check = r"Numerical check. $(0.0996687)^2-(0.1001674)^2=-0.00009967$."
    assert not math_delivery_conflicts("Find the limit.", check)
    assert math_delivery_conflicts("Find the limit.", check.replace("-0.00009967", "-0.0099"))
    assert not math_delivery_conflicts("Estimate.", r"$\frac{4}{9999}=0.0004$")
    assert not math_delivery_conflicts("Bound the tail.", r"$0<T<\frac{4}{9999}<0.0004001$")
    conflict, = math_delivery_conflicts("Bound the tail.", r"$0<T<\frac{4}{9999}<0.0004$")
    assert conflict["values"] == ["4/9999", "1/2500"]


def test_refuting_a_previous_display_requires_the_source_and_the_recalculation():
    previous = r"$$|s| \ge 2011^2 - 2011 - 3 = 4044118 - 2014 > 3$$"
    disputed = "The disputed line is\n$$2011^2 - 2011 - 3 = 4044118 - 2014 .$$\n\n"
    correction = disputed + "The arithmetic is false. The two sides give 4042107 and 4042104."
    assert not math_delivery_conflicts("Compare.", correction, prior_drafts=[previous])
    assert math_delivery_conflicts("Compare.", correction)
    assert math_delivery_conflicts("Compare.", disputed + "That's wrong.", prior_drafts=[previous])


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
