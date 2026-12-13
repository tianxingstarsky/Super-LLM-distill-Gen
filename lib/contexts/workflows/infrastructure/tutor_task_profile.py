"""Validate the data-only task profile once at the local input boundary."""
from jsonschema import Draft202012Validator


_TEXT = {"type": "string", "pattern": r"\S"}
_EXAMPLE = {
    "type": "object", "additionalProperties": False,
    "required": ["question", "draft", "feedback", "verdict"],
    "properties": {**dict.fromkeys(("question", "draft", "feedback"), _TEXT),
                   "verdict": {"enum": ["pass", "revise"]}},
}
_PROFILE = Draft202012Validator({
    "type": "object", "additionalProperties": False,
    "required": ["id", "version", "teacher", "student", "review", "tools", "examples"],
    "properties": {
        "id": {"type": "string", "pattern": "^[a-zA-Z0-9_-]{1,80}$"},
        "version": _TEXT, "teacher": _TEXT, "student": _TEXT, "review": _TEXT,
        "teacher_thinking": {"type": "boolean"},
        "tools": {"type": "array", "uniqueItems": True,
                  "items": {"enum": ["calculate", "check_python"]}},
        "examples": {"type": "array", "items": _EXAMPLE},
    },
})


def is_geometry_sketch(profile):
    """This stage delivers a diagram to the same author, not an answer to the exercise."""
    return profile["id"] == "olympiad-vision" and profile["version"] == "geometry-draw-1.0"


def validate_profile(profile):
    error = next(_PROFILE.iter_errors(profile), None)
    if error:
        raise ValueError(f"Invalid tutor profile at {error.json_path}: {error.message}")
    for example in profile["examples"]:
        if any(line.strip().split(" ", 1)[0] in ("PASS", "REVISE_TEACHER", "REVISE_STUDENT")
               for line in example["feedback"].splitlines()):
            raise ValueError("Set example decisions in verdict, not in feedback")
