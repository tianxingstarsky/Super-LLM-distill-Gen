"""Translate a model's intent into a bounded assignment and a resumable production goal."""
from lib.domain.source_line_ranges import resolve_source_line_ranges
from lib.prompts.workflow_goal_author import freeze_goal_author
from lib.prompts.workflow_goal_director import GOAL_DIRECTOR_V2
from lib.prompts.workflow_goal_review import GOAL_DELIVERY_V1, GOAL_SUBMIT_V1, REVIEW_GOAL_V3
from .goal_conversation import freeze_conversation


def requested_goal(brief):
    return goal_command(brief)[0]


def goal_command(brief):
    """Separate opt-in lead capabilities from the actual assignment."""
    if not isinstance(brief, str) or not brief.strip():
        return None, False, False, False
    command, *body = brief.strip().split(maxsplit=1)
    if command.casefold() in {"/goal", "goal/"}:
        options = set()
        while body:
            option, *rest = body[0].split(maxsplit=1)
            if option.casefold() not in {"+python", "+edit", "+blind-edit", "+cite"}:
                break
            options.add(option.casefold())
            body = rest
        if not body:
            raise ValueError("production_goal_required")
        editor = "independent" if "+blind-edit" in options else "+edit" in options
        return body[0], "+python" in options, editor, "+cite" in options
    return None, False, False, False


def freeze_goal(objective, coaching=None):
    return {"version": 2, "objective": objective, "director": GOAL_DIRECTOR_V2,
            "author": freeze_goal_author(), "review": REVIEW_GOAL_V3,
            "conversation": freeze_conversation(coaching),
            "delivery": GOAL_DELIVERY_V1, "submit": GOAL_SUBMIT_V1}


def prepare_goal_options(targets, generation, director, review, *, reading_composition=False):
    """Fill omitted settings before the new run selects its native review protocol."""
    stages = [stage for stage in targets if stage in {"sft", "multiturn"}]
    generation = dict(generation or {})
    for stage in stages:
        generation.setdefault(stage, {"enabled": True, "answer_mode": "native_joint"})
    if director is None and reading_composition:
        director = {"enabled": True, "learning_goal": "document_reading",
                    "type_weights": {"closed_book": 0, "grounded": 100, "partial": 0,
                                     "multi_source": 0, "distractor": 0}}
    elif director is None:
        # Keep the ordinary mixed-use probability. The compact planner binds a
        # single verified passage for each reading task.
        director = {"enabled": True, "learning_goal": "mixed",
                    "learning_goal_mix": {"version": 1, "document_reading_probability": .2},
                    "type_weights": {"closed_book": 80, "grounded": 20, "partial": 0,
                                     "multi_source": 0, "distractor": 0}}
    if review is None:
        review = {"mode": "auto", "guided_rounds": 2}
    return generation, director, review


def validate_goal_route(targets, generation, director, guided_quality, sft_review_version):
    stages = set(targets) & {"sft", "multiturn"}
    if (not stages or not director.get("enabled") or not guided_quality
            or "sft" in stages and sft_review_version != 1
            or any(generation[stage].get("answer_mode") != "native_joint" for stage in stages)):
        raise ValueError("production_goal_requires_native_guided_review")


def supports_goal_plan(recipe, inputs):
    if ("workflow.qa_director" in recipe.get("node_prompts", {}).get("director", {})
            or inputs.get("question_separation") or recipe.get("open_qa")):
        return False
    return all(c.get("kind") == "document" and c.get("source_line_material_id")
               and c.get("source_context_pack") and not c.get("human_design")
               and c.get("assigned_type") in ("closed_book", "grounded")
               for c in inputs["candidates"])


def _reading_passages(decision, primary, materials):
    """Keep the director's evidence separate from the passage the reader has to search."""
    support = decision.get("support", [])
    if not isinstance(support, list):
        raise ValueError("invalid_source_line_ranges")
    identity = primary["material_id"]
    anchors = [primary]
    for span in support:
        if not isinstance(span, list) or len(span) not in (2, 3):
            raise ValueError("invalid_source_line_ranges")
        anchors.append({"material_id": span[0] if len(span) == 3 else identity,
                        "start_line": span[-2], "end_line": span[-1]})

    # One pack can contain unrelated papers. Membership alone is insufficient.
    blocks = resolve_source_line_ranges(materials, anchors)
    by_id = {m["material_id"]: m for m in materials}
    source_id = by_id[identity].get("source_id")
    grouped = {}
    for span in anchors:
        other = span["material_id"]
        if other != identity and (not source_id or by_id[other].get("source_id") != source_id):
            raise ValueError("qa_director_evidence_not_in_source")
        grouped.setdefault(other, []).append((span["start_line"], span["end_line"]))

    if "window" in decision:
        window = decision["window"]
        if window == "unit":
            window = [1, by_id[identity]["line_count"]]
        if not isinstance(window, list) or len(window) != 2 or any(type(n) is not int for n in window):
            raise ValueError("invalid_source_line_ranges")
        if not all(window[0] <= start <= end <= window[1] for start, end in grouped[identity]):
            raise ValueError("qa_director_evidence_not_in_source_line_ranges")
        grouped[identity] = [window]
    passages = []
    for key, spans in grouped.items():
        for start, end in sorted(spans):
            if passages and passages[-1]["material_id"] == key and start <= passages[-1]["end_line"] + 1:
                passages[-1]["end_line"] = max(passages[-1]["end_line"], end)
            else:
                passages.append({"material_id": key, "start_line": start, "end_line": end})
    return passages, [block["text"].strip() for block in blocks]


def assign_goal_task(decision, index, candidate, materials, *, allow_skip=False, reading_evidence=False):
    """Only the host supplies identities, verbatim evidence and learner-visible excerpts."""
    if not isinstance(decision, dict) or type(decision.get("index")) is not int or decision["index"] != index:
        raise ValueError("invalid_qa_director_task")
    if allow_skip and "skip_reason" in decision:
        return {"id": candidate["id"], **{k: v for k, v in decision.items() if k not in ("index", "id")}}
    if (not isinstance(decision.get("question"), str)
            or not decision["question"].strip() or not isinstance(decision.get("goal"), str)
            or not decision["goal"].strip()):
        raise ValueError("invalid_qa_director_task")

    def location(span):
        if not isinstance(span, list) or len(span) != 2:
            raise ValueError("invalid_source_line_ranges")
        return {"material_id": candidate["source_line_material_id"],
                "start_line": span[0], "end_line": span[1]}

    primary = location(decision.get("lines"))
    if (reading_evidence and candidate.get("learning_goal") == "document_reading"
            and candidate["assigned_type"] == "grounded"):
        passages, quotes = _reading_passages(decision, primary, materials)
    else:
        block, = resolve_source_line_ranges(materials, [primary])
        passages, quotes = [primary], [block["text"].strip()]
    route = decision.get("route")
    if route not in ("knowledge", "situation", "conditional", "clarify"):
        raise ValueError("invalid_qa_director_answer_policy")
    question = decision["question"].strip()
    if route == "situation" and candidate["assigned_type"] == "closed_book":
        nested = decision.get("situation")
        if isinstance(nested, dict) and "visible" in nested and "visible" in decision and nested["visible"] != decision["visible"]:
            raise ValueError("invalid_source_line_ranges")
        visible = location(decision.get("visible", nested.get("visible") if isinstance(nested, dict) else None))
        block, = resolve_source_line_ranges(materials, [visible])
        terms = block["text"].strip()
        if not primary["start_line"] <= visible["start_line"] <= visible["end_line"] <= primary["end_line"]:
            raise ValueError("qa_director_visible_context_not_in_source")
        if terms not in question:
            question = terms + "\n\n" + question
    return {"id": candidate["id"], "qa_type": candidate["assigned_type"],
            "question": question, "guidance": decision.get("guidance", ""),
            "answer_policy": route if route in ("clarify", "conditional") else "answer",
            "dialogue_design": {"interaction_goal": decision["goal"]},
            "source_line_ranges": passages, "visible_context": "", "evidence_quotes": quotes}


def plan_goal_dialogue(tasks, candidate, materials, maximum_turns):
    """One source, one dialogue. Future questions are intentions, never fabricated history."""
    if not 1 < len(tasks) <= maximum_turns or candidate["assigned_type"] != "closed_book":
        raise ValueError("invalid_qa_director_batch")
    steps = [assign_goal_task(task, i, candidate, materials) for i, task in enumerate(tasks, 1)]
    first = steps[0]
    # All turns refer to one text. Bind the actual ranges once and preserve
    # each future request privately so the director can adapt to the reply.
    start, end = first["source_line_ranges"][0]["start_line"], first["source_line_ranges"][0]["end_line"]
    for step in steps[1:]:
        span, = step["source_line_ranges"]
        if span["start_line"] > end + 1 or span["end_line"] < start - 1:
            raise ValueError("invalid_qa_director_batch")
        start, end = min(start, span["start_line"]), max(end, span["end_line"])
    window = {**first["source_line_ranges"][0], "start_line": start, "end_line": end}
    first["source_line_ranges"] = [window]
    first["evidence_quotes"] = [resolve_source_line_ranges(materials, [window])[0]["text"].strip()]
    first["dialogue_design"]["turn_guidance"] = [step["question"] for step in steps[1:]]
    return first
