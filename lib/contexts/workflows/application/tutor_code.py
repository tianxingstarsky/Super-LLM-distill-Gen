"""Check one archived delivery independently of the model's review decision."""
from hashlib import sha256

from ..domain.tutor_code import same_value, validate_function


def check_code_sample(case, outcome, checks, invoke):
    source = outcome["teacher_work"]
    report = dict(case_id=case["case_id"], question_sha256=checks["question_sha256"],
                  teacher_work_sha256=sha256(source.encode()).hexdigest(), review_status=outcome["status"],
                  passed=0, total=len(checks["tests"]), failures=[])
    try:
        validate_function(source, checks["function"], checks["parameters"])
    except ValueError as error:
        return dict(report, status="invalid", failures=[{"reason": str(error)}])

    for index, test in enumerate(checks["tests"], 1):
        try:
            after, actual = invoke(source, checks["function"], test["args"])
        except ValueError:
            report["failures"].append(dict(test=index, reason="execution_error"))
            return dict(report, status="error")
        if not same_value(after, test["args"]):
            report["failures"].append(dict(test=index, reason="input_changed"))
        elif not same_value(actual, test["expected"]):
            report["failures"].append(dict(test=index, reason="wrong_return"))
        else:
            report["passed"] += 1
    return dict(report, status="failed" if report["failures"] else "passed")
