"""Bounded form values eligible for local creation-draft storage."""
from copy import deepcopy
import hashlib
from math import isfinite
import re
from lib.domain.workflow_scale import MAX_CONCURRENCY, MAX_BATCH_SIZE
from lib.domain.workflow_scale import NODE_ROLES, validate_node_models
from lib.domain.workflow_targets import TARGETS
from lib.domain.workflow_production import MAX_PRODUCTION_GOAL, validate_production
from lib.domain.workflow_generation import GENERATION_STYLES, REASONING_LANGUAGES, MAX_GENERATION_INSTRUCTION_CHARS
from lib.domain.reasoning_depth import REASONING_DEPTHS
from lib.domain.reasoning_trim import TRIM_TEMPLATE_NAMES, MAX_TRIM_INSTRUCTION_CHARS, MAX_TRIM_PROMPT_CHARS
from lib.domain.workflow_node_prompts import NODE_PROMPT_IDS, MAX_NODE_PROMPT_CHARS
from lib.domain.workflow_package_review import MAX_PACKAGE_REVIEW_SAMPLES, MIN_PACKAGE_REVIEW_PERCENT
from lib.domain.human_augmentation import MAX_HUMAN_SEEDS, MAX_HUMAN_DESIGN_CHARS
from lib.domain.workflow_quality import SECRET, canonical
from lib.domain.agent_experience import default_experience_text


class CreationDraftConflict(ValueError):
    """The persisted field changed after the caller began editing it."""


NUMBER_FIELDS = {
    'workflow-conversation-reasoning-version': (1, 3),
    'workflow-document-seed': (0, 2**31 - 1),
    'workflow-generation-review-percent': (1, 100),
    'workflow-cot-checklist-version': (1, 7),
    'workflow-sft-checklist-version': (7, 7),
    'workflow-multiturn-checklist-version': (7, 7),
    'workflow-cot-evidence-policy': (0, 2),
    'workflow-count': (1, MAX_PRODUCTION_GOAL), 'workflow-max-units': (1, MAX_PRODUCTION_GOAL),
    'workflow-turns': (1, 10), 'workflow-concurrency': (1, MAX_CONCURRENCY),
    'workflow-batch-size': (1, MAX_BATCH_SIZE), 'workflow-chunk-chars': (200, 20000),
    'workflow-web-research-count': (1, 5),
    'workflow-knowledge-limit': (1, 50),
    'workflow-package-review-limit': (1, MAX_PACKAGE_REVIEW_SAMPLES),
    'workflow-director-batch': (1, 50), 'workflow-director-history': (0, 20),
    'workflow-director-weight': (0, 100),
    'workflow-director-goal-mix-version': (0, 1),
    'workflow-review-repair-rounds': (0, 5),
    'workflow-review-repair-guided-rounds': (0, 10),
    'workflow-review-repair-threshold': (0, 100),
    'workflow-preference-negative-chars': (20, 1000),
}
DECIMAL_FIELDS = {'workflow-package-review-percent': (MIN_PACKAGE_REVIEW_PERCENT, 100),
                  'workflow-preference-negative-ratio': (5, 50),
                  'workflow-director-reading-probability': (0, 100),
                  'workflow-director-scene-probability': (0, 100),
                  'workflow-package-review-escalation': (0, 100),
                  'workflow-production-budget': (0, 1_000_000_000)}
TEXT_FIELDS = {'workflow-name': 100, 'workflow-open-brief': 20000, 'workflow-math-theme': 20000,
               'workflow-open-facts': 20000,
               'workflow-document-branch': 64,
               'workflow-docling-artifacts': 4096, 'workflow-docling-ocr-models': 4096,
               'workflow-docling-languages': 120, 'workflow-docling-runtime': 4096,
               'workflow-docling-inline-runtime': 4096,
               'workflow-source-brief': 20000, 'workflow-preset': 128, 'workflow-source-mode': 128,
               'workflow-web-research-query': 160, 'workflow-web-research-more': 700,
               'workflow-knowledge-query': 2000,
               'workflow-generation-instruction': MAX_GENERATION_INSTRUCTION_CHARS,
               'workflow-trim-instruction': MAX_TRIM_INSTRUCTION_CHARS,
               'workflow-trim-prompt': MAX_TRIM_PROMPT_CHARS,
               'workflow-director-question-rules': 12000,
               'workflow-director-answer-rules': 12000,
               'workflow-director-scene-entries': 12000,
               'workflow-human-question-requirements': 6000,
               'workflow-human-answer-requirements': 6000,
               'workflow-node-prompt': MAX_NODE_PROMPT_CHARS,
               'workflow-cot-checklist-text': 32000,
               'workflow-sft-checklist-text': 32000,
               'workflow-multiturn-checklist-text': 32000,
               'workflow-agent-experience-text': 32768}
ENUM_FIELDS = {'workflow-sft-output-style': frozenset({'separated', 'drop'}),
               'workflow-conversation-format': frozenset({'标准 JSON / JSONL', 'DSH 会话库'}),
               'workflow-conversation-reasoning': frozenset({'preserve', 'fill_missing', 'exclude'}),
               'workflow-generation-review-mode': frozenset({'sampled', 'strict'}),
               'workflow-cot-style-admission': frozenset({'strict', 'advisory'}),
               'workflow-knowledge-provider': frozenset({'local', 'qdrant'}),
               'workflow-generation-style': frozenset(GENERATION_STYLES),
               'workflow-generation-reasoning-language': frozenset(REASONING_LANGUAGES),
               'workflow-generation-reasoning-depth': frozenset({'auto', *REASONING_DEPTHS}),
                'workflow-generation-answer-mode': frozenset({'joint', 'native_joint', 'native_prefill', 'draft_then_finalize', 'faithful_restyle'}),
               'workflow-trim-template': frozenset(TRIM_TEMPLATE_NAMES),
               'workflow-package-review-mode': frozenset({'sample', 'all'}),
               'workflow-review-repair-document': frozenset({'single', 'independent'}),
               'workflow-review-repair-mode': frozenset({'auto', 'human'})}
ENUM_FIELDS.update({'workflow-document-parse-mode': frozenset({'native', 'model', 'vision', 'docling'}),
                    'workflow-preference-mode': frozenset({'off_topic_short', 'opposite_short', 'associative_drift_short'}),
                    'workflow-cpt-processing-mode': frozenset({'native', 'model'}),
                    'workflow-cpt-review-mode': frozenset({'text', 'vision'}),
                    'workflow-agent-mode': frozenset({'local', 'isolated'}),
                    'workflow-production-policy': frozenset({'quality_first', 'bounded_replenishment'}),
                    'workflow-creation-mode': frozenset({'自动生成', '人工问答增强', '人工制作图文'}),
                    'workflow-director-mode': frozenset({'adaptive', 'balanced'}),
                    'workflow-director-learning-goal': frozenset({'knowledge_application', 'document_reading', 'mixed'}),
                    'workflow-director-context-mode': frozenset({'persistent', 'batch'}),
                    'workflow-director-tools-mode': frozenset({'auto', 'disabled'})})
BOOLEAN_FIELDS = {'workflow-generation-enabled', 'workflow-reading-session', 'workflow-trim-enabled',
                  'workflow-review-repair-guided',
                  'workflow-review-repair-document-tools',
                  'workflow-review-repair-codex-cli',
                  'workflow-review-repair-qwen4-repetition',
                  'workflow-agent-trajectory-optimization',
                  'workflow-cot-checklist-enabled',
                  'workflow-sft-checklist-enabled', 'workflow-multiturn-checklist-enabled',
                  'workflow-preference-reuse-failures', 'workflow-preference-reviewed-only',
                  'workflow-docling-ocr', 'workflow-docling-formula', 'workflow-docling-assist', 'workflow-docling-page-review',
                  'workflow-package-review-enabled', 'workflow-director-enabled', 'workflow-director-recitation',
                  'workflow-director-scene-lexicon',
                  'workflow-dialogue-style-contexts', 'workflow-native-answer-examples', 'workflow-knowledge-edit',
                  'workflow-human-enabled',
                  'workflow-production-enabled', 'workflow-agent-experience-enabled'}
NODE_GENERATION_FIELDS = {'workflow-generation-enabled', 'workflow-reading-session', 'workflow-generation-style',
                          'workflow-generation-review-mode', 'workflow-generation-review-percent',
                          'workflow-generation-instruction', 'workflow-generation-answer-mode',
                          'workflow-generation-reasoning-language', 'workflow-generation-reasoning-depth'}
HUMAN_FIELDS = {'workflow-human-enabled', 'workflow-human-seeds',
                'workflow-human-question-requirements', 'workflow-human-answer-requirements'}
NATIVE_CHECKLIST_FIELDS = {f'workflow-{node}-checklist-{field}'
                          for node in ('sft', 'multiturn')
                          for field in ('enabled', 'text', 'version')}
_MODEL_INITIALIZATION_MARKERS = frozenset(
    node + ':' + role for node, roles in NODE_ROLES.items() for role in roles)
_HUMAN_SEED_LIMITS = {'question': 12_000, 'answer': 12_000,
                      'question_requirements': 6000, 'answer_requirements': 6000}


def _human_text(value, limit):
    # Drafts retain incomplete edits, including blank questions and answers.
    # Credentials and broken text cannot enter automatic or named snapshots.
    return (isinstance(value, str) and len(value) <= limit and '\x00' not in value
            and '\ufffd' not in value and not SECRET.search(value))


def _human_seeds(value):
    if not isinstance(value, list) or len(value) > MAX_HUMAN_SEEDS:
        return False
    for supplied in value:
        if (not isinstance(supplied, dict) or not {'question', 'answer'} <= set(supplied)
                or set(supplied) - {*_HUMAN_SEED_LIMITS, 'id'}):
            return False
        if any(not _human_text(supplied.get(field, ''), limit)
               for field, limit in _HUMAN_SEED_LIMITS.items()):
            return False
        if 'id' in supplied:
            normalized = {field: supplied.get(field, '').strip() for field in _HUMAN_SEED_LIMITS}
            identity = hashlib.sha256(canonical(normalized).encode('utf-8')).hexdigest()
            if supplied['id'] != identity:
                return False
    return True


# A single workbench retains its node settings across several source types.
# Model bindings and the serialized document have independent size limits.
MAX_DRAFT_FIELDS = 512


def validate_creation_draft(values):
    if not isinstance(values, dict) or len(values) > MAX_DRAFT_FIELDS:
        raise ValueError('invalid_creation_draft')
    scopes = set()
    for key, value in values.items():
        if not isinstance(key, str) or ':' not in key or len(key) > 512:
            raise ValueError('invalid_creation_draft')
        parts = key.split(':')
        field = parts[0]
        model_initialized = (field == 'workflow-node-bindings' and len(parts) == 3
                             and parts[2] == 'initialized')
        if (not re.fullmatch(r'[A-Za-z0-9_-]{1,48}', parts[1])
                or any(ord(character) < 32 for character in key)):
            raise ValueError('invalid_creation_draft')
        scopes.add(parts[1])
        if len(scopes) > 1:
            raise ValueError('invalid_creation_draft')
        if field in {'workflow-node-bindings', 'workflow-node-model-confirmations', 'workflow-document-parse-mode', 'workflow-agent-mode',
                     'workflow-conversation-reasoning', 'workflow-conversation-reasoning-version', 'workflow-conversation-format',
                     'workflow-conversation-imports',
                     'workflow-cpt-processing-mode', 'workflow-cpt-review-mode', 'workflow-creation-mode',
                     'workflow-review-repair-mode', 'workflow-review-repair-rounds', 'workflow-review-repair-threshold',
                     'workflow-review-repair-guided', 'workflow-review-repair-guided-rounds',
                     'workflow-review-repair-document',
                     'workflow-review-repair-document-tools',
                     'workflow-review-repair-codex-cli',
                     'workflow-review-repair-qwen4-repetition',
                     'workflow-director-learning-goal', 'workflow-director-user-languages', 'workflow-director-recitation',
                     'workflow-director-reading-probability', 'workflow-director-goal-mix-version',
                     'workflow-director-scene-lexicon', 'workflow-director-scene-probability', 'workflow-director-scene-entries',
                     *HUMAN_FIELDS, *NATIVE_CHECKLIST_FIELDS} and len(parts) != 2 and not model_initialized:
            raise ValueError('invalid_creation_draft')
        if field in NODE_GENERATION_FIELDS:
            parts = key.split(':')
            if field == 'workflow-reading-session' and (len(parts) != 3 or parts[2] != 'multiturn'):
                raise ValueError('invalid_creation_draft')
            if len(parts) != 3 or not parts[1] or parts[2] not in {'sft', 'cot', 'multiturn'}:
                raise ValueError('invalid_creation_draft')
            if field in {'workflow-generation-review-mode',
                         'workflow-generation-review-percent'} and parts[2] != 'cot':
                raise ValueError('invalid_creation_draft')
            if (field == 'workflow-generation-answer-mode' and parts[2] != 'cot'
                    and value not in ('joint', 'native_joint')):
                raise ValueError('invalid_creation_draft')
        if field == 'workflow-node-prompt':
            parts = key.split(':')
            if (len(parts) != 4 or not parts[1] or parts[2] not in NODE_PROMPT_IDS
                    or parts[3] not in NODE_PROMPT_IDS[parts[2]]):
                raise ValueError('invalid_creation_draft')
        if field in {'workflow-agent-experience-text', 'workflow-agent-experience-enabled', 'workflow-agent-experience-parent'}:
            if len(parts) != 3:
                raise ValueError('invalid_creation_draft')
            try:
                default_experience_text(parts[2])
            except ValueError as error:
                raise ValueError('invalid_creation_draft') from error
        if field == 'workflow-director-weight':
            parts = key.split(':')
            if (len(parts) != 3 or not parts[1] or parts[2] not in
                    {'closed_book', 'grounded', 'partial', 'multi_source', 'distractor'}):
                raise ValueError('invalid_creation_draft')
        valid = False
        if field == 'workflow-agent-experience-parent':
            valid = value is None or isinstance(value, str) and re.fullmatch(r'[0-9a-f]{32}', value) is not None
        elif field in BOOLEAN_FIELDS:
            valid = type(value) is bool
        elif field in NUMBER_FIELDS:
            low, high = NUMBER_FIELDS[field]
            valid = type(value) is int and low <= value <= high
        elif field in DECIMAL_FIELDS:
            low, high = DECIMAL_FIELDS[field]
            valid = type(value) in {int, float} and low <= value <= high and isfinite(value)
        elif field in TEXT_FIELDS:
            valid = (isinstance(value, str) and len(value) <= TEXT_FIELDS[field]
                     and (field != 'workflow-node-prompt' or '\x00' not in value))
            if field in HUMAN_FIELDS:
                valid = _human_text(value, TEXT_FIELDS[field])
            if field in {'workflow-cot-checklist-text', 'workflow-sft-checklist-text',
                         'workflow-multiturn-checklist-text'}:
                valid = _human_text(value, TEXT_FIELDS[field])
            if field == 'workflow-agent-experience-text':
                try:
                    valid = valid and '\x00' not in value and len(value.encode('utf-8')) <= 32768
                except (UnicodeError, AttributeError):
                    valid = False
        elif field in ENUM_FIELDS:
            valid = isinstance(value, str) and value in ENUM_FIELDS[field]
        elif field == 'workflow-targets':
            valid = isinstance(value, list) and len(value) <= len(TARGETS) and all(isinstance(v, str) and v in TARGETS for v in value)
        elif field == 'workflow-sources':
            valid = isinstance(value, list) and len(value) <= 500 and all(isinstance(v, str) and len(v) <= 4096 for v in value)
        elif field == 'workflow-conversation-imports':
            from lib.contexts.workflows.contracts import validate_import_references
            try:
                validate_import_references(value)
                valid = True
            except ValueError:
                valid = False
        elif field == 'workflow-human-seeds':
            valid = _human_seeds(value)
        elif field == 'workflow-director-user-languages':
            valid = (isinstance(value, list) and 1 <= len(value) <= 2
                     and all(isinstance(language, str) and language in {'zh', 'en'} for language in value)
                     and len(set(value)) == len(value))
        elif field == 'workflow-node-bindings':
            # Persist references and limits only. The model validator rejects
            # endpoint URLs, credentials and arbitrary node/role keys.
            if model_initialized:
                # One finite metadata key records deliberately cleared roles.
                # Arbitrary nested binding keys and marker strings remain
                # invalid; accepting this does not relax model references.
                valid = (isinstance(value, list) and len(value) <= len(_MODEL_INITIALIZATION_MARKERS)
                         and all(isinstance(marker, str) and marker in _MODEL_INITIALIZATION_MARKERS
                                 for marker in value) and len(set(value)) == len(value))
            else:
                try:
                    valid = isinstance(value, dict) and validate_node_models(value) == value
                except ValueError:
                    valid = False
        elif field in {'workflow-control-text', 'workflow-control-text-previous'}:
            # Preserve incomplete editor entries. Semantic validation belongs
            # to creation, where enabled mappings become an immutable contract.
            try:
                valid = (len(parts) == 3 and parts[2] in {'sft', 'cot', 'multiturn'}
                         and isinstance(value, dict)
                         and not set(value) - ({'schema', 'enabled', 'rules', 'annotation_tag', 'prefix_char_limit',
                                                'review_suggestions'}
                                               if value.get('schema') == 'shujian.control-text-adaptation/v3'
                                               else {'schema', 'enabled', 'rules'})
                         and value.get('schema') in ('shujian.control-text-adaptation/v1',
                                                    'shujian.control-text-adaptation/v2',
                                                    'shujian.control-text-adaptation/v3')
                         and isinstance(value.get('annotation_tag', ''), str)
                         and type(value.get('prefix_char_limit', 512)) is int
                         and type(value.get('review_suggestions', False)) is bool
                         and type(value.get('enabled')) is bool
                         and isinstance(value.get('rules', []), list)
                         and len(value.get('rules', [])) <= 128
                         and all(isinstance(rule, dict) for rule in value.get('rules', []))
                         and len(canonical(value)) <= 200_000)
            except (TypeError, ValueError):
                valid = False
        elif field == 'workflow-node-model-confirmations':
            valid = (isinstance(value, dict) and not set(value) - set(NODE_ROLES)
                     and all(isinstance(signature, str) and re.fullmatch(r'[0-9a-f]{64}', signature)
                             for signature in value.values()))
        elif field == 'workflow-production-goals':
            valid = (len(parts) == 2 and isinstance(value, dict) and not set(value) - set(TARGETS)
                     and all(type(count) is int and 1 <= count <= MAX_PRODUCTION_GOAL
                             for count in value.values()))
        elif field == 'workflow-production-limits':
            allowed = {'max_attempts', 'max_rounds', 'round_size', 'min_acceptance_rate',
                       'low_acceptance_rounds', 'item_retries'}
            try:
                valid = (len(parts) == 2 and isinstance(value, dict) and not set(value) - allowed
                         and validate_production(value, TARGETS) is not None)
            except ValueError:
                valid = False
        if not valid:
            raise ValueError('invalid_creation_draft')
    if scopes:
        human = {field.removeprefix('workflow-human-').replace('-', '_'): value
                 for key, value in values.items()
                 if (field := key.split(':', 1)[0]) in HUMAN_FIELDS}
        if len(canonical(human)) > MAX_HUMAN_DESIGN_CHARS:
            raise ValueError('invalid_creation_draft')
    return deepcopy(values)
