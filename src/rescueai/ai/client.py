"""LLM client: a narrow protocol plus the OpenAI implementation (official ``openai`` SDK).

The rest of the system only sees ``LLMClient.diagnose`` and the ``LLMFailure`` reasons, so tests
can substitute a fake and the provider could be swapped without touching the analysis service.
"""

from dataclasses import dataclass
from typing import Protocol

import httpx
import openai

from rescueai.ai.schemas import DIAGNOSIS_JSON_SCHEMA


@dataclass(frozen=True)
class LLMResponse:
    text: str
    model: str
    input_tokens: int | None
    output_tokens: int | None


class LLMFailure(Exception):
    """The model call did not produce usable output. ``reason`` becomes ``fallback_reason``."""

    def __init__(self, reason: str, *, trips_breaker: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        # Infrastructure-type failures (timeouts, 5xx, rate limits) count toward the circuit
        # breaker; bad output from a healthy service does not.
        self.trips_breaker = trips_breaker


class LLMClient(Protocol):
    model: str

    def diagnose(self, *, instructions: str, context: str) -> LLMResponse: ...


class OpenAIClient:
    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        timeout_seconds: float,
        max_output_tokens: int,
        base_url: str | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.model = model
        self._max_output_tokens = max_output_tokens
        # max_retries=1: the SDK retries 429/5xx/timeouts once with backoff. Bounded, because the
        # caller has a deterministic fallback and must not hang a worker for minutes.
        self._client = openai.OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout_seconds,
            max_retries=1,
            http_client=http_client,
        )

    def diagnose(self, *, instructions: str, context: str) -> LLMResponse:
        try:
            response = self._client.responses.create(
                model=self.model,
                instructions=instructions,
                input=context,
                max_output_tokens=self._max_output_tokens,
                store=False,  # do not retain failure data on the provider side
                text={
                    "format": {
                        "type": "json_schema",
                        "name": "failure_diagnosis",
                        "schema": DIAGNOSIS_JSON_SCHEMA,
                        "strict": True,
                    }
                },
            )
        except openai.APITimeoutError as exc:
            raise LLMFailure("timeout", trips_breaker=True) from exc
        except openai.RateLimitError as exc:
            raise LLMFailure("rate_limited", trips_breaker=True) from exc
        except openai.APIConnectionError as exc:
            raise LLMFailure("connection_error", trips_breaker=True) from exc
        except (openai.AuthenticationError, openai.PermissionDeniedError) as exc:
            raise LLMFailure("auth_error", trips_breaker=True) from exc
        except openai.APIStatusError as exc:
            if exc.status_code >= 500:
                raise LLMFailure("service_error", trips_breaker=True) from exc
            raise LLMFailure("bad_request") from exc

        if response.status == "incomplete":
            raise LLMFailure("output_truncated")
        for item in response.output:
            for part in getattr(item, "content", None) or []:
                if getattr(part, "type", None) == "refusal":
                    raise LLMFailure("refused")
        text = response.output_text
        if not text:
            raise LLMFailure("empty_output")
        usage = response.usage
        return LLMResponse(
            text=text,
            model=response.model or self.model,
            input_tokens=usage.input_tokens if usage else None,
            output_tokens=usage.output_tokens if usage else None,
        )
