"""Index authenticated editions, retrieve relevant memories, freeze new tasks."""
from typing import Protocol
from ..domain.guided_final_experience import is_final_teacher_edition

from ..domain.experience_evolution import digest, validate_identifier, validate_scope
from ..domain.reasoning_bank import (
    FORMAT_VERSION, MAX_RETRIEVAL, RETRIEVAL_INSTRUCTION, ReasoningBankUnavailable,
    edition_reference, entries_from_edition, freeze_selection, no_new_memory, reading_logic_entries,
    validate_memory_context_types,
)


class ReasoningBankPort(Protocol):
    def get_edition(self, identifier: str) -> dict: ...
    def index(self, entries: list[dict]) -> dict: ...
    def has_entries(self, scope: str, edition_ids=None, context_types=None) -> bool: ...
    def embedding_identity(self) -> str: ...
    def select_memories(self, scope: str, query: str, limit: int, edition_ids=None, context_types=None) -> dict: ...


class ReasoningBank:
    def __init__(self, port: ReasoningBankPort):
        self._port = port

    def index_edition(self, edition_id):
        edition = self._port.get_edition(validate_identifier(edition_id))
        if no_new_memory(edition.get("text")):
            return {"status": "empty", "indexed": 0, "merged": 0, "edition_ref": edition_reference(edition)}
        if any(e.get("guided_teacher_followup_projection_version") == 1 for e in edition.get("episodes", [])):
            raise ValueError("Adopt the observed disclosure-teacher edition in its own role")
        if is_final_teacher_edition(edition):
            raise ValueError("Adopt the final-answer teacher edition for its role instead of indexing it as general reasoning")
        if edition["scope"] == "review":
            raise ValueError("reasoning_bank_generation_scope_required")
        entries = entries_from_edition(edition)
        reference = edition_reference(edition)
        if not entries:
            return {"status": "empty", "indexed": 0, "merged": 0, "edition_ref": reference}
        try:
            return {"status": "indexed", **self._port.index(entries), "edition_ref": reference}
        except ReasoningBankUnavailable as error:
            return {"status": "unavailable", "indexed": 0, "merged": 0,
                    "edition_ref": reference, "error": str(error)}

    def reading_logic(self, frozen, judgment, *, limit):
        """Retrieve only the chosen reflections from this immutable coaching edition.

        This store belongs to the reader. Neither the generation bank nor the
        reader's own incoming proposals can publish a grading rule here.
        """
        entries = reading_logic_entries(frozen)
        receipt = {"version": 1, "edition": frozen["digest"], "query_sha256": digest(judgment),
                   "embedding": self._port.embedding_identity(), "limit": limit}
        if not entries:
            return {**receipt, "status": "empty", "matches": []}
        editions = [frozen["digest"]]
        try:
            if not self._port.has_entries("reading_logic", editions):
                self._port.index(entries)
            selection = self._port.select_memories("reading_logic", judgment, limit, editions)
        except ReasoningBankUnavailable as error:
            return {**receipt, "status": "unavailable", "error": str(error), "matches": []}
        # The index ranks ids. Use only the actual frozen wording and provenance.
        by_id = {entry["id"]: entry for entry in entries}
        matches = []
        for match in selection["matches"]:
            entry = by_id[match["entry"]["id"]]
            matches.append({"id": entry["id"], "source": entry["sources"][0]["source"],
                            "reflection": entry["principle"], "score": match["score"]})
        return {**receipt, "status": "retrieved", "matches": matches,
                "upstream_execution": selection["execution"]}

    def retrieve(self, scope, task_text, limit=5, edition_ids=None, context_types=None):
        validate_scope(scope)
        if scope == "review":
            raise ValueError("reasoning_bank_generation_scope_required")
        if (not isinstance(task_text, str) or not task_text.strip() or len(task_text) > 32000
                or "\x00" in task_text):
            raise ValueError("reasoning_bank_invalid_task")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_RETRIEVAL:
            raise ValueError("reasoning_bank_invalid_limit")
        if edition_ids is not None:
            edition_ids = sorted({validate_identifier(identifier) for identifier in edition_ids})
        context_types = validate_memory_context_types(context_types)
        context_filter = {"context_types": context_types} if context_types is not None else {}
        receipt = {"format_version": FORMAT_VERSION, "scope": scope, "query": task_text,
                   "query_sha256": digest(task_text), "limit": limit, "edition_ids": edition_ids,
                   "embedding": self._port.embedding_identity(),
                   "retrieval_instruction": RETRIEVAL_INSTRUCTION}
        if context_filter:
            receipt.update(context_filter_version=1, **context_filter)
        if not self._port.has_entries(scope, edition_ids, **context_filter):
            return {"status": "empty", "matches": [], "receipt": {**receipt, "status": "empty"}}
        try:
            selection = self._port.select_memories(scope, task_text, limit, edition_ids, **context_filter)
            matches = [m for m in selection["matches"] if not no_new_memory(m["entry"].get("principle"))]
        except ReasoningBankUnavailable as error:
            return {"status": "unavailable", "matches": [],
                    "receipt": {**receipt, "status": "unavailable", "error": str(error)}}
        return {"status": "retrieved", "matches": matches,
                "receipt": {**receipt, "status": "retrieved", "matched": len(matches),
                            "upstream_execution": selection["execution"]}}

    def freeze(self, agent_experience_config, queries_by_scope, limit=5, edition_ids=None, context_types=None):
        if not isinstance(queries_by_scope, dict):
            raise ValueError("reasoning_bank_invalid_queries")
        context_filter = {"context_types": context_types} if context_types is not None else {}
        selections = {scope: self.retrieve(scope, task, limit, edition_ids, **context_filter)
                      for scope, task in queries_by_scope.items() if scope != "review"}
        return freeze_selection(agent_experience_config, selections)
