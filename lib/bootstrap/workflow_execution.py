"""Wire execution policy to the existing checkpointed generation runtime."""
from lib.contexts.workflows.application.execute_run import ExecuteWorkflowRun
from lib.contexts.workflows.application.generate_batch import GenerateDatasetBatch
from lib.contexts.workflows.infrastructure.execution_runtime import (
    CheckpointedBatchRuntime, FilesystemRunSession,
)
from lib.contexts.workflows.application.production_lead import LeadProduction
from lib.contexts.workflows.infrastructure.production_lead import CheckpointedLeadReviews, freeze_run_options


def production_lead(runtime):
    if runtime.recipe.get("production_lead"):
        from lib.contexts.models.infrastructure.tool_transport import tool_context_input_bytes
        return LeadProduction(runtime.recipe, CheckpointedLeadReviews(runtime, tool_context_input_bytes))


def workflow_execution(runtime) -> ExecuteWorkflowRun:
    """Build run execution with exclusive-session and frozen-recipe verification."""
    from lib.infrastructure.training_workflow import SUPPORTED_RECIPE_VERSIONS

    return ExecuteWorkflowRun(
        FilesystemRunSession(runtime, supported_recipe_versions=SUPPORTED_RECIPE_VERSIONS),
        GenerateDatasetBatch(CheckpointedBatchRuntime(runtime)),
    )
