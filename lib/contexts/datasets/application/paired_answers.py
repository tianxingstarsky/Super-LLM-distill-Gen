"""Stream reviewed native answers to aligned training files after final deduplication."""
from lib.contexts.review.contracts import guided_publication_valid, requires_guided_review
from lib.contexts.workflows.contracts import training_record
from ..domain.control_text_projection import without_control_text_metadata
from ..domain.training_projection import admitted_questions, paired_training_records


def publish_paired_answers(target, records, recipe, write):
    """Existing imports and other formats keep their own admission policies."""
    count = turns = 0
    for row in records:
        if row["status"] != "eligible" or not requires_guided_review(recipe, target, row):
            continue
        payload = without_control_text_metadata(training_record(target, row))
        if (row.get("guided_review", {}).get("target") != target
                or not guided_publication_valid(row, payload, recipe["review_repair"])):
            raise ValueError("unverified_paired_answer")
        full, direct = paired_training_records(admitted_questions(target, row, payload, recipe))
        count += 1
        turns += sum(m["role"] == "assistant" and not m.get("tool_calls") for m in full["messages"])
        write("with-reasoning", full)
        write("answer-only", direct)
    return {"version": 1, "dialogs": count, "turns": turns}
