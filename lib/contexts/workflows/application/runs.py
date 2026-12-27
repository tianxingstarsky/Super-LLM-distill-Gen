"""Training-workflow use cases. Depends only on the inward-facing driver port."""
from __future__ import annotations

from typing import Any

from lib.contexts.workflows.application.ports import WorkflowRunPort
from lib.contexts.workflows.domain.targets import TARGETS
from lib.contexts.workflows.domain.creation import validate_creation, validate_generation_review
from lib.domain.web_research import validate_web_research
from lib.domain.workflow_generation import validate_node_generation
from lib.domain.reasoning_trim import validate_reasoning_trim
from lib.domain.workflow_node_prompts import validate_node_prompts
from lib.domain.workflow_package_review import validate_package_review
from lib.domain.workflow_qa_director import validate_qa_director
from lib.contexts.workflows.domain.production import validate_production
from lib.contexts.workflows.domain.production_goal import requested_goal
from lib.domain.cpt_processing import validate_cpt_processing
from lib.domain.agent_experience import validate_agent_experience


class WorkflowRunApplication:
    """Creation, execution, recovery and live run inspection."""

    def __init__(self, driver: WorkflowRunPort):
        self._driver = driver

    def create_run(self, **recipe: Any) -> str:
        if recipe.get("document_branch") is not None:
            from .document_branches import knowledge_sft_options
            recipe.update(knowledge_sft_options(
                node_generation=recipe.get("node_generation"), qa_director=recipe.get("qa_director"),
                review_repair=recipe.get("review_repair")))
            recipe.setdefault("conversation_turns", 3)
        fields = {key: recipe[key] for key in (
            "targets", "max_units", "chunk_chars", "tasks", "sample_count", "concurrency",
            "batch_size", "node_models", "conversation_turns", "brief",
            "agent_replay_mode", "agent_trajectory_optimization", "evaluation_sources", "web_research", "sources",
            "node_generation", "reasoning_trim", "node_prompts", "node_control_text_configs", "package_review", "qa_director", "production",
            "cpt_processing", "review_repair", "repair_inputs", "agent_experience", "reasoning_required", "preference_design") if key in recipe}
        targets, node_models = validate_creation(**fields)
        validate_generation_review(targets, recipe.get("review_repair"), recipe.get("repair_inputs"))
        # Preserve omission for goal creation. A deliberately disabled director
        # must stay distinguishable from the CLI's absent configuration file.
        director = recipe.get("qa_director")
        if director is not None or not requested_goal(recipe.get("brief")):
            director = validate_qa_director(director)
        research = validate_web_research(recipe.get("web_research"), brief=recipe.get("brief", ""),
                                         sources=recipe.get("sources", ()), targets=targets)
        return self._driver.create(**{**recipe, "targets": targets, "node_models": node_models,
                                      "web_research": research,
                                      "node_generation": validate_node_generation(recipe.get("node_generation")),
                                      "node_prompts": validate_node_prompts(recipe.get("node_prompts"),
                                          agent_trajectory_optimization=recipe.get("agent_trajectory_optimization", False)),
                                      "agent_experience": validate_agent_experience(recipe.get("agent_experience")),
                                      "package_review": validate_package_review(recipe.get("package_review")),
                                      "qa_director": director,
                                      "production": validate_production(recipe.get("production"), targets),
                                      "reasoning_trim": validate_reasoning_trim(recipe.get("reasoning_trim")),
                                      **({"cpt_processing": validate_cpt_processing(recipe["cpt_processing"])}
                                         if "cpt_processing" in recipe else {})})

    def recover_reviews(self, run_id: str) -> str:
        """Resume failed reviewer submissions using the sealed author's checkpoints."""
        return self._driver.recover_reviews(run_id)

    def default_sft_output_style(self) -> str:
        """Suggest the current preference when configuring a new SFT run."""
        return self._driver.default_sft_output_style()

    def reanswer_sft(self, parent_run_id: str, *, candidate_ids: list[str], agent_experience=None,
                     task_instructions: dict[str, str] | None = None) -> str:
        """Queue new answers for sealed questions; the director is not re-run."""
        return self._driver.reanswer_sft(parent_run_id, candidate_ids=candidate_ids,
            agent_experience=agent_experience,
            **({"task_instructions": task_instructions} if task_instructions is not None else {}))

    def agent_replay_capabilities(self) -> dict:
        return self._driver.agent_replay_capabilities()

    def web_research_capabilities(self) -> dict:
        return self._driver.web_research_capabilities()

    def save_web_research_connection(self, api_key: str) -> dict:
        """Save only the local connection, without starting a probe or a run."""
        return self._driver.save_web_research_connection(api_key)

    def check_web_research_connection(self) -> str:
        """Check the optional public search provider without starting a run."""
        return self._driver.check_web_research_connection()

    def web_research_results(self, run_id: str) -> dict | None:
        """Return checked public planning leads for this workspace's run."""
        return self._driver.web_research_results(run_id)

    def check_agent_sandbox(self) -> dict:
        return self._driver.check_agent_sandbox()

    def execute(self, run_id: str) -> dict:
        return self._driver.execute(run_id)

    def resume(self, run_id: str) -> dict:
        return self._driver.resume(run_id)

    def list_runs(self) -> list[dict]:
        return self._driver.list_runs()

    def task_runs(self) -> list[dict]:
        return self._driver.task_runs()

    def state(self, run_id: str) -> dict:
        return self._driver.state(run_id)

    def visual_source(self, run_id: str, reference: str) -> bytes:
        """Read a verified image referenced by a saved candidate of this run."""
        return self._driver.visual_source(run_id, reference)

    def conversation(self, run_id: str, *, limit: int = 40, before: str | None = None,
                     item_id: str | None = None, overview: bool = False) -> dict:
        """Read the activity timeline or the ordered conversation in a candidate."""
        return self._driver.conversation(run_id, limit=min(max(1, int(limit)), 80),
                                         before=before, item_id=item_id, overview=overview)

    def discussion(self, run_id: str, *, limit: int = 80) -> list[dict]:
        return self._driver.discussion(run_id, limit=limit)

    def activity(self, run_id: str) -> list[dict]:
        return self._driver.activity(run_id)

    def observe_operation(self, run_id: str, action: str, actor: str, parent_actor: str = ""):
        """Report the control operation independently of the run's production status."""
        return self._driver.observe_operation(run_id, action, actor, parent_actor)

    def advise(self, run_id: str, *, request_id: str, speaker: str, text: str,
               reply_to: str = "", unit_id: str = "", actor: str = "", parent_actor: str = "") -> dict:
        """Keep supervision out of learner messages and delivery decisions."""
        return self._driver.advise(run_id, request_id=request_id, speaker=speaker, text=text,
                                   reply_to=reply_to, unit_id=unit_id, actor=actor, parent_actor=parent_actor)

    def read_streams(self, run_id: str, *, stage: str | None = None) -> list[dict]:
        """Return durable, bounded live previews, separate from training samples."""
        return self._driver.read_streams(run_id, **({"stage": stage} if stage is not None else {}))

    def read_stream_delta(self, run_id: str, request_id: str, *, offset: int = 0,
                          limit_bytes: int = 65536, stage: str | None = None) -> dict:
        """Read only a selected request's next bounded batch of original deltas."""
        return self._driver.read_stream_delta(run_id, request_id, offset=offset,
                                              limit_bytes=limit_bytes, stage=stage)

    def engine_progress(self, run_id: str, stage: str, role: str) -> dict | None:
        return self._driver.engine_progress(run_id, stage, role)

    def recipe(self, run_id: str) -> dict:
        return self._driver.recipe(run_id)

    def is_active(self, run_id: str) -> bool:
        return self._driver.is_active(run_id)

    def cancel(self, run_id: str) -> None:
        self._driver.cancel(run_id)

    def live_artifacts(self, run_id: str, *, stage: str | None = None, limit: int = 3) -> dict:
        """Preview completed node rows during generation, separate from releases."""
        return self._driver.live_artifacts(run_id, stage=stage, limit=max(0, min(int(limit), 20)))

    def quarantined_inputs(self, run_id: str, limit: int = 100) -> list[dict]:
        return self._driver.quarantined_inputs(run_id, max(0, min(int(limit), 100)))

    def source_files(self, workspace_id: str, suffixes: frozenset[str], limit: int = 500) -> list[dict]:
        return self._driver.source_files(workspace_id, suffixes, max(0, min(int(limit), 5000)))
