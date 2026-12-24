"""Read a complete, data-only set of private demonstrations at a task boundary."""
from functools import lru_cache
import json
import os
from pathlib import Path
from typing import Annotated, Literal

import yaml
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictInt, StringConstraints, ValidationError

from lib.domain.workflow_qa_director import MAX_DIRECTOR_RULE_CHARS
from ..domain.experience_evolution import digest
from .tutor_task_profile import validate_profile


DEFAULT_PROFILE = "normal-qwen4-35ba3b"
CONFIG_DIR = Path(__file__).resolve().parents[4] / "configs"
Text = Annotated[str, StringConstraints(pattern=r"\S")]
Fields = dict[str, JsonValue]
Dialogue = list[tuple[Text, Text]]
Submissions = list[tuple[Text, Fields]]
Edit = tuple[Text, list[tuple[Text, Literal["replace", "append"], Text]]]


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Routes(Section):
    knowledge_application: Dialogue
    document_reading: Dialogue


class Author(Section):
    opening: Text
    closing: Text
    sft: Routes
    multiturn: Routes
    mixed: Dialogue


class SourceAuthor(Section):
    opening: Text
    closing: Text
    pairs: Dialogue


class OpenAuthor(Section):
    pairs: Dialogue
    reconsider: Dialogue
    boundary: Text


class Turn(Section):
    role: Literal["system", "user", "assistant"]
    content: Text


class Followup(Section):
    opening: Text
    pairs: list[tuple[list[Turn], Fields]]
    closing: Text


class Review(Section):
    opening: Text
    pairs: Submissions
    closing: Text


class StructuredPractice(Section):
    pairs: list[tuple[Fields, Fields]]
    closing: Text


class Design(StructuredPractice):
    opening: Text


class ReadingDraft(Section):
    text: Text
    question: Text
    draft: tuple[Text, Text]


class Writing(ReadingDraft):
    final: tuple[Text, Text]


class Editing(ReadingDraft):
    edit: Edit
    verify: Edit | None = None


class ReadingAuthor(Section):
    opening: Text
    writing: list[Writing]
    editing: list[Editing]


class ToolPractice(Section):
    user: Text
    turns: list[tuple[Text, Fields, Fields]] = Field(min_length=1)


class ReadingEditor(Section):
    dialogue: Dialogue
    practice: list[ToolPractice]


class ReadingGuidance(Section):
    """Optional defaults for a document reader, not a second set of tool protocols."""
    question_rules: Text = Field(max_length=MAX_DIRECTOR_RULE_CHARS)
    answer_rules: Text = Field(max_length=MAX_DIRECTOR_RULE_CHARS)
    planner: Text
    independent_reading: Text


class Contrast(Section):
    answer: Text
    reasoning: Text


class Reference(Turn):
    role: Literal["assistant"]
    reasoning_content: Text


class PreferenceCase(Section):
    prompt: list[Turn] = Field(min_length=1)
    reference_response: Reference
    opposite_short: Contrast
    off_topic_short: Contrast
    associative_drift_short: Contrast


class PreferenceAuthor(Section):
    opening: Text
    cases: list[PreferenceCase]
    closing: Text


class AgentEdits(Section):
    lessons: Submissions
    cli_lessons: Submissions
    action_lessons: Submissions


class ContextTuning(Section):
    schema_version: StrictInt = Field(ge=1, le=1)
    name: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$")]
    revision: StrictInt = Field(ge=1)
    author: Author
    structured_closing: Text
    source_author: SourceAuthor
    open_author: OpenAuthor
    followup: Followup
    reading_design: Design
    reading_guidance: ReadingGuidance | None = None
    review: Review
    dialogue_review: Review
    guided_review: Submissions
    paired_review: Submissions
    delivery_review: StructuredPractice
    preservation: Dialogue
    reading_author: ReadingAuthor
    reading_editor: ReadingEditor
    preference_author: PreferenceAuthor
    preference_review: Review
    agent_edit: AgentEdits
    evolution: Dialogue
    tutors: dict[Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]+$")], Fields]

    def receipt(self):
        return {"schema_version": self.schema_version, "name": self.name,
                "revision": self.revision, "sha256": digest(self.model_dump(mode="json", exclude_none=True))}

    def examples(self):
        """Compile fresh lists. Never share mutable exercise objects across runs."""
        sections = self.model_dump(mode="json", exclude_none=True, exclude={"tutors", "evolution"})
        for key in ("reading_design", "delivery_review"):
            for pair in sections[key]["pairs"]:
                pair[0] = json.dumps(pair[0], ensure_ascii=False, separators=(",", ":"))
        return sections


class _ProfileLoader(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
    def construct_mapping(self, node, deep=False):
        names = set()
        for key, _ in node.value:
            if key.tag != "tag:yaml.org,2002:str" or key.value in names:
                raise ValueError(f"Invalid or duplicate key at line {key.start_mark.line + 1}")
            names.add(key.value)
        return super().construct_mapping(node, deep=deep)


def _validate_workshop(author):
    from ..application.compose_reading import reading_workshop
    from .production_lead import reading_author_protocol

    for name in ("writing", "editing"):
        policy = reading_author_protocol(adaptive=name == "editing")
        for i, lesson in enumerate(getattr(author, name)):
            path = f"reading_author.{name}[{i}]"
            if name == "editing" and lesson.edit[1] and not lesson.verify:
                raise ValueError(f"{path}: missing verify")
            try:
                reading_workshop([lesson.model_dump(exclude_none=True)], policy)
            except ValueError as exc:
                raise ValueError(f"{path}: {exc}") from exc


def _validate_practice(profile):
    from lib.contexts.review.contracts import (
        comparison_submission_schema, delivery_schema, editor_tools, guided_schema,
        review_evolution_submission_schema,
    )
    from lib.prompts.workflow_goal_review import reading_investigation_v1
    from ..domain.agent_trajectory_optimization import agent_optimization_tool, practice_patch

    def check(path, value, schema):
        error = next(Draft202012Validator(schema).iter_errors(value), None)
        if error:
            raise ValueError(f"{path}{error.json_path[1:]}: invalid {error.validator}")

    for name, task in profile.tutors.items():
        try:
            validate_profile(task)
        except ValueError as exc:
            raise ValueError(f"tutors.{name}: {exc}") from exc
    patch_schema = agent_optimization_tool()["function"]["parameters"]
    for lesson, examples in profile.agent_edit.model_dump(mode="json").items():
        for i, (_, decision) in enumerate(examples):
            check(f"agent_edit.{lesson}[{i}][1]", practice_patch(decision), patch_schema)
    for i, (history, action) in enumerate(profile.followup.pairs):
        reason, message = action.get("reason"), action.get("user_message")
        if (not history or history[-1].role != "assistant" or type(action.get("continue")) is not bool
                or not isinstance(reason, str) or not reason.strip()
                or action["continue"] and (not isinstance(message, str) or not message.strip())):
            raise ValueError(f"followup.pairs[{i}]: invalid user continuation")
    _validate_workshop(profile.reading_author)
    for name, schema in (("review", review_evolution_submission_schema()),
                         ("dialogue_review", review_evolution_submission_schema(dialogue=True)),
                         ("delivery_review", delivery_schema()),
                         ("preference_review", comparison_submission_schema(True))):
        for i, (_, submission) in enumerate(getattr(profile, name).pairs):
            check(f"{name}.pairs[{i}][1]", submission, schema)
    for name in ("guided_review", "paired_review"):
        for i, (_, submission) in enumerate(getattr(profile, name)):
            checks = submission.get("checks")
            multi = isinstance(checks, list) and any(isinstance(step, dict) and "request" in step for step in checks)
            blank_turn = {"user": {}, "reasoning": {}, "answer": {}}
            check(f"{name}[{i}][1]", submission, guided_schema([blank_turn] * 2 if multi else ()))
    actions, observations = editor_tools(guided_schema()["properties"]["checks"], ["previous"],
                                         independent_reading=True, contiguous=True)
    tools = {tool["function"]["name"]: tool["function"]["parameters"]
             for tool in [*actions, *observations, *reading_investigation_v1()["tools"]]}
    for i, example in enumerate(profile.reading_editor.practice):
        for j, (name, args, receipt) in enumerate(example.turns):
            path = f"reading_editor.practice[{i}].turns[{j}]"
            if name not in tools or receipt.get("practice") is not True:
                raise ValueError(f"{path}: unknown tool or unmarked demonstration")
            check(path, args, tools[name])


@lru_cache(maxsize=4)
def _yaml(content: bytes):
    return yaml.load(content.decode("utf-8-sig"), Loader=_ProfileLoader)


@lru_cache(maxsize=4)
def _parse(content: bytes, base: bytes | None):
    # A specialty replaces whole sections. Never merge dialogue turns by index.
    raw = _yaml(content)
    if base is not None:
        if not {"name", "schema_version", "revision"} <= raw.keys() or raw["name"] == DEFAULT_PROFILE:
            raise ValueError("A derived profile needs its own name, schema_version and revision")
        parent = _yaml(base)
        if not isinstance(parent, dict) or parent.get("name") != DEFAULT_PROFILE or "extends" in parent:
            raise ValueError(f"Expected a standalone {DEFAULT_PROFILE} base profile")
        raw = {**parent, **raw}
        del raw["extends"]
    profile = ContextTuning.model_validate(raw)
    _validate_practice(profile)
    return profile


def load_context_tuning(path=None):
    selection = path or os.environ.get("DATAFORGE_CONTEXT_PROFILE") or DEFAULT_PROFILE
    try:
        if str(selection) in {DEFAULT_PROFILE, "qwen4-law"}:
            selection = CONFIG_DIR / f"{selection}.yaml"
        content = Path(selection).read_bytes()
        raw = _yaml(content)
        base = None
        if isinstance(raw, dict) and "extends" in raw:
            # No user-controlled paths or recursive includes. Both files key the cache.
            if raw["extends"] != DEFAULT_PROFILE:
                raise ValueError(f"extends must name {DEFAULT_PROFILE}")
            base = (CONFIG_DIR / f"{DEFAULT_PROFILE}.yaml").read_bytes()
        return _parse(content, base).model_copy(deep=True)
    except ValidationError as exc:
        failure = exc.errors(include_input=False)[0]
        field = ".".join(map(str, failure["loc"]))
        raise ValueError(f"Invalid context profile at {field}: {failure['msg']}") from None
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        raise ValueError("Invalid context profile YAML" + where) from None
    except (OSError, UnicodeError):
        raise ValueError("Cannot read context profile. Check DATAFORGE_CONTEXT_PROFILE and UTF-8 encoding.") from None
    except ValueError as exc:
        raise ValueError(f"Invalid context profile: {exc}") from None


def evolution_dialogue(spec):
    """Read examples only for a new induction request using a compatible prompt."""
    from lib.prompts.workflow_experience import EVOLVE_EXPERIENCE, MEMORY_GENERALIZATION, experience_dialogue
    if spec not in (EVOLVE_EXPERIENCE, MEMORY_GENERALIZATION):
        return []
    return experience_dialogue(spec, pairs=load_context_tuning().evolution)
