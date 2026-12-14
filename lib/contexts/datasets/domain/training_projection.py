"""Project accepted records to training rows without changing scored answers."""
from copy import deepcopy
from lib.contexts.workflows.contracts import training_record, rlaif_reward_model_record
from lib.domain.reasoning_fields import sft_training_messages
from .training_control import projected_training_control, with_training_control
from .control_text_projection import mark_training_control_text, without_control_text_metadata


def formal_answer_record(record):
    """Project the actual learner conversation, without private assistant channels."""
    visible = {"messages": sft_training_messages(record["messages"], drop=True)}
    if record.get("tools"):
        visible["tools"] = deepcopy(record["tools"])
    return without_control_text_metadata(visible)


def paired_training_records(record):
    """One accepted draft, two loader modes. Never regenerate or edit visible content."""
    full = without_control_text_metadata({"messages": sft_training_messages(record["messages"])})
    if record.get("tools"):
        full["tools"] = deepcopy(record["tools"])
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
