"""Execute one bounded production window in dependency order."""
from __future__ import annotations

from typing import Protocol

from ..domain.production import evaluated_quality_stop
from ..domain.targets import PREFERENCE_TARGETS, TARGETS
from ..domain.native_generation import native_generation_enabled
from lib.domain.workflow_reasoning_route import cot_updates_sft


class ProductionBatchPort(Protocol):
    def begin(self) -> None: ...
    def cpt_records(self, sources): ...
    def run_stage(self, stage, records): ...
    def directed_dialogues(self, records, *, needs_sft, needs_multiturn): ...
    def eligible_records(self, stage, records): ...
    def review_preference_sources(self, records): ...
    def include_dialogue_revisions(self, sources, dialogues): ...
    def preference_exports(self, pairs, targets) -> dict: ...
    def arithmetic_records(self, generated): ...
    def finalize_reasoning(self, collections, targets) -> None: ...
    def record_blocked_sft(self, records) -> None: ...
    def trim_reasoning(self, collections) -> None: ...


class GenerateProductionBatch:
    def __init__(self, port: ProductionBatchPort, recipe: dict):
        self._port, self.recipe = port, recipe

    def execute(self, generated, source_rows, active):
        self._port.begin()
        selected = set(active)
        native_projection = native_generation_enabled(self.recipe, "sft") and "cot" in selected
        collections = {target: [] for target in TARGETS}
        needs_sft = bool(selected & (PREFERENCE_TARGETS | {"sft", "cot"}))
        if "cpt" in selected:
            collections["cpt"] = self._port.cpt_records(source_rows if self.recipe["sources"] else generated)
        if "agent" in selected:
            collections["agent"] = self._port.run_stage("agent", source_rows)
        from ..domain.reading_session import reading_session_enabled
        reading = reading_session_enabled(self.recipe)
        directed = (self._port.directed_dialogues(generated, needs_sft=needs_sft,
                    needs_multiturn="multiturn" in selected and not reading)
                    if self.recipe.get("qa_director", {}).get("enabled") and (needs_sft or "multiturn" in selected and not reading) else None)
        if needs_sft:
            collections["sft"] = directed["sft"] if directed is not None else self._port.run_stage("sft", generated)
        if "multiturn" in selected:
            collections["multiturn"] = directed["multiturn"] if directed is not None and not reading else self._port.run_stage("multiturn", generated)
        if selected & PREFERENCE_TARGETS:
            if self.recipe.get("preference_source_review_version") == 1:
                collections["sft"], rows = self._port.review_preference_sources(collections["sft"])
            else:
                rows = self._port.eligible_records("sft", collections["sft"])
            if "dpo" in selected and self.recipe.get("revision_preference") and len(collections["multiturn"]):
                collections["multiturn"], rows = self._port.include_dialogue_revisions(rows, collections["multiturn"])
            pairs = self._port.run_stage("preference", rows)
            collections.update(self._port.preference_exports(pairs, selected & PREFERENCE_TARGETS))
        if not native_projection and ("cot" in selected or ("sft" in selected and cot_updates_sft(self.recipe))):
            rows = self._port.eligible_records("sft", collections["sft"])
            collections["cot"] = self._port.run_stage("cot", rows)
        if "gsm8k" in selected:
            collections["gsm8k"] = self._port.arithmetic_records(generated)
        if cot_updates_sft(self.recipe) or native_projection:
            self._port.finalize_reasoning(collections, selected)
        if evaluated_quality_stop(self.recipe.get("production") or {}) and selected & (PREFERENCE_TARGETS | {"cot"}):
            self._port.record_blocked_sft(collections["sft"])
        # Intermediate candidates must be processed before hiding unrequested formats.
        for target in set(collections) - selected:
            collections[target] = []
        if not cot_updates_sft(self.recipe) and not native_projection:
            self._port.trim_reasoning(collections)
        return collections
