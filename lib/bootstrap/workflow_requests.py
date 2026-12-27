"""Compose workflow checkpointed requests without changing legacy injection hooks."""
from lib.contexts.workflows.application.request_node_model import RequestNodeModel
from lib.contexts.workflows.infrastructure.model_request_adapter import CheckpointedModelRequest


def workflow_request_adapter(runtime, hooks=None) -> CheckpointedModelRequest:
    """Bind checkpoint storage and legacy runtime hooks to one node request port."""
    if hooks is None:
        from lib.infrastructure.training_workflow import model_request_dependencies

        hooks = model_request_dependencies()
    return CheckpointedModelRequest(runtime, hooks)


def workflow_model_request(runtime, hooks=None) -> RequestNodeModel:
    """Build a resumable node request; provider retry is a separate model use case."""
    return RequestNodeModel(workflow_request_adapter(runtime, hooks))
