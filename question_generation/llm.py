"""Fresh, bounded OpenAI-compatible JSON calls with per-attempt usage records."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import math
from dataclasses import dataclass
from time import perf_counter
from typing import Any
from urllib.parse import urlsplit

import httpx


class ModelCallError(RuntimeError):
    """A provider failure whose public message never includes request content."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class ModelCallRecord:
    role: str
    model: str
    status: str
    elapsedMs: float
    inputTokens: int | None
    outputTokens: int | None
    totalTokens: int | None
    costUsd: float | None
    errorCode: str | None
    httpStatus: int | None = None
    finishReason: str | None = None


def _token_count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _nonnegative_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        result = float(value)
    except OverflowError:
        return None
    return result if math.isfinite(result) and result >= 0 else None


class JsonCompletionClient:
    """Call chat/completions without retaining any conversation between calls.

    Pricing is optional configuration, not a price lookup. Unknown usage/cost is
    represented by None; it must not be reported as a free request.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        role: str,
        *,
        timeout_seconds: float = 120,
        max_retries: int = 0,
        input_usd_per_million: float | None = None,
        output_usd_per_million: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        max_output_tokens: int = 8000,
        temperature: float | None = 0.0,
        use_json_mode: bool = True,
        response_schema: dict[str, Any] | None = None,
    ) -> None:
        if not isinstance(base_url, str):
            raise ValueError("base_url must be a valid HTTP(S) API base")
        try:
            parsed = urlsplit(base_url)
            hostname = parsed.hostname
            port = parsed.port
            httpx.URL(base_url)
        except (ValueError, httpx.InvalidURL):
            raise ValueError("base_url must be a valid HTTP(S) API base") from None
        if (
            parsed.scheme not in {"https", "http"}
            or not parsed.netloc
            or not hostname
            or any(character.isspace() for character in base_url)
            or (port is not None and not 1 <= port <= 65535)
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("base_url must be an HTTP(S) API base without credentials")
        if not api_key.strip() or not model.strip() or not role.strip():
            raise ValueError("api_key, model and role must be supplied")
        if type(timeout_seconds) not in {int, float}:
            raise ValueError("timeout_seconds must be positive and finite")
        try:
            timeout_value = float(timeout_seconds)
        except OverflowError:
            raise ValueError("timeout_seconds must be positive and finite") from None
        if not math.isfinite(timeout_value) or timeout_value <= 0:
            raise ValueError("timeout_seconds must be positive and finite")
        if type(max_retries) is not int or not 0 <= max_retries <= 3:
            raise ValueError("max_retries must be an integer between 0 and 3")
        if type(max_output_tokens) is not int or max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be a positive integer")
        for price in (input_usd_per_million, output_usd_per_million):
            if price is not None and _nonnegative_number(price) is None:
                raise ValueError("configured token prices must be nonnegative and finite")
        if temperature is not None and (
            isinstance(temperature, bool)
            or not math.isfinite(temperature)
            or not 0 <= temperature <= 2
        ):
            raise ValueError("temperature must be between 0 and 2, or None")
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.model = model
        self.role = role
        self.timeout_seconds = timeout_value
        self.max_retries = max_retries
        self.input_usd_per_million = input_usd_per_million
        self.output_usd_per_million = output_usd_per_million
        self.transport = transport
        self.max_output_tokens = max_output_tokens
        self.temperature = temperature
        self.use_json_mode = use_json_mode
        self.response_schema = response_schema
        self.records: list[ModelCallRecord] = []

    def _record(
        self,
        started: float,
        *,
        error_code: str | None,
        response_body: Any = None,
        http_status: int | None = None,
    ) -> None:
        usage = response_body.get("usage", {}) if isinstance(response_body, dict) else {}
        if not isinstance(usage, dict):
            usage = {}
        input_tokens = _token_count(usage.get("prompt_tokens"))
        output_tokens = _token_count(usage.get("completion_tokens"))
        total_tokens = _token_count(usage.get("total_tokens"))
        if total_tokens is None and input_tokens is not None and output_tokens is not None:
            total_tokens = input_tokens + output_tokens
        cost = _nonnegative_number(usage.get("cost"))
        finish_reason = None
        if isinstance(response_body, dict):
            choices = response_body.get("choices")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                value = choices[0].get("finish_reason")
                if isinstance(value, str) and value in {
                    "stop",
                    "length",
                    "max_tokens",
                    "content_filter",
                    "error",
                    "tool_calls",
                    "end_turn",
                    "stop_sequence",
                }:
                    finish_reason = value
        if (
            cost is None
            and input_tokens is not None
            and output_tokens is not None
            and self.input_usd_per_million is not None
            and self.output_usd_per_million is not None
        ):
            try:
                calculated_cost = (
                    input_tokens * self.input_usd_per_million
                    + output_tokens * self.output_usd_per_million
                ) / 1_000_000
            except OverflowError:
                calculated_cost = None
            cost = _nonnegative_number(calculated_cost)
        self.records.append(
            ModelCallRecord(
                role=self.role,
                model=self.model,
                status="FAILED" if error_code else "SUCCESS",
                elapsedMs=round((perf_counter() - started) * 1000, 3),
                inputTokens=input_tokens,
                outputTokens=output_tokens,
                totalTokens=total_tokens,
                costUsd=cost,
                errorCode=error_code,
                httpStatus=http_status,
                finishReason=finish_reason,
            )
        )

    async def complete_json(
        self, *, system_prompt: str, user_payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Return a strict JSON object, or a sanitized ModelCallError.

        Each HTTP attempt is recorded, including failures. Retries are limited
        to configured 429/5xx responses and provider timeouts.
        """
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": json.dumps(user_payload, ensure_ascii=False, allow_nan=False),
                },
            ],
            "max_tokens": self.max_output_tokens,
        }
        if self.temperature is not None:
            body["temperature"] = self.temperature
        if self.response_schema is not None:
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": self.role, "schema": self._schema_for(user_payload), "strict": True,
            }}
        elif self.use_json_mode:
            body["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {self._api_key}"}

        async with httpx.AsyncClient(
            timeout=self.timeout_seconds, transport=self.transport
        ) as client:
            for attempt in range(self.max_retries + 1):
                started = perf_counter()
                response_body: Any = None
                http_status = None
                retryable = False
                failure: ModelCallError | None = None
                try:
                    response = await client.post(
                        f"{self.base_url}/chat/completions", headers=headers, json=body
                    )
                    http_status = response.status_code
                    try:
                        response_body = response.json()
                    except (ValueError, UnicodeDecodeError):
                        response_body = None
                    if not 200 <= response.status_code < 300:
                        retryable = response.status_code == 429 or response.status_code >= 500
                        failure = ModelCallError(
                            "MODEL_HTTP_ERROR",
                            f"Model provider returned HTTP {response.status_code}.",
                        )
                    else:
                        result = self._parse_response(response_body)
                        self._record(
                            started,
                            error_code=None,
                            response_body=response_body,
                            http_status=http_status,
                        )
                        return result
                except asyncio.CancelledError:
                    self._record(
                        started,
                        error_code="MODEL_CANCELLED",
                        response_body=response_body,
                        http_status=http_status,
                    )
                    raise
                except httpx.TimeoutException:
                    retryable = True
                    failure = ModelCallError("MODEL_TIMEOUT", "Model provider request timed out.")
                except httpx.HTTPError:
                    failure = ModelCallError(
                        "MODEL_HTTP_ERROR", "Model provider request could not be completed."
                    )
                except (httpx.InvalidURL, ValueError):
                    failure = ModelCallError(
                        "MODEL_HTTP_ERROR", "Model provider request could not be completed."
                    )
                except ModelCallError as exc:
                    failure = exc

                if failure is None:
                    failure = ModelCallError(
                        "MODEL_INVALID_RESPONSE", "Model provider returned an invalid response."
                    )
                self._record(
                    started,
                    error_code=failure.code,
                    response_body=response_body,
                    http_status=http_status,
                )
                if retryable and attempt < self.max_retries:
                    await asyncio.sleep(min(0.1 * 2**attempt, 1.0))
                    continue
                raise failure from None

        raise ModelCallError("MODEL_INVALID_RESPONSE", "Model call did not return a result.")

    def _schema_for(self, payload: dict[str, Any]) -> dict[str, Any]:
        assert self.response_schema is not None
        if self.role != "generator":
            return self.response_schema
        schema = deepcopy(self.response_schema)
        generation = payload["generationInput"]
        props = schema["$defs"]["Question"]["properties"]
        for name in ("conceptCode", "conceptVersion"):
            props[name] = {"const": generation[name]}
        props["learningObjective"] = {"type": "string", "enum": generation["learningObjectives"]}
        props["sourceIds"]["items"]["enum"] = payload["allowedSourceIds"]
        choice = schema["$defs"]["Choice"]["properties"]
        choice["misconceptionType"] = {"enum": [None, *(d["code"] for d in payload["misconceptionDefinitions"])]}
        constraints = payload.get("generationConstraints")
        if constraints:
            props["questionCategory"] = {"const": constraints["questionCategory"]}
            props["correctChoiceNo"] = {"const": constraints["correctChoiceNo"]}
        return schema

    @staticmethod
    def _parse_response(body: Any) -> dict[str, Any]:
        try:
            choice = body["choices"][0]
            if choice.get("finish_reason") in {"length", "max_tokens", "content_filter"}:
                raise ValueError("incomplete response")
            content = choice["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError("missing content")
            # Strict parsing intentionally rejects Markdown fences and trailing text.
            result = json.loads(
                content,
                parse_constant=_reject_json_constant,
                object_pairs_hook=_unique_json_object,
            )
            if not isinstance(result, dict):
                raise ValueError("not an object")
            return result
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            raise ModelCallError(
                "MODEL_INVALID_RESPONSE", "Model provider did not return a complete JSON object."
            ) from None


def _reject_json_constant(value: str) -> None:
    raise ValueError("non-finite JSON constant")


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result
