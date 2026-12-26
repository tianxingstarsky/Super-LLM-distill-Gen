"""Published pure domain contracts for neighboring contexts."""
from lib.contexts.datasets.domain.visual_latex import restore_column_spec, visual_latex_issues, visual_latex_prompt
from lib.contexts.datasets.domain.visual_readability import visual_readability
from lib.contexts.datasets.domain.delivery import delivery_manifest_matches, has_deliverable_results
from lib.contexts.datasets.domain.training_images import unsupported_visual_derivative
from lib.contexts.datasets.domain.portable_records import for_training as for_training
from lib.contexts.datasets.domain.training_projection import (
    admitted_questions, formal_answer_record, paired_training_records, preferred_training_record,
)
from lib.contexts.datasets.domain.control_text_projection import (
    mark_training_control_text, without_control_text_metadata, with_source_control_text,
)
from lib.contexts.datasets.domain.reasoning_import import adapt_reasoning_record
from lib.contexts.datasets.domain.reasoning_repetition import assistant_target_repetition, repeated_reasoning_lines
from lib.contexts.datasets.domain.training_control import (
    TRAINING_CONTROL_SCHEMA, TRAINING_EFFORTS, ReasoningLengthBands, training_control_effort,
    validate_training_effort, with_training_control,
)
from lib.contexts.datasets.domain.assets import (
    Asset, AssetInventory, DIRECT_DOWNLOAD_LIMIT_BYTES, TRAINING_CATEGORIES, generation_source_mode,
)

from .domain.control_text import (
    default_control_text_config, validate_control_text_config, preview_control_text,
)
