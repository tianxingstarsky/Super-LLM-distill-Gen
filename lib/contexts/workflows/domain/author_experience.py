"""Question-scoped author trials from verified deliveries and this run's reviews."""

from .authored_task_contract import learner_request_text
from .dialogue_style_context import context_message_provenance
from .experience_evolution import digest
from .native_cot import NATIVE_CONTEXT_CONTRACT
from .reasoning_bank import memory_context_assignments, validate_proposed_memory_items


def _delivered_attempts(row, history, config):
    """Keep the final verdict and only those corrections that survived in their original context."""
    from lib.contexts.review.contracts import guided_release_valid

    final = history[-1]
    if (row.get("review_repair", {}).get("grade") == "B" or row.get("semantic_status") == "revised_unreviewed"
            or not config.get("paired_answers")
            or not guided_release_valid(row, final.get("payload"), config)):
        return
    messages = final["payload"]["messages"]
    for attempt, revision in zip(history, history[1:]):
        # The full reviewer may have approved a draft vetoed by the answer reader.
        if attempt["observation"]["verdict"]["keep"] or not attempt.get("revision"):
            continue
        index = attempt["hint"]["index"]
        before = attempt["payload"]["messages"]
        after = revision["payload"]["messages"]
        if before[index] != after[index] and after[:index + 1] == messages[:index + 1]:
            yield attempt
    yield final


def _reviewed_proposals(target, row, review_config):
    """Use the exact version archived by the reviewer. Ignore projected formats."""
    if target not in {"sft", "multiturn"}:
        return
    audit = row.get("guided_review")
    if audit:
        attempts = audit["attempts"]
        if not any((a.get("memory") or {}).get("status") == "proposed" for a in attempts):
            return
        if audit.get("target") != target:
            return
        if review_config:
            attempts = _delivered_attempts(row, attempts, review_config)
        elif (row.get("review_repair") or {}).get("guided_sha256") != digest(audit):
            return
        for attempt in attempts:
            if (attempt.get("memory") or {}).get("status") == "proposed":
                yield attempt["observation"], attempt["memory"]
    elif not review_config and target == "sft" and (archive := row.get("reviewed_first_draft")):
        receipt = archive.get("memory_receipt") or {}
        if receipt.get("status") == "proposed" and (row.get("native_sft_review_evolution") or {}).get(
            "archive_sha256"
        ) == digest(archive):
            yield archive["observation"], receipt


class AuthorExperience:
    """Keep only transferable methods. Full drafts and conversations stay in their archives."""

    def __init__(self, policy):
        self.policy = policy
        self.recent = {}
        for item in policy.get("workspace_methods", ()):
            self._remember(item["route"], item["kind"], item["text"], item["source"], True)

    def _remember(self, route, kind, text, source, indexed):
        shelf = self.recent.setdefault((route, kind), {})
        key = source["item_sha256"]
        shelf.pop(key, None)
        shelf[key] = {"text": text, "source": source, "indexed": indexed}
        if len(shelf) > self.policy["history"]:
            shelf.pop(next(iter(shelf)))

    def delivered_sources(self):
        """Only fresh delivery receipts, never previous seeds or archived drafts."""
        for (route, kind), shelf in self.recent.items():
            if route not in ("document_reading", "knowledge_application"):
                continue
            for item in shelf.values():
                source = item["source"]
                if item["indexed"] and not source.get("previous_delivery"):
                    yield {"route": route, "kind": kind, "source": source}

    def observe(self, target, row):
        if self.policy.get("proactive") and (row.get("status") != "eligible" or row.get("images")
                or row.get("semantic_status") == "revised_unreviewed"):
            return
        route = (row.get("qa_contract") or {}).get("learning_goal") or self.policy["learning_goal"]
        review_config = None if row.get("images") else self.policy.get("verified_review")
        for observed, receipt in _reviewed_proposals(target, row, review_config):
            proposal = observed.get("memory_proposal") or {}
            if (
                observed.get("status") != "observed"
                or proposal.get("status") != "proposed"
                or (observed.get("checkpoint") or {}).get("response_sha256")
                != digest(observed.get("raw_response"))
                or receipt.get("origin") != "same_review_call"
                or receipt.get("proposal_sha256") != digest(proposal)
                or receipt.get("sha256") != digest({k: v for k, v in receipt.items() if k != "sha256"})
            ):
                continue
            items = validate_proposed_memory_items(proposal["memory_items"])
            assignments = memory_context_assignments(items)
            source = {
                "edition_id": receipt["edition_id"],
                "edition_sha256": receipt["edition_sha256"],
                "observation_sha256": digest(observed),
                "target": target,
            }
            for item in items:
                if len(item.encode("utf-8")) > self.policy["max_bytes"]:
                    continue
                key = digest(item)
                for kind in assignments[key]:
                    self._remember(route, kind, item, {**source, "item_sha256": key},
                                   (receipt.get("index") or {}).get("status") == "indexed")

    def candidates(self, recipe, task):
        """A previous turn's style must never select guidance for the current turn."""
        history = task.get("prompt") or []
        user = next((i for i in reversed(range(len(history))) if history[i].get("role") == "user"), None)
        if user is None or (not self.recent and not self.policy.get("proactive")):
            return
        question = history[user].get("content")
        if not isinstance(question, str) or not question.strip():
            return
        if self.policy["version"] == 2:
            question = learner_request_text(question)
            if not question:
                return
        route = (task.get(NATIVE_CONTEXT_CONTRACT) or {}).get("learning_goal") or self.policy["learning_goal"]
        notes = context_message_provenance(history[user + 1 :], recipe)
        kinds = [*(notes[-1]["context_types"] if notes else ()), "common"]
        choices = {}
        for kind in kinds:
            shelf = self.recent.get((route, kind), {})
            for key in reversed(shelf):
                choices.setdefault(key, shelf[key])
        if choices or self.policy.get("proactive"):
            return {"question": question, "context_types": kinds, "learning_goal": route, "items": choices}

    def select(self, candidates, ranking, *, available, existing=""):
        """Only order with retrieved ids. Text always comes from the bound review."""
        selected, applied = [], []
        items = candidates["items"]
        limit = (
            min(available, self.policy["max_bytes"]) if available is not None else self.policy["max_bytes"]
        )
        version = self.policy["version"]
        receipt = {
            "version": version,
            "scope": "run_author_trial",
            "learning_goal": candidates["learning_goal"],
            "context_types": candidates["context_types"],
            "query_sha256": digest(candidates["question"]),
            "ranking": ranking["status"],
            "globally_adopted": False,
        }
        if version == 1:
            # Preserve the original request bytes when resuming a sealed v1 recipe.
            keys = dict.fromkeys([*ranking["keys"], *items])
        else:
            threshold = self.policy["min_cosine"]
            matches = [
                match for match in ranking.get("matches", ())
                if items.get(match["item_sha256"], {}).get("indexed")
            ]
            receipt.update(embedding=ranking.get("embedding"), min_cosine=threshold, matches=matches)
            keys = {match["item_sha256"]: match["cosine"] for match in matches if match["cosine"] >= threshold}
        duplicate = False
        for key in keys:
            if key not in items:
                continue
            item = items[key]
            if item["text"] in existing:
                duplicate = True
                continue
            text = "\n\n".join([self.policy["instruction"], *selected, item["text"]])
            if len(text.encode("utf-8")) > limit:
                continue
            selected.append(item["text"])
            applied.append(item["source"] if version == 1 else {**item["source"], "cosine": keys[key]})
            if len(selected) == self.policy["limit"]:
                break
        if selected:
            guidance = "\n\n".join([self.policy["instruction"], *selected])
            return guidance, {
                **receipt,
                "status": "applied",
                "system_guidance_sha256": digest(guidance),
                "applied": applied,
            }
        if version == 2:
            reason = ranking["status"]
            if reason == "retrieved":
                reason = "capacity" if keys else "below_threshold" if matches else "no_matching_items"
                if duplicate:
                    reason = "already_present"
            return None, {**receipt, "status": "skipped", "reason": reason, "applied": []}
