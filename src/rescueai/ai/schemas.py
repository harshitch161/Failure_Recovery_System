"""Structured diagnosis schema.

Two layers on purpose:

* ``DIAGNOSIS_JSON_SCHEMA`` is sent to OpenAI (Structured Outputs, ``strict``). It keeps to the
  JSON-Schema subset the API guarantees: types, enums, required, no extra properties.
* ``Diagnosis`` (Pydantic) re-validates whatever comes back, with the bounds the API cannot
  enforce: lengths, list sizes, numeric ranges, closed vocabularies. The model output is UNTRUSTED
  input like any request body; anything that fails validation is discarded and the deterministic
  fallback is used instead.
"""

import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from rescueai.core.sanitize import sanitize_text
from rescueai.db.enums import FailureCategory, RecommendedAction

PROMPT_VERSION = "diagnosis-v1"

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
EvidenceItem = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
]


class Diagnosis(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=False)

    category: FailureCategory
    probable_root_cause: ShortText
    evidence: Annotated[list[EvidenceItem], Field(min_length=1, max_length=8)]
    recommended_action: RecommendedAction
    action_explanation: ShortText
    confidence: Annotated[float, Field(ge=0.0, le=1.0)]
    requires_human_approval: bool

    @field_validator("probable_root_cause", "action_explanation")
    @classmethod
    def _clean_text(cls, value: str) -> str:
        # The model may echo secrets that slipped into the context, or emit control characters.
        return sanitize_text(_CONTROL.sub("", value)) or ""

    @field_validator("evidence")
    @classmethod
    def _clean_evidence(cls, value: list[str]) -> list[str]:
        return [sanitize_text(_CONTROL.sub("", item)) or "" for item in value]


DIAGNOSIS_JSON_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "category",
        "probable_root_cause",
        "evidence",
        "recommended_action",
        "action_explanation",
        "confidence",
        "requires_human_approval",
    ],
    "properties": {
        "category": {"type": "string", "enum": [c.value for c in FailureCategory]},
        "probable_root_cause": {
            "type": "string",
            "description": "One or two sentences: the most likely cause, grounded in the evidence.",
        },
        "evidence": {
            "type": "array",
            "items": {"type": "string"},
            "description": "1-8 short facts copied or paraphrased from the job context.",
        },
        "recommended_action": {"type": "string", "enum": [a.value for a in RecommendedAction]},
        "action_explanation": {"type": "string"},
        "confidence": {
            "type": "number",
            "description": "0..1 subjective estimate; not a calibrated probability.",
        },
        "requires_human_approval": {"type": "boolean"},
    },
}
