"""Validate the data-only task profile once at the local input boundary."""
from jsonschema import Draft202012Validator


_TEXT = {"type": "string", "pattern": r"\S"}
_EXAMPLE = {
    "type": "object", "additionalProperties": False,
    "required": ["question", "draft", "feedback", "verdict"],
    "properties": {**dict.fromkeys(("question", "draft", "feedback"), _TEXT),
                   "verdict": {"enum": ["pass", "revise", "hold_source"]},
                   "requires": {"const": "marked_passages"}},
}
_PROFILE = Draft202012Validator({
    "type": "object", "additionalProperties": False,
    "required": ["id", "version", "teacher", "student", "review", "tools", "examples"],
    "properties": {
        "id": {"type": "string", "pattern": "^[a-zA-Z0-9_-]{1,80}$"},
        "version": _TEXT, "teacher": _TEXT, "student": _TEXT, "review": _TEXT,
        "teacher_thinking": {"type": "boolean"},
        "teacher_context": {"const": "conversation/1"},
        "context_policy": {
            "type": "object", "additionalProperties": False,
            "required": ["mode", "example_groups"],
            "properties": {"mode": {"const": "adaptive/1"}, "example_intro": _TEXT,
                           "example_groups": {"type": "integer", "minimum": 0}},
        },
        "solution_check": {"enum": ["literal-math/1", "literal-math/2"]},
        "result_binding": {"const": "declared/1"},
        "source_review": {"enum": ["question/1", "question/2"]},
        "bind_single_draft": {"type": "boolean"},
        "revision": {
            "type": "object", "additionalProperties": False,
            "required": ["reviewer", "author", "examples"],
            "properties": {
                "reviewer": _TEXT, "author": _TEXT,
                "accept_labeled_revise": {"type": "boolean"},
                "teach_drafts": {"type": "boolean"},
                "examples": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["question", "draft", "feedback", "delivery"],
                    "properties": dict.fromkeys(("question", "draft", "feedback", "delivery", "takeaway"), _TEXT),
                }},
            },
        },
        "review_index": {
            "type": "object", "additionalProperties": False, "required": ["format", "review"],
            "properties": {"format": {"const": "markdown/1"}, "review": _TEXT},
        },
        "tools": {"type": "array", "uniqueItems": True,
                  "items": {"enum": ["calculate", "check_python"]}},
        "examples": {"type": "array", "items": _EXAMPLE},
    },
})


def is_geometry_sketch(profile):
    """This stage delivers a diagram to the same author, not an answer to the exercise."""
    return profile["id"] == "olympiad-vision" and profile["version"] == "geometry-draw-1.0"


def bind_environment(task, previous, requested, notebook, factory):
    """Only new auto runs may fall back. Frozen Python work needs its original runtime."""
    frozen = previous.get("environment", {}).get("mode")
    if not requested and not previous and task and task["id"] == "adaptive" and notebook is None:
        requested = "auto"
    if frozen and requested in (None, "auto"):
        requested = frozen
    if requested is None:
        return None, notebook
    if requested not in ("auto", "python", "text") or not task:
        raise ValueError("Choose a task profile and a supported agent environment")
    if requested == "text" or "check_python" not in task["tools"]:
        if requested == "python" or notebook is not None:
            raise ValueError("This environment does not allow Python execution")
        return "text", None
    if notebook is None and factory:
        try:
            notebook = factory()
        except ValueError:
            if requested != "auto":
                raise
    if notebook is None and requested == "python":
        raise ValueError("The selected Python notebook is unavailable")
    return ("python" if notebook else "text"), notebook


def validate_profile(profile):
    error = next(_PROFILE.iter_errors(profile), None)
    if error:
        raise ValueError(f"Invalid tutor profile at {error.json_path}: {error.message}")
    if profile.get("teacher_context") and profile["tools"]:
        raise ValueError("Conversation-only teacher profiles require an empty tool list")
    for example in profile["examples"]:
        if example["verdict"] == "hold_source" and "source_review" not in profile:
            raise ValueError("Incomplete exercise examples require source review")
        if "requires" in example and "review_index" not in profile:
            raise ValueError("Marked passage examples require a review index")
        if any(line.strip().split(" ", 1)[0] in ("PASS", "REVISE_TEACHER", "REVISE_STUDENT", "HOLD_SOURCE")
               for line in example["feedback"].splitlines()):
            raise ValueError("Set example decisions in verdict, not in feedback")
