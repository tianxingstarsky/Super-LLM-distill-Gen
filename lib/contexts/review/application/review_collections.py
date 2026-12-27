"""Review streamed collections once and preserve each recipe's canonical response."""
from __future__ import annotations
from .automatic_ports import ReviewCollectionsPort
from ..domain.repair import validate_review_repair, skips_post_generation_review
from ..domain.candidate_content import candidate_digest as digest
from ..domain.review_evolution import native_sft_review_evolution_enabled
from ..domain.document_revision import guided_publication_valid
from ..domain.guided_review import requires_guided_review
from lib.domain.workflow_reasoning_route import cot_updates_sft
from lib.contexts.workflows.contracts import PREFERENCE_TARGETS, native_generation_enabled


class ReviewGeneratedCollections:
    def __init__(self, port: ReviewCollectionsPort, recipe: dict):
        self._port, self.recipe = port, recipe

    def execute(self, collections):
        config = validate_review_repair(self.recipe.get("review_repair"))
        if config is None:
            return collections
        port = self._port
        review_targets = tuple(target for target in self.recipe["targets"]
                               if not skips_post_generation_review(self.recipe, target))
        if not review_targets:
            self._port.skip_review()
            return collections
        native_projection = ("cot" in review_targets and len(collections.get("cot", []))
                             and native_generation_enabled(self.recipe, "sft")
                             and not self.recipe.get("repair_inputs") and not port.finalizing)
        selected_sft = "sft" in self.recipe["targets"] and bool(len(collections.get("sft", [])))
        if native_projection:
            # Production windows may hide unrequested SFT after generation.
            # Its lossless CoT view still holds the canonical full conversation.
            collections = dict(collections)
            if not len(collections.get("sft", [])):
                collections["sft"] = collections.get("cot", [])
            review_targets = tuple(dict.fromkeys("sft" if target == "cot" else target
                                                 for target in review_targets))
        linked = bool(cot_updates_sft(self.recipe) and len(collections.get("cot", []))
                      and not self.recipe.get("repair_inputs")
                      and not self._port.finalizing)
        # Native repair already authenticated and reviewed these inputs before
        # packaging. A terminal rejection intentionally has no training body
        # to hash; bind its negative receipt to that saved selection instead.
        native_terminals = {}
        if config.get("native_regeneration") is True and self.recipe.get("native_regeneration_version") == 1:
            for supplied in self.recipe.get("repair_inputs") or []:
                context = supplied.get("revision_context") or {}
                original = supplied.get("record") or {}
                if supplied.get("target") == "cot" and context.get("native_regeneration") is True:
                    native_terminals[digest([self._port.run_id, "cot", context.get("candidate_id")])] = (
                        digest(context), digest(original.get("question")), original.get("source_id"))
        skipped_sft = (sum(row.get("reasoning_route") == "sft_via_cot" for row in collections.get("sft", []))
                       if linked else 0)
        # Generated formats point at one stream. Submit each pair as one stage
        # item even with concurrent workers. Independent sources stay separate.
        pair_views = {}
        if self.recipe.get("preference_review_version") == 1 and not port.finalizing:
            for target in review_targets:
                if target in PREFERENCE_TARGETS and len(collections.get(target, [])):
                    owner = next((name for name in pair_views
                                  if collections[name] is collections[target]), target)
                    pair_views.setdefault(owner, []).append(target)
        derived_views = {name for views in pair_views.values() for name in views[1:]}
        inputs = tuple(target for target in review_targets if target not in derived_views)

        class Items:
            def __len__(self):
                return sum(len(collections.get(target, [])) for target in inputs) - skipped_sft

            def __iter__(self):
                for target in inputs:
                    for record in collections.get(target, []):
                        port.check_cancel()
                        if linked and target == "sft" and record.get("reasoning_route") == "sft_via_cot":
                            continue
                        if target in pair_views:
                            yield {"target": "dpo", "record": record, "preference_views": pair_views[target]}
                        else:
                            yield {"target": target, "record": record}

        def process(item):
            record = item["record"]
            receipt = record.get("review_repair", {})
            advisory = self.recipe.get("review_advisory_policy_version") == 1
            if (requires_guided_review(self.recipe, item["target"], record)
                    and (port.finalizing or "guided_review" in record or receipt.get("assessment") == "guided_review")):
                checked = {**record, "_review_target": item["target"]}
                if record.get("status") == "eligible":
                    try:
                        payload = port.payload(item["target"], record)
                    except (KeyError, ValueError, TypeError):
                        payload = None
                    if not guided_publication_valid(record, payload, config):
                        checked.update(status="quarantined", reason="guided_review_receipt_missing_or_changed")
                return [checked]
            pair_version = (self.recipe.get("preference_review_version")
                            if item["target"] in PREFERENCE_TARGETS else None)
            if (pair_version == 1 and (port.finalizing or self.recipe.get("revision_recheck_version") == 1)
                    and record.get("status") != "eligible"):
                # Frozen negative outcomes retain the original raw reply and
                # failure, including generation failures without any payload.
                return [{**record, "_review_target": item["target"]}]
            try:
                if item["target"] in {"sft", "cot"} and native_sft_review_evolution_enabled(self.recipe, record):
                    from ..domain.review_evolution import native_sft_review_evolution_release_valid
                    valid = native_sft_review_evolution_release_valid(record,
                        port.payload(item["target"], record), self.recipe["review_repair"])
                elif advisory:
                    from ..domain.advisory_policy import advisory_release_valid
                    valid = advisory_release_valid(record, port.payload(item["target"], record),
                        self.recipe["review_repair"], preference_review_version=pair_version)
                else:
                    valid = (receipt.get("status") in {"accepted", "rejected", "waiting_manual_review"}
                        and receipt.get("config_sha256") == digest(config)
                        and receipt.get("candidate_sha256") == digest(port.payload(item["target"], item["record"])))
            except (KeyError, TypeError, ValueError):
                valid = False
            if not valid and pair_version == 1 and port.finalizing:
                return [{**record, "_review_target": item["target"], "status": "quarantined",
                         "reason": "preference_review_receipt_missing_or_changed"}]
            if not valid and not advisory and item["target"] == "cot" and record.get("id") in native_terminals:
                valid = (record.get("status") == "quarantined"
                    and record.get("reason") in {"native_regeneration_failed_after_prefix_review", "native_answer_missing_after_retry"}
                    and receipt.get("status") == "rejected" and receipt.get("native_regeneration") is True
                    and receipt.get("config_sha256") == digest(config) and receipt.get("candidate_sha256") is None
                    and not any(record.get(field) for field in ("answer", "reasoning", "messages", "reasoning_prefill"))
                    and (record.get("revision_context") or {}).get("native_regeneration") is True
                    and native_terminals[record["id"]] == (digest(record["revision_context"]),
                        digest(record.get("question")), record.get("source_id")))
            rows = [{**record, "_review_target": item["target"]}] if valid else port.review_item(item)
            if "preference_views" in item:
                from .review_preference_view import preference_view
                return [preference_view(row, target, self.recipe)
                        for row in rows for target in item["preference_views"]]
            return rows
        reviewed = self._port.review_items(Items(), process)
        result = self._port.split_reviewed(reviewed, collections, targets=review_targets)
        if linked and skipped_sft:
            self._port.align_cot_sft(result, collections)
        if native_projection:
            self._port.align_native_cot(result)
            if not selected_sft:
                result["sft"] = []
        return result
