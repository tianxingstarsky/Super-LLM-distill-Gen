"""Exclusive run lifecycle without a filesystem, framework or model dependency."""
from __future__ import annotations

from .execution_ports import RunSessionPort
from .generate_batch import GenerateDatasetBatch
from ..domain.execution import WorkflowCancelled


class ExecuteWorkflowRun:
    def __init__(self, session: RunSessionPort, batch: GenerateDatasetBatch, *, after_delivery=None):
        self._session = session
        self._batch = batch
        self._after_delivery = after_delivery

    def execute(self, *, resume: bool = False) -> dict:
        with self._session.exclusive():
            status = self._session.reload_status()
            if status in {"completed", "needs_attention"}:
                self._session.verify_existing_delivery()
                return self._session.result()
            self._session.start_attempt(resume=resume)
            try:
                self._session.verify_pinned_inputs()
                route = self._session.route()
                if route == "repair":
                    return self._session.run_repair()
                if route == "production":
                    result = self._session.run_production()
                else:
                    self._session.complete(self._batch.execute())
                    result = self._session.result()
            except WorkflowCancelled:
                self._session.record_cancellation()
            except Exception as error:
                # Adapters classify and redact provider errors before storage.
                self._session.record_failure(error)
            else:
                if self._after_delivery:
                    self._after_delivery()
                return result
            return self._session.result()
