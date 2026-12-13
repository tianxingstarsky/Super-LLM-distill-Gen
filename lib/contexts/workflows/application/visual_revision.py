"""Learn from observed edits in a separate, explicitly selected visual memory."""
from ..domain.experience_evolution import digest
from ..domain.visual_revision import visual_revision_episode


class LearnVisualRevisions:
    def __init__(self, kind, bank):
        self.kind, self.bank = kind, bank

    def observe(self, before, after, *, feedback, evidence, decision, evidence_status="model_assessed"):
        if evidence_status not in {"model_assessed", "human_confirmed"}:
            raise ValueError("visual_revision_assessor_required")
        episode = visual_revision_episode(self.kind, before, after, feedback=feedback,
                                          evidence=evidence, decision=decision)
        decision = episode["visual_revision"]["decision"]
        outcome = {"improved": "success", "regressed": "failure", "uncertain": "unknown"}[decision]
        # Each comparison owns a single claim. Never pick another task from the queue.
        run_id = digest([episode, evidence_status])[:32]
        return self.bank.experience.record_observation(
            "reasoning", episode, run_id=run_id, outcome=outcome, evidence_status=evidence_status,
            source_record={"before": before, "after": after},
            source_receipt={"version": 1, **episode["visual_revision"]})

    def propose(self, observation_id, *, parent_id=None):
        app = self.bank.experience
        record = app.get_observation(observation_id)
        if record["source_receipt"].get("kind") != self.kind or record["outcome"] == "unknown":
            raise ValueError("visual_revision_unresolved")
        batch = (app.get_observation_batch(record["batch_id"]) if record["batch_id"] else
                 app.claim_observation_batch("reasoning", max_records=1, run_id=record["run_id"]))
        if [x["id"] for x in batch.get("entries", [])] != [observation_id]:
            raise ValueError("visual_revision_claim_changed")
        if batch["status"] == "proposed":
            return app.get_version(batch["edition_id"])
        if batch["status"] == "no_update":
            return batch["official_result_receipt"]
        proposal = self.bank.learn("reasoning", batch["records"][0], parent_id=parent_id)
        app.complete_official_observation_batch(
            batch["id"], proposal if proposal.get("status") == "no_update" else proposal["id"])
        return proposal

    def select(self, edition_id, *, items):
        """Resolve chosen items from storage, never from an imported conversation."""
        edition = self.bank.experience.get_version(edition_id)
        entries = edition.get("upstream_memory_items", [])
        if (not items or any(type(i) is not int or not 1 <= i <= len(entries) for i in items)
                or len(set(items)) != len(items)):
            raise ValueError("visual_revision_missing_memory")
        return {"kind": self.kind, "edition_id": edition_id, "edition_sha256": edition["sha256"],
                "items": list(items), "text": "\n\n".join(entries[i - 1] for i in items)}
