"""Build automatic review, bounded repair and preference checks for a run.

Factories return use cases; calling a factory does not score or repair a
candidate. Each use case keeps the runtime's frozen recipe and checkpoints.
"""
from lib.contexts.review.api import ReviewCandidate
from lib.contexts.review.infrastructure.automatic_adapter import CheckpointedReviewAdapter


def automatic_review(runtime):
    """Build a candidate reviewer with shared review across preference views."""
    from lib.contexts.review.api import ReviewPreferenceView
    candidate_reviewer = ReviewCandidate(CheckpointedReviewAdapter(runtime), runtime.recipe)
    return ReviewPreferenceView(candidate_reviewer, runtime.recipe)


def review_collections(runtime):
    """Build streaming collection review with CoT/SFT lineage alignment."""
    from lib.contexts.review.api import ReviewGeneratedCollections
    from lib.contexts.review.infrastructure.automatic_adapter import StreamingReviewCollectionsAdapter
    return ReviewGeneratedCollections(StreamingReviewCollectionsAdapter(runtime), runtime.recipe)


def repair_branch(runtime):
    """Build explicit rework; execution authenticates all selected parent versions."""
    from lib.contexts.review.api import ExecuteRepairBranch
    from lib.contexts.review.infrastructure.automatic_adapter import AuthenticatedRepairAdapter
    from lib.contexts.workflows.infrastructure.visual_sources import copy_visual_repair_sources
    return ExecuteRepairBranch(AuthenticatedRepairAdapter(runtime, copy_images=copy_visual_repair_sources), runtime.recipe)


def claim_windows(runtime, **options):
    """Build bounded claim review using the supplied request-adapter options."""
    from lib.contexts.review.api import ReviewClaimWindows
    from lib.contexts.review.infrastructure.claim_window_adapter import CheckpointedClaimWindowAdapter
    return ReviewClaimWindows(CheckpointedClaimWindowAdapter(runtime, **options))


def consolidated_review(runtime, **options):
    """Review each full prefix once, with at most one focused clarification."""
    from lib.contexts.review.api import ReviewConsolidatedClaims
    from lib.contexts.review.infrastructure.consolidated_adapter import CheckpointedConsolidatedReviewAdapter
    return ReviewConsolidatedClaims(CheckpointedConsolidatedReviewAdapter(runtime, **options))


def training_format_lineage(runtime):
    """Build format-view authorization, not another content quality review."""
    from lib.contexts.review.api import AuthorizeTrainingFormatView
    from lib.contexts.review.infrastructure.format_lineage import SealedFormatLineageAdapter
    return AuthorizeTrainingFormatView(SealedFormatLineageAdapter(runtime))


def preference_assessment(runtime):
    """Build response-quality and chosen/rejected contrast assessment."""
    from lib.contexts.review.api import AssessPreferencePair
    from lib.contexts.review.infrastructure.preference_assessment import CheckpointedPreferenceAssessmentAdapter
    return AssessPreferencePair(CheckpointedPreferenceAssessmentAdapter(runtime), runtime.recipe)


def checkpoint_review_input(output, parent_run_id, target, candidate_id):
    """Select a stopped run's exact candidate for a new review-only recipe."""
    from lib.contexts.review.infrastructure.checkpoint_parent import checkpoint_review_input as select
    return select(output, parent_run_id, target, candidate_id)


def reviewed_checkpoint_input(output, parent_run_id, target, candidate_id):
    """Select a completed review stage without making another review call."""
    from lib.contexts.review.infrastructure.checkpoint_parent import reviewed_checkpoint_input as select
    return select(output, parent_run_id, target, candidate_id)
