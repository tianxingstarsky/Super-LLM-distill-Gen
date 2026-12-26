"""Compose request policies with clients; construction performs no request."""
from lib.contexts.models.infrastructure.retry import TenacityRetry
from lib.contexts.models.application.execute_request import ExecuteModelRequest
from lib.contexts.models.application.request_json import RequestJSONResponse
from lib.contexts.models.application.execute_tool_turn import ExecuteToolTurn
from lib.contexts.models.infrastructure.request_adapter import SDKModelRequestAdapter, ClientJSONResponseAdapter
from lib.contexts.models.infrastructure.tool_request_adapter import SDKToolRequestAdapter


def engine_progress(root, pin):
    """Resolve the local telemetry adapter only when monitoring a request."""
    from lib.contexts.models.infrastructure.request_runtime import local_strata_progress
    return local_strata_progress(root, pin)


def model_request(client) -> ExecuteModelRequest:
    """Build text-request admission, retry and settlement for an existing client."""
    return ExecuteModelRequest(SDKModelRequestAdapter(client), retry=TenacityRetry())


def json_response_request(client) -> RequestJSONResponse:
    """Build structured-response completion; do not run the request during assembly."""
    return RequestJSONResponse(ClientJSONResponseAdapter(client), retry=TenacityRetry())


def tool_turn_request(client) -> ExecuteToolTurn:
    """Build provider tool-decision requests; the caller owns tool execution."""
    return ExecuteToolTurn(SDKToolRequestAdapter(client), retry=TenacityRetry())
