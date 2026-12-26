"""Compose dataset use cases without constructing a generation engine."""
from pathlib import Path

from lib.contexts.datasets.api import DatasetApplication
from lib.contexts.datasets.infrastructure.driver import FilesystemDatasetDriver
from lib.contexts.datasets.infrastructure.paired_answer_files import write_paired_answer_files
from lib.contexts.datasets.infrastructure.training_images import publish_training_images, verify_training_images
from lib.contexts.datasets.infrastructure.portable_archive import open_training_bundle as open_training_bundle


def dataset_application(root: Path, output: Path) -> DatasetApplication:
    return DatasetApplication(FilesystemDatasetDriver(root, output))


def qwen35_training_encoder(tokenizer, *, max_length=None, effort_mapping=None,
                            reasoning_reference_text="思考已开启", source_control_profile=None,
                            verbosity_reference_text=None, control_text_config=None):
    """Compose optional training preprocessing without loading model weights."""
    from lib.contexts.datasets.infrastructure.qwen35_training import Qwen35TrainingEncoder

    return Qwen35TrainingEncoder(tokenizer, max_length=max_length, effort_mapping=effort_mapping,
                                 reasoning_reference_text=reasoning_reference_text,
                                 source_control_profile=source_control_profile,
                                 verbosity_reference_text=verbosity_reference_text,
                                 control_text_config=control_text_config)
