"""Identify a stand-alone sentence quoting an actual tutor instruction."""
import re

from .knowledge_reasoning_editor import omit_local_quotes
from .tutor_calculation import refuted_chain_equations
from .tutor_delivery import delivery_issues, tutor_instruction_echoes


# Only explicit attributions to the writing setup. A warning or self-question is not an attribution.
_ATTRIBUTION = re.compile(
    r"\b(?:instruction|system prompt|style request|in the style|style instruction)\b|系统(?:提示|指令)|写作要求", re.I)
_SUBSTANCE = re.compile(
    r"[\d+=^*/$%<>→±∑π÷×≤≥√{}\\]|\b(?:if|because|therefore|unless|suppose|implies|imply|otherwise)\b|"
    r"如果|假设|因为|因此|所以|否则", re.I)
_QUOTED = re.compile(r'"([^"\n]+)"|“([^”\n]+)”')


def _attributed_quotes(original, instructions, clauses):
    edits = []
    for line in original.splitlines():
        if not any(c in line.casefold() for c in clauses):
            continue
        for match in _QUOTED.finditer(line):
            quote = (match[1] or match[2]).strip().rstrip("…").removesuffix("...").strip()
            if not any(c in quote.casefold() for c in clauses) or not any(quote in s for s in instructions):
                continue
            before, after = line[:match.start()], line[match.end():]
            lead = re.split(r"(?<=[.?!。？！])\s+", before)[-1]
            if not _ATTRIBUTION.search(lead) or re.search(r'\b(?:check|verify|proof|assume|whether)\b', lead, re.I):
                continue
            if after.startswith((" — ", " – ")):
                sentence = re.match(r".*?[.?!。？！](?=\s|$)", after)
                if not sentence or not re.search(r'\b(?:language|classmate|style|[Ee]nglish)\b', sentence[0]):
                    continue
                right = sentence.end()
            else:
                end = re.match(r"^[)）]?[.!?。？！]?(?=\s|$)", after)
                if not end:
                    continue
                right = end.end()
            if _SUBSTANCE.search(lead + after[:right]) or _SUBSTANCE.search(quote.replace(r'\boxed{}', '')):
                continue
            start = len(before) - len(lead)
            end = match.end() + right
            # Avoid joining adjacent words if removing the attribution.
            end += len(line[end:]) - len(line[end:].lstrip())
            fragment = line[start:end]
            if original.count(fragment) == 1:
                edits.append(fragment)
    return edits


def preview_quote_edit(question, messages, reply):
    """Offer a reversible reading copy only. Even a valid patch is not a training decision."""
    trace = reply.get("reasoning_content")
    answer = reply.get("content")
    if not trace or not answer:
        return {"status": "missing_channels"}
    copies = tutor_instruction_echoes(question, messages, reply)
    if not copies:
        return {"status": "unchanged"}
    if ("content" in copies or delivery_issues(question, answer, [])
            or refuted_chain_equations(question, answer)):
        return {"status": "check_final_answer"}
    openings = [turn["content"] for turn in messages if turn["role"] == "system"]
    fragments = _attributed_quotes(trace, openings, copies["reasoning_content"])
    if not fragments:
        return {"status": "no_safe_span"}
    try:
        derived, patch = omit_local_quotes(trace, fragments, final_answer=answer)
    except ValueError as exc:
        return {"status": "no_safe_span", "reason": str(exc)}
    if tutor_instruction_echoes(question, messages, dict(reply, reasoning_content=derived)):
        return {"status": "incomplete_coverage"}
    return {"status": "preview", "derived_reasoning": derived, "patch": patch}
