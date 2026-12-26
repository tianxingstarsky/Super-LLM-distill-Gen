"""Public access to dataset versions, reusable files and training exports.

DatasetApplication reads verified samples, statistics and delivery archives.
AssetCatalogApplication locates reusable sources and existing deliverables.
prepare_trl_export projects training records into the trainer-facing format.
iter_training_examples lazily prepares explicit controlled assistant targets.

These services consume existing artifacts; they do not start generation.
Concrete readers and archive stores are selected in lib.bootstrap.
"""
from .application.service import DatasetApplication
from .application.ports import DatasetPort
from .application.trainer_export import prepare_trl_export
from .application.training_delivery import TRAINING_PLATFORMS as TRAINING_PLATFORMS
from .application.asset_catalog import AssetCatalogApplication
from .application.training_loader import TrainingTurnEncoder, iter_training_examples
from .domain.training_control import with_training_control
from .domain.bailian import BAILIAN_KINDS as BAILIAN_KINDS

from .domain.control_text import (
    default_control_text_config, validate_control_text_config, preview_control_text,
)

__all__ = [
    "DatasetApplication", "DatasetPort", "AssetCatalogApplication", "TRAINING_PLATFORMS", "BAILIAN_KINDS",
    "TrainingTurnEncoder", "iter_training_examples", "prepare_trl_export", "with_training_control",
    "default_control_text_config", "validate_control_text_config", "preview_control_text",
]
