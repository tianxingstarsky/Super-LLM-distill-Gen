"""Turn a replayed text teacher revision into an attributed, answer-keyed correction exercise."""
import re

from lib.contexts.datasets.contracts import assistant_target_repetition
from .guided_answers import number
from .guided_training_targets import (
    GUIDED_TARGET_SCHEMA, GuidedTargetHeld, assemble_guided_target, correction_exercise,
)
from .tutor_calculation import inconsistent_table_total, refuted_chain_equations
from .tutor_delivery import delivery_issues, tutor_instruction_echoes


def _requested_ratio(question, answer):
    """Bind numerator and denominator in the order asked. Never infer symbols from initials."""
    requested = re.match(
        r"(?:find|compute|determine|what is) (?:the )?ratio of (?:the )?([a-z]+) to (?:the )?([a-z]+)\b",
        " ".join(question.split()), re.I,
    )
    if not requested:
        return None
    symbols = []
    for term in requested.groups():
        if len(term) == 1:
            symbols.append(term)
            continue
        definitions = set(re.findall(
            rf"\$([a-zA-Z])\$\s+(?:be |is |denotes )?(?:the )?{re.escape(term)}\b", answer, re.I,
        ))
        if len(definitions) != 1:
            return None
        symbols.append(definitions.pop())
    return "/".join(symbols) if symbols[0] != symbols[1] else None


def _boxed_value(question, answer):
    """Read the final box, never an earlier number if the last box is not a scalar."""
    ratio = _requested_ratio(question, answer)
    if ratio:
        answer = re.sub(r"\\[dt]?frac\{([A-Za-z])\}\{([A-Za-z])\}", r"\1/\2", answer)
    boxes = re.split(r"\\boxed\s*\{", answer)[1:]
    if not boxes:
        return None
    values = set()
    for part in boxes:
        text, closed, _ = part.partition("}")
        value = number(text) if closed else None
        if ratio and closed and "=" in text:
            subject, _, rhs = text.partition("=")
            if "".join(subject.split()) != ratio:
                return None
            value = number(rhs)
            if value is None:
                return None
        if value is None and closed and re.search(r"(?i)\bsolve (?:the )?equation\b", question):
            # A single unknown must be the subject, not a parameter in the proof.
            assignment = re.fullmatch(r"\s*([a-zA-Z])\s*=\s*([+-]?\d+)\s*", text)
            symbols = re.findall(r"(?<![A-Za-z])[A-Za-z](?![A-Za-z])", question)
            if assignment and set(symbols) == {assignment[1]}:
                value = number(assignment[2])
        if value is not None:
            values.add(value)
    return value if len(values) == 1 else None


def _retracted_display(error, answer, history):
    """Only attribute a rejected display to a prior draft that actually contains it."""
    start, end = error["span"]
    before = answer[:start].rstrip()
    after = answer[end:].lstrip()
    for opener, closer in (("$$", "$$"), (r"\[", r"\]")):
        if before.endswith(opener) and after.startswith(closer):
            break
    else:
        return False
    if not re.match(r"(?:(?:is|was) (?:wrong|false|incorrect)\b|是(?:错的|错误的|不对的)|不成立)",
                    after[len(closer):].lstrip(), re.I):
        return False
    literal = re.escape("".join(error["equation"].split()))
    prior = re.compile(r"(?<![\d.])" + literal + r"(?!\d|\.\d)")
    return any(prior.search("".join(step["earlier_solution"].split())) for step in history)


def tutor_correction_target(case, history, receipt, *, reference, provenance):
    """The reviewer checked the delivery. Its private reasoning and verdict stay out of the input."""
    question = case["question"]
    expected = number(reference)
    if expected is None:
        raise ValueError("A numeric reference is required for a tutor correction")
    choice = receipt["response"]["choices"][0]
    reply = choice["message"]
    answer = reply["content"]
    trace = reply.get("reasoning_content") or ""
    if not history or not trace.strip() or not answer.strip() or choice["finish_reason"] != "stop":
        raise GuidedTargetHeld("incomplete_correction")
    value = _boxed_value(question, answer)
    if value is None:
        raise GuidedTargetHeld("unresolved_final_value")
    if value != expected:
        raise GuidedTargetHeld("answer_key_mismatch")
    if any(not _retracted_display(error, answer, history) for error in refuted_chain_equations(question, answer)):
        raise GuidedTargetHeld("refuted_delivery_equation")
    if inconsistent_table_total(answer):
        raise GuidedTargetHeld("inconsistent_table_total")
    if delivery_issues(question, answer, []):
        raise GuidedTargetHeld("language_or_tool_claim")
    # The actual revision question is quoted in the exercise. Private instructions never are.
    system = [m for m in receipt["request"]["messages"] if m["role"] == "system"]
    if tutor_instruction_echoes(question, system, reply):
        raise GuidedTargetHeld("copied_private_instruction")
    if re.search(r"(?i)</?tool_call>|\b(?:REVISE_TEACHER|teacher_work|reviewer_feedback)\b", trace + "\n" + answer):
        raise GuidedTargetHeld("workflow_marker")
    if not re.search(r"[A-Za-z\u4e00-\u9fff]{2,}", answer.replace(r"\boxed", "")):
        raise GuidedTargetHeld("missing_explanation")
    instruction = (
        "请结合原题、先前解答和收到的核查意见给出修正后的解答。意见也可能出错。"
        if re.search(r"[\u4e00-\u9fff]", question) else
        "Revisit the original problem using the earlier solution and the feedback it received. "
        "Check the feedback against the problem and give the corrected solution."
    )
    exercise = correction_exercise(question, instruction, history)
    target = {"role": "assistant", "reasoning_content": trace, "content": answer}
    record = assemble_guided_target(case["case_id"], exercise, target, {
        **provenance, "schema": GUIDED_TARGET_SCHEMA, "objective": "guided_correction",
        "guidance_received": True, "independent_solution": False, "answer_author": "teacher",
        "answer_model": receipt["response"]["model"], "reasoning_origin": "native_teacher_revision",
        "evidence_basis": "answer_key_and_delivery_review", "review_scope": "answer_only",
        "answer_key_check": True, "checked_value": str(value), "correction_rounds": len(history),
    })
    for thinking in (trace, ""):
        if assistant_target_repetition([record["messages"][0], dict(role="assistant", content=answer, thinking=thinking)]):
            raise GuidedTargetHeld("repeated_target")
    return record
