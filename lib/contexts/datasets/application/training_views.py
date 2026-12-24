"""Align each published training view with its final eligible review decisions."""
from lib.contexts.review.contracts import requires_guided_review
from lib.contexts.workflows.contracts import training_record
from ..domain.control_text_projection import mark_training_control_text, without_control_text_metadata
from ..domain.training_projection import admitted_questions, paired_training_records, preferred_training_record
from .trainer_export import prepare_trl_export


def reviewed_training_views(target, records, recipe, *, trl, paired):
    """Yield the projections present for one row, including those to be removed."""
    for row in records:
        if row["status"] != "eligible":
            continue
        native = preferred_training_record(target, row, recipe.get("generation_preferences"),
                                           sft_output_style=recipe.get("sft_output_style"))
        native = admitted_questions(target, row, native, recipe)
        views = {"native": mark_training_control_text(native)}
        if trl:
            payload = native
            if target == "rlaif":
                payload = admitted_questions(target, row, preferred_training_record(target, row, reward_model=True), recipe)
            converted = prepare_trl_export("dpo" if target == "rlaif" else target,
                                           [{"id": row.get("id"), **payload}])
            if not converted["ready"]:
                raise ValueError("training_view_mismatch")
            views["trl"] = converted["rows"][0]
        if paired and requires_guided_review(recipe, target, row):
            payload = without_control_text_metadata(training_record(target, row))
            views["with-reasoning"], views["answer-only"] = paired_training_records(
                admitted_questions(target, row, payload, recipe))
        yield views, (row.get("review_repair") or {}).get("grade") == "B"
