"""Wire execution policy to the existing checkpointed generation runtime."""
from functools import lru_cache

from lib.contexts.workflows.application.execute_run import ExecuteWorkflowRun
from lib.contexts.workflows.application.generate_batch import GenerateDatasetBatch
from lib.contexts.workflows.infrastructure.execution_runtime import (
    CheckpointedBatchRuntime, FilesystemRunSession,
)
from lib.contexts.workflows.application.production_lead import LeadProduction
from lib.contexts.workflows.infrastructure.production_lead import (
    CheckpointedLeadReviews, freeze_run_options as freeze_run_options,
)
from lib.contexts.workflows.infrastructure.reading_library import freeze_reading_library as freeze_reading_library


def production_lead(runtime):
    if runtime.recipe.get("production_lead"):
        from lib.contexts.models.infrastructure.tool_transport import tool_context_input_bytes
        teacher_check = None
        policy = runtime.recipe["production_lead"].get("goal", {}).get("teacher_python")
        if policy:
            from lib.contexts.workflows.application.check_teacher_draft import check_teacher_draft
            from lib.contexts.workflows.infrastructure.dialogue_adapter import CheckpointedDialogueAdapter
            from lib.contexts.workflows.infrastructure.tutor_notebook import make_notebook

            def teacher_check(target, row, evidence=None):
                port = CheckpointedDialogueAdapter(runtime, model_stage=target)

                def apply_edit(edit):
                    from lib.bootstrap.node_generation import native_sft_optimizer
                    optimizer = native_sft_optimizer(runtime, stage=target)
                    return optimizer.apply_teacher_edit(target, row, evidence, edit)

                return check_teacher_draft(port, row, policy, make_notebook, apply_edit=apply_edit)

        @lru_cache(maxsize=1)
        def reasoning_bank():
            from .google_reasoning_bank import google_reasoning_bank_application
            return google_reasoning_bank_application().bank

        port = CheckpointedLeadReviews(runtime, tool_context_input_bytes, reasoning_bank=reasoning_bank)
        return LeadProduction(runtime.recipe, port, teacher_check=teacher_check)


def workflow_execution(runtime) -> ExecuteWorkflowRun:
    """Build run execution with exclusive-session and frozen-recipe verification."""
    from lib.infrastructure.training_workflow import SUPPORTED_RECIPE_VERSIONS
    from .lead_learning import collect_lead_lessons

    return ExecuteWorkflowRun(
        FilesystemRunSession(runtime, supported_recipe_versions=SUPPORTED_RECIPE_VERSIONS),
        GenerateDatasetBatch(CheckpointedBatchRuntime(runtime)),
        after_delivery=lambda: collect_lead_lessons(runtime),
    )
