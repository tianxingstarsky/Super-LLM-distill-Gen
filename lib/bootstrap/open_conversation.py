"""Connect the open-conversation author to the existing local server and queue."""
from pathlib import Path
from urllib.parse import urlsplit

from lib.contexts.workflows.application.open_conversation import ExpandOpenConversations
from lib.contexts.workflows.application.answer_open_conversations import AnswerOpenConversations
from lib.contexts.workflows.application.guide_open_conversation import NATIVE_OPEN_VERSION
from lib.contexts.workflows.infrastructure.open_conversation import (
    LocalConversationModel, publish_conversations,
)
from lib.contexts.workflows.infrastructure.tutor_endpoint import TutorEndpoint
from .guided_answers import _native_slot_pool


def expand_conversations(*, source, output, cache, url, model, variants, per_answer,
                         offline=False, exclude_path=None, facts_path=None, batch_size=1, guided_rounds=2,
                         guided_version=NATIVE_OPEN_VERSION):
    client = None
    if variants or facts_path:
        if not model or urlsplit(url).hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Set a model ID and a local loopback server")
        endpoint = TutorEndpoint(url, model, None, 32768, local=True, context=90000,
                                 thinking=bool(facts_path and guided_rounds is not None),
                                 pool=None if offline else _native_slot_pool(Path.cwd(), url, slots=1))
        if not offline:
            endpoint.validate()
        client = LocalConversationModel(endpoint, cache, offline=offline)
    if facts_path:
        facts = Path(facts_path).read_text(encoding="utf-8-sig")
        expand = AnswerOpenConversations(client, facts=facts, batch_size=batch_size, per_answer=per_answer,
                                         guided_rounds=guided_rounds, guided_version=guided_version)
    else:
        expand = ExpandOpenConversations(client, variants=variants, per_answer=per_answer)
    return publish_conversations(expand, source, output, exclude_path=exclude_path, fresh=bool(facts_path))
