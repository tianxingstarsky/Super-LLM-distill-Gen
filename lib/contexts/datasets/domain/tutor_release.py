"""Keep model decisions, independent evidence and training eligibility distinct."""


def release_decision(facts, decision):
    key = facts["case_id"]
    if not decision:
        return "hold", "pending independent inspection"
    split = decision.get("split")
    reason = decision.get("evidence")
    if split not in ("train", "evaluation", "hold") or not isinstance(reason, str):
        raise ValueError(f"Invalid dataset decision for {key}")
    if split != "hold":
        if facts["review"] != "review_passed" or not reason.strip():
            raise ValueError(f"Require a passing review and separate inspection for {key}")
        if facts["task"] == "design":
            render = facts.get("render_check")
            if not render or render["issues"]:
                raise ValueError(f"Missing or failed render inspection for {key}")
        if facts["task"] == "code":
            checks = facts.get("code_check")
            if (not checks or checks["status"] != "passed" or checks["failures"]
                    or not checks["total"] > 0 or checks["passed"] != checks["total"]):
                raise ValueError(f"Missing or failed execution checks for {key}")
    return split, reason.strip()


def training_pair(question, answer, image_path):
    if not answer.strip():
        raise ValueError("A completed assistant answer is required")
    row = {"messages": [{"role": "user", "content": question},
                        {"role": "assistant", "content": answer}]}
    if image_path:
        row["images"] = [image_path]
    return row
