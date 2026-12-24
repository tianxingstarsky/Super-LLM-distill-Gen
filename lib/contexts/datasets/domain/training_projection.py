"""Project accepted records to training rows without changing scored answers."""
from copy import deepcopy
from lib.contexts.workflows.contracts import training_record, rlaif_reward_model_record
from lib.domain.reasoning_fields import sft_training_messages
from .training_control import projected_training_control, with_training_control
from .control_text_projection import mark_training_control_text, without_control_text_metadata


def _admitted_question(content, row):
    """Remove only the generated reading wrapper, never a speaker inside a source or a quote."""
    if not isinstance(content, str):
        return content
    source = row.get("source_context") or {}
    contract = row.get("qa_contract") or (source.get("qa_contract") if isinstance(source, dict) else None)
    if content.startswith("资料：\n"):
        prefix, labels = "资料：\n", ("用户消息：", "问题：")
    elif content.startswith("Source material:\n"):
        prefix, labels = "Source material:\n", ("User message:", "Question:")
    else:
        return content
    if isinstance(contract, dict):
        passage, question = contract.get("visible_context"), contract.get("question")
        if isinstance(passage, str) and passage and isinstance(question, str) and question:
            start = prefix + passage + "\n\n"
            if any(content == start + label + "\n" + question for label in labels):
                return start + question
    elif isinstance(source, dict) and source.get("kind") == "document":
        # The document-only generator has no question contract. Never guess between
        # multiple occurrences of the label inside the passage.
        separator = "\n\n" + labels[0] + "\n"
        if content.count(separator) == 1:
            before, _, after = content.partition(separator)
            if before[len(prefix):].strip() and after.strip():
                return before + "\n\n" + after
    return content


def admitted_questions(target, row, payload, recipe):
    """Project the learner utterance at admission, keeping pre-admission evidence intact."""
    if not recipe or recipe.get("training_question_version") != 1:
        return payload
    field = {"sft": "messages", "multiturn": "messages", "cot": "question",
             "dpo": "prompt", "orpo": "prompt", "rlaif": "prompt"}.get(target)
    if not field:
        return payload
    messages = payload.get(field)
    if isinstance(messages, str):
        value = _admitted_question(messages, row)
        return payload if value == messages else {**payload, field: value}
    if isinstance(messages, list):
        for index, turn in enumerate(messages):
            if turn.get("role") != "user":
                continue
            value = _admitted_question(turn.get("content"), row)
            if value != turn.get("content"):
                copy = messages.copy()
                copy[index] = {**turn, "content": value}
                return {**payload, field: copy}
            break
    return payload


def formal_answer_record(record):
    """Project the actual learner conversation, without private assistant channels."""
    visible = {"messages": sft_training_messages(record["messages"], drop=True)}
    for key in ("tools", "images"):
        if record.get(key):
            visible[key] = deepcopy(record[key])
    return without_control_text_metadata(visible)


def paired_training_records(record):
    """One accepted draft, two loader modes. Never regenerate or edit visible content."""
    full = without_control_text_metadata({"messages": sft_training_messages(record["messages"])})
    for key in ("tools", "images"):
        if record.get(key):
            full[key] = deepcopy(record[key])
    answers = [m for m in full["messages"] if m["role"] == "assistant" and not m.get("tool_calls")]
    if not answers or any(not m.get("reasoning_content", "").strip() or not m.get("content", "").strip()
                          for m in answers):
        raise ValueError("incomplete_paired_answer")
    # These are target template settings. The original generation effort stays
    # in the unchanged workflow record, including per-turn provider settings.
    return with_training_control(full, "high"), with_training_control(formal_answer_record(full), "low")


def preferred_training_record(target, row, preferences=None, *, reward_model=False,
                              sft_output_style=None, annotate_controls=False):
    """Keep internal candidate projections raw; exports may opt into v3 tags."""
    record = rlaif_reward_model_record(row) if reward_model else training_record(target, row)
    if target in {"sft", "multiturn", "cot"} and "control_text_config" in row:
        record = {**record, "control_text_config": deepcopy(row["control_text_config"]),
                  **({"control_text_node": row["control_text_node"]} if "control_text_node" in row else {})}
    style = (sft_output_style if sft_output_style is not None else
             preferences["values"]["cot_style"] if preferences else None)
    if target == "cot":
        question = row["question"]
        prompt = question if isinstance(question, list) else [{"role": "user", "content": question}]
        control = projected_training_control(row, [*prompt, {"role": "assistant"}])
        record = {**record, **({"training_control": control} if control else {})}
        return mark_training_control_text(record) if annotate_controls else record
    if target not in {"sft", "multiturn"}:
        return mark_training_control_text(record) if annotate_controls else record
    messages = sft_training_messages(record["messages"], drop=style == "drop")
    control = projected_training_control(row, messages)
    record = {**record, "messages": messages, **({"training_control": control} if control else {})}
    return mark_training_control_text(record) if annotate_controls else record
