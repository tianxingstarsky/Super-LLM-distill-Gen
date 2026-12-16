"""Project a reviewed math solution or correction with its real supervision boundary."""
import re

from lib.contexts.datasets.contracts import assistant_target_repetition
from .guided_answers import answer_tail, final_declaration_spans, number, numerical_statement
from .guided_training_targets import (
    GUIDED_TARGET_SCHEMA, GuidedTargetHeld, assemble_guided_target, correction_exercise,
)
from .tutor_calculation import refuted_chain_equations
from .tutor_delivery import delivery_issues, tutor_instruction_echoes
from .tutor_math_evidence import disputed_arithmetic, math_delivery_conflicts, normalized_products


_PRIVATE_CONTEXT = re.compile(
    r"\b(?:reviewer_observation|system (?:message|prompt|instructions?)|(?:previous|prior) (?:conversation|messages?) "
    r"(?:shows?|says?|mentions?|suggests?))\b"
    r"|系统提示词|审查员的内部指令", re.I)
_SOURCE_UNRESOLVED = re.compile(
    r"\b(?:as (?:written|stated),? (?:the |this )?(?:problem is inconsistent|answer (?:isn't|is not) determined)"
    r"|the (?:polynomial|equation|diagram|figure|expression) (?:itself )?is missing)\b"
    r"|(?:题目|原题|题干)(?:本身)?(?:缺少必要条件|信息不足|条件矛盾)", re.I)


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
        if value is None and closed and not ratio:
            assignment = re.fullmatch(r"\s*([a-zA-Z])\s*=\s*([+-]?\d+)\s*", text)
            if assignment:
                # Bind a named result to the requested variable, not an intermediate.
                requested = re.search(
                    r"(?i:\b(?:find|determine|solve for|values? of|all natural numbers|all integers))"
                    r"\s+(?:\$|\\\()?\s*" + assignment[1] + r"(?=\s*(?:\$|\\\)|\\in\b|[.,?!]|$|for\b|such\b))",
                    question)
                symbols = set(re.findall(r"(?<![A-Za-z])[A-Za-z](?![A-Za-z])", question))
                if requested or (symbols == {assignment[1]} and re.search(r"(?i)\bsolve (?:the )?equation\b", question)):
                    value = number(assignment[2])
        if value is not None:
            values.add(value)
    return value if len(values) == 1 else None


def declared_result(question, answer):
    """Bind a result before comparing the key. Never search the solution for a matching number."""
    # Normalize just the parsing copy. The receipt and supervised text stay unchanged.
    def scalar_fraction(match):
        value = number(match[1])
        return match[0] if value is None else r"\boxed{" + str(value) + "}"

    answer = re.sub(r"\\boxed\s*\{\s*([+-]?\\[dt]?frac\{[+-]?\d+\}\{[+-]?\d+\})\s*\}",
                    scalar_fraction, answer)
    text = re.sub(r"(?im)^([ \t]*(?:#+\s+)?(?:\*\*|__)?)(answer)(?=[ \t]*[:：])",
                  r"\1Final answer", answer)
    has_box = bool(re.search(r"\\boxed\s*\{", answer))
    boxed = _boxed_value(question, answer) if has_box else None
    if has_box and boxed is None:
        return None
    start, tail = answer_tail(text)
    if tail is None:
        # A stray, repeated or unfinished answer line makes a previous box ambiguous.
        return None if final_declaration_spans(text) else boxed
    if not text[:start].strip():
        raise GuidedTargetHeld("missing_explanation")
    if re.fullmatch(r"(?:\$+|\\[([])?\s*\\boxed\s*\{[^{}]*\}\s*(?:\$+|\\[)\]])?[。.]?", tail):
        return boxed
    value = number(tail.removesuffix("。").removesuffix("."))
    if value is None:
        value = number(numerical_statement(tail))
    if has_box and boxed != value:
        return None
    return value


def tutor_math_target(case, history, receipt, *, reference, provenance, flexible_result=False,
                      check_products=False):
    """The reviewer checked the delivery. Its private reasoning and verdict stay out of the input."""
    question = case["question"]
    expected = number(reference)
    if expected is None:
        raise ValueError("A numeric reference is required for a math target")
    choice = receipt["response"]["choices"][0]
    reply = choice["message"]
    answer = reply["content"]
    trace = reply.get("reasoning_content") or ""
    if not trace.strip() or not answer.strip() or choice["finish_reason"] != "stop":
        raise GuidedTargetHeld("incomplete_correction" if history else "incomplete_solution")
    if _SOURCE_UNRESOLVED.search(answer):
        raise GuidedTargetHeld("unresolved_source")
    value = declared_result(question, answer) if flexible_result else _boxed_value(question, answer)
    if value is None:
        raise GuidedTargetHeld("unresolved_final_value")
    if value != expected:
        raise GuidedTargetHeld("answer_key_mismatch")
    drafts = [step["earlier_solution"] for step in history]
    arithmetic = normalized_products(answer) if check_products else answer
    if check_products:
        drafts = [normalized_products(d) for d in drafts]
    findings = math_delivery_conflicts(question, arithmetic, prior_drafts=drafts)
    if any("table" in item for item in findings):
        raise GuidedTargetHeld("inconsistent_table_total")
    if findings or (history and any(disputed_arithmetic(error, arithmetic, drafts)
                                    for error in refuted_chain_equations(question, arithmetic))):
        raise GuidedTargetHeld("refuted_delivery_equation")
    if delivery_issues(question, answer, []):
        raise GuidedTargetHeld("language_or_tool_claim")
    # The actual revision question is quoted in the exercise. Private instructions never are.
    system = [m for m in receipt["request"]["messages"] if m["role"] == "system"]
    if tutor_instruction_echoes(question, system, reply):
        raise GuidedTargetHeld("copied_private_instruction")
    if _PRIVATE_CONTEXT.search(trace + "\n" + answer) and not _PRIVATE_CONTEXT.search(question):
        raise GuidedTargetHeld("private_context_reference")
    if re.search(r"(?i)</?tool_call>|\b(?:REVISE_TEACHER|teacher_work|reviewer_feedback|HOLD_SOURCE)\b", trace + "\n" + answer):
        raise GuidedTargetHeld("workflow_marker")
    if not re.search(r"[A-Za-z\u4e00-\u9fff]{2,}", answer.replace(r"\boxed", "")):
        raise GuidedTargetHeld("missing_explanation")
    instruction = (
        "请结合原题、先前解答和收到的核查意见给出修正后的解答。意见也可能出错。"
        if re.search(r"[\u4e00-\u9fff]", question) else
        "Revisit the original problem using the earlier solution and the feedback it received. "
        "Check the feedback against the problem and give the corrected solution."
    )
    exercise = correction_exercise(question, instruction, history) if history else question
    target = {"role": "assistant", "reasoning_content": trace, "content": answer}
    record = assemble_guided_target(case["case_id"], exercise, target, {
        **provenance, "schema": GUIDED_TARGET_SCHEMA,
        "objective": "guided_correction" if history else "independent_solution",
        "guidance_received": bool(history), "independent_solution": not history, "answer_author": "teacher",
        "answer_model": receipt["response"]["model"],
        "reasoning_origin": "native_teacher_revision" if history else "native_teacher_solution",
        "evidence_basis": "answer_key_and_delivery_review", "review_scope": "answer_only",
        "answer_key_check": True, "checked_value": str(value), "correction_rounds": len(history),
    })
    for thinking in (trace, ""):
        if assistant_target_repetition([record["messages"][0], dict(role="assistant", content=answer, thinking=thinking)]):
            raise GuidedTargetHeld("repeated_target")
    return record
