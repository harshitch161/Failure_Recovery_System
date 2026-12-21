"""Application-side safety rules applied to EVERY diagnosis (LLM or fallback).

The model's own ``requires_human_approval`` can only be tightened here, never relaxed.
"""

from rescueai.ai.schemas import Diagnosis
from rescueai.db.enums import FailureCategory, RecommendedAction

# Recommendations that are low-risk enough to be shown without an approval flag. Even these are
# never executed automatically: a person must still press "retry", and the retry policy applies.
LOW_RISK_ACTIONS = frozenset(
    {RecommendedAction.RETRY, RecommendedAction.RETRY_LATER, RecommendedAction.NO_ACTION}
)
ALWAYS_REVIEW_CATEGORIES = frozenset(
    {FailureCategory.CODE_DEFECT, FailureCategory.UNKNOWN, FailureCategory.CONFIGURATION_ERROR}
)
MIN_CONFIDENCE_WITHOUT_REVIEW = 0.6


def enforce_safety(diagnosis: Diagnosis, *, last_error_retryable: bool | None) -> Diagnosis:
    needs_review = (
        diagnosis.requires_human_approval
        or diagnosis.recommended_action not in LOW_RISK_ACTIONS
        or diagnosis.category in ALWAYS_REVIEW_CATEGORIES
        or diagnosis.confidence < MIN_CONFIDENCE_WITHOUT_REVIEW
        # The deterministic engine said "do not retry" but the diagnosis suggests retrying:
        # that disagreement is exactly what a human should look at.
        or (
            last_error_retryable is False
            and diagnosis.recommended_action
            in (RecommendedAction.RETRY, RecommendedAction.RETRY_LATER)
        )
    )
    if needs_review == diagnosis.requires_human_approval:
        return diagnosis
    return diagnosis.model_copy(update={"requires_human_approval": needs_review})
