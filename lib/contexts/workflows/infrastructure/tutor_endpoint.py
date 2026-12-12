"""Local tutor completion limits are ceilings, not a reservation that displaces examples."""
import json
from pathlib import Path

from .guided_llama import GuidedChatEndpoint, MIN_OUTPUT


DEFAULT_TUTOR_OUTPUT = 250_000


class TutorEndpoint(GuidedChatEndpoint):
    def configure_output(self, directory, requested=None):
        """Use the live slot's capabilities for new runs and preserve frozen requests on resume."""
        frozen = Path(directory) / "manifest.json"
        previous = json.loads(frozen.read_bytes())["max_tokens"] if frozen.is_file() else None
        if previous is not None and requested is not None and previous != requested:
            raise ValueError("Cannot change max_tokens in a frozen dialogue batch")
        meta = self.served_metadata.get("meta") or {}
        advertised = (meta.get("llamaswap") or {}).get("max_output_tokens")
        limit = self.context - 1
        if type(advertised) is int and advertised > 0:
            limit = min(limit, advertised)
        output = previous if previous is not None else requested
        if output is None:
            output = min(DEFAULT_TUTOR_OUTPUT, limit)
        if type(output) is not int or not MIN_OUTPUT <= output <= limit:
            raise ValueError(f"Local tutor max_tokens must be between {MIN_OUTPUT} and {limit}")
        self.cap = output

    def request(self, body):
        return self._generate("/v1/chat/completions", body)
