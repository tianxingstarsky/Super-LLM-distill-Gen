"""Workspace-local, immutable candidates from completed lead reviews."""
from pathlib import Path
import re

from filelock import FileLock

from lib.contexts.datasets.contracts import delivery_manifest_matches
from lib.infrastructure.json_stream import iter_json_records
from lib.infrastructure.workflow_store import digest, read_json, verify_artifacts
from lib.io_utils import atomic_json
from ..application.lead_learning import ROUTES
from ..domain.qa_learning_goal_routing import effective_learning_goal
from ..domain.reasoning_bank import memory_context_assignments, validate_proposed_memory_items

MAX_ITEMS_PER_ROUTE = 4


class AuthorMethodStore:
    """A bounded, user/workspace-specific allow-list into the existing ReasoningBank.

    A proposed edition can exist even if the draft later failed. Only the
    packaging pass may contribute references. Never search all indexed proposals.
    """

    def __init__(self, repository, output):
        self.repository = repository
        workspace = digest(str(Path(output).resolve()))
        self.path = repository.root / "author-workspaces" / (workspace + ".json")

    def _references(self):
        if self.path.is_symlink() or self.path.parent.is_symlink():
            raise ValueError("author_method_store_unsafe_path")
        if not self.path.exists():
            return []
        data = read_json(self.path)
        if (not isinstance(data, dict) or not isinstance(data.get("refs"), list)
                or data.get("sha256") != digest(data["refs"])):
            raise ValueError("author_method_store_changed")
        return data["refs"]

    def remember(self, sources, limit):
        if self.path.parent.is_symlink():
            raise ValueError("author_method_store_unsafe_path")
        self.path.parent.mkdir(exist_ok=True)
        with FileLock(str(self.path) + ".lock", timeout=5):
            shelves = {}
            for row in [*self._references(), *sources]:
                shelf = shelves.setdefault((row["route"], row["kind"]), {})
                key = row["source"]["item_sha256"]
                shelf.pop(key, None)
                shelf[key] = row
            refs = [row for shelf in shelves.values() for row in list(shelf.values())[-limit:]]
            atomic_json(self.path, {"refs": refs, "sha256": digest(refs)})

    def methods(self, routes):
        # Freeze exact method text, never source conversations, decisions or marks.
        editions = {}
        for row in self._references():
            if row["route"] not in routes:
                continue
            source = row["source"]
            key = (source["edition_id"], source["edition_sha256"], source["observation_sha256"], source["target"])
            if key not in editions:
                try:
                    edition = self.repository.get_version(source["edition_id"])
                except ValueError as exc:
                    # An edition deleted by the owner is no longer a candidate.
                    if str(exc) != "experience_evolution_not_found":
                        raise
                    editions[key] = {}
                    continue
                receipt = edition.get("source_receipt") or {}
                if (edition.get("scope") != "reasoning" or receipt.get("kind") != "single_review_evolution"
                        or receipt.get("target") != source["target"]
                        or edition["sha256"] != source["edition_sha256"]
                        or receipt.get("review_observation_sha256") != source["observation_sha256"]):
                    raise ValueError("author_method_edition_changed")
                items = validate_proposed_memory_items(edition["upstream_memory_items"])
                assignments = memory_context_assignments(items)
                editions[key] = {(digest(text), kind): text for text in items for kind in assignments[digest(text)]}
            text = editions[key].get((source["item_sha256"], row["kind"]))
            if text:
                yield {**row, "text": text, "source": {**source, "previous_delivery": True}}


class LeadLessonStore:
    """Keep every revision. Only the newest entry per source enters the next pool."""

    def __init__(self, output):
        self.root = Path(output).resolve() / "lead-lessons"

    def _directory(self, route):
        if route not in ROUTES:
            raise ValueError("ambiguous_lead_lesson_route")
        directory = self.root / route
        if directory.resolve() != directory:
            raise ValueError("lead_lesson_unsafe_path")
        return directory

    @staticmethod
    def _key(entry, route):
        if (not isinstance(entry, dict) or entry.get("version") != 1 or entry.get("route") != route
                or entry.get("origin") not in ("retrospective", "proposal")
                or not isinstance(entry.get("source"), str) or not re.fullmatch("[0-9a-f]{64}", entry["source"])
                or not isinstance(entry.get("reflection"), str) or not entry["reflection"].strip()):
            raise ValueError("lead_lesson_integrity_error")
        return digest(entry)

    def _read(self, path):
        if path.is_symlink():
            raise ValueError("lead_lesson_unsafe_path")
        try:
            entry = read_json(path)
        except ValueError:
            raise ValueError("lead_lesson_integrity_error") from None
        if self._key(entry, path.parent.name) != path.stem:
            raise ValueError("lead_lesson_integrity_error")
        return entry

    def save(self, entry):
        directory = self._directory(entry["route"])
        key = self._key(entry, directory.name)
        path = directory / (key + ".json")
        directory.mkdir(parents=True, exist_ok=True)
        lock = directory / ".write.lock"
        if lock.is_symlink():
            raise ValueError("lead_lesson_unsafe_path")
        with FileLock(str(lock), timeout=30):
            if path.exists() or path.is_symlink():
                self._read(path)
            else:
                atomic_json(path, entry)
        return key

    def recent(self, route, limit=6):
        directory = self._directory(route)
        if limit <= 0 or not directory.exists():
            return []
        # Atomic writers can leave a pending file visible until the rename.
        paths = (path for path in directory.glob("*.json") if not path.name.startswith(".pending-"))
        newest = {}
        for path in sorted(paths, key=lambda p: (p.lstat().st_mtime_ns, p.name), reverse=True):
            entry = self._read(path)
            newest.setdefault(entry["source"], entry)
            if len(newest) == limit:
                break
        return list(newest.values())


def verified_delivery(runtime):
    """Authenticate the final delivery shared by ordinary and production runs."""
    run = runtime.path
    state = read_json(run / "state.json")
    if (not isinstance(state, dict) or state.get("status") not in ("completed", "needs_attention")
            or runtime.state.get("status") != state["status"] or runtime.recipe.get("repair_inputs")):
        raise ValueError("lead_learning_requires_final_delivery")
    manifest = verify_artifacts(run)
    recipe_hash = digest(runtime.recipe)
    if (not delivery_manifest_matches(state, manifest)
            or (state.get("production") or {}).get("partial_export")
            or any(identity != run.name for identity in (state.get("id"), runtime.state.get("id"), manifest.get("run_id")))
            or any(record.get("recipe_hash") != recipe_hash for record in (state, runtime.state, manifest))
            or digest(read_json(run / "recipe.json")) != recipe_hash
            or any(f"{target}.records.json" not in manifest["sha256"] for target in runtime.recipe["targets"])):
        raise ValueError("lead_delivery_integrity_error")
    return manifest


def _observations(target, row):
    # The guided history contains both the initial and final verdict, including
    # for multiturn. Their aliases elsewhere in the row are not new decisions.
    audit = row.get("guided_review")
    receipt = row.get("review_repair") or {}
    if audit:
        if audit.get("target") != target or receipt.get("guided_sha256") != digest(audit):
            raise ValueError("lead_review_integrity_error")
        for attempt in audit["attempts"]:
            yield attempt["observation"]
    elif target == "sft" and (archive := row.get("reviewed_first_draft")):
        lineage = row.get("native_sft_review_evolution") or {}
        if lineage.get("archive_sha256") != digest(archive):
            raise ValueError("lead_review_integrity_error")
        yield archive["observation"]
    elif observation := row.get("review_observation"):
        if receipt.get("observation_sha256") != digest(observation):
            raise ValueError("lead_review_integrity_error")
        yield observation


def committed_proposals(runtime):
    """Collect explicit suggestions only, bounded per route across all target files."""
    manifest = verified_delivery(runtime)
    proposals = {}
    for target in runtime.recipe["targets"]:
        if target not in ("sft", "multiturn"):
            continue
        for row in iter_json_records(runtime.path / "artifacts" / f"{target}.records.json"):
            contract = row.get("qa_contract") or {}
            route = contract.get("learning_goal")
            if route not in ROUTES or route != effective_learning_goal(runtime.recipe, contract):
                continue
            selected = proposals.setdefault(route, {})
            if len(selected) == MAX_ITEMS_PER_ROUTE:
                continue
            for observation in _observations(target, row):
                proposal = observation.get("memory_proposal") or {}
                if (observation.get("status") != "observed" or proposal.get("status") != "proposed"
                        or (observation.get("production_lead") or {}).get("role") != "production_reviewer"):
                    continue
                receipt = (target, row.get("id"), digest(observation))
                for item in validate_proposed_memory_items(proposal.get("memory_items")):
                    if len(selected) == MAX_ITEMS_PER_ROUTE:
                        break
                    # The first line numbers items within one review, not across reviews.
                    selected.setdefault(item.partition("\n")[2], (receipt, item))
    for route, selected in proposals.items():
        if selected:
            receipts, items = zip(*selected.values())
            source = digest({"run_id": manifest["run_id"], "recipe_hash": manifest["recipe_hash"],
                             "route": route, "receipts": list(dict.fromkeys(receipts))})
            yield route, source, list(items)
