from __future__ import annotations

import copy
import json

import httpx
import pytest
from pydantic import ValidationError

from question_generation.evidence import EvidenceError, InlineEvidenceProvider
from question_generation.llm import JsonCompletionClient, ModelCallError
from schemas.question_generation import GenerationRequest


def completion(content='{"ok":true}', *, usage=None, finish_reason="stop"):
    value = {"choices": [{"message": {"content": content}, "finish_reason": finish_reason}]}
    if usage is not None:
        value["usage"] = usage
    return httpx.Response(200, json=value)


def client_for(handler, **kwargs):
    return JsonCompletionClient(
        "https://provider.example/v1",
        "test-secret-key",
        "test/model",
        "blind",
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


@pytest.mark.asyncio
async def test_each_provider_call_has_only_fresh_system_and_user_messages():
    captured = []

    def handler(request):
        captured.append(json.loads(request.content))
        return completion()

    client = client_for(handler)
    await client.complete_json(system_prompt="blind rules", user_payload={"question": "first"})
    await client.complete_json(system_prompt="blind rules", user_payload={"question": "second"})
    assert len(captured) == 2
    assert all(
        [message["role"] for message in call["messages"]] == ["system", "user"] for call in captured
    )
    assert "first" not in captured[1]["messages"][1]["content"]
    assert "test-secret-key" not in repr(client)


@pytest.mark.asyncio
async def test_missing_provider_usage_is_unknown_not_zero_cost():
    client = client_for(lambda request: completion())
    assert await client.complete_json(system_prompt="rules", user_payload={}) == {"ok": True}
    record = client.records[0]
    assert record.inputTokens is None and record.outputTokens is None
    assert record.costUsd is None


@pytest.mark.asyncio
@pytest.mark.parametrize("finish_reason", ["length", [], {}])
async def test_output_limit_reason_is_recorded_without_saving_provider_body(finish_reason):
    client = client_for(
        lambda request: completion(
            '{"questions": [', finish_reason=finish_reason, usage={"cost": 0.001}
        )
    )
    with pytest.raises(ModelCallError):
        await client.complete_json(system_prompt="rules", user_payload={})
    assert client.records[0].finishReason == ("length" if finish_reason == "length" else None)
    assert client.records[0].httpStatus == 200
    assert client.records[0].costUsd == 0.001


@pytest.mark.asyncio
async def test_provider_usage_and_actual_cost_are_recorded():
    client = client_for(
        lambda request: completion(
            usage={
                "prompt_tokens": 120,
                "completion_tokens": 40,
                "total_tokens": 160,
                "cost": 0.001,
            }
        )
    )
    await client.complete_json(system_prompt="rules", user_payload={})
    record = client.records[0]
    assert (record.inputTokens, record.outputTokens, record.totalTokens) == (120, 40, 160)
    assert record.costUsd == pytest.approx(0.001)


@pytest.mark.asyncio
async def test_default_rate_limit_failure_is_not_retried():
    count = 0

    def handler(request):
        nonlocal count
        count += 1
        return httpx.Response(429, json={"error": "test-secret-key"})

    client = client_for(handler)
    with pytest.raises(ModelCallError) as caught:
        await client.complete_json(system_prompt="rules", user_payload={"secret": "raw-input"})
    assert caught.value.code == "MODEL_HTTP_ERROR"
    assert count == 1 and len(client.records) == 1
    assert "test-secret-key" not in str(caught.value)
    assert "raw-input" not in str(caught.value)


@pytest.mark.asyncio
async def test_explicit_retry_records_both_attempts():
    count = 0

    def handler(request):
        nonlocal count
        count += 1
        return httpx.Response(503) if count == 1 else completion()

    client = client_for(handler, max_retries=1)
    assert await client.complete_json(system_prompt="rules", user_payload={}) == {"ok": True}
    assert count == 2 and len(client.records) == 2
    assert client.records[0].errorCode == "MODEL_HTTP_ERROR"
    assert client.records[1].errorCode is None


@pytest.mark.asyncio
async def test_timeout_message_does_not_expose_provider_exception_details():
    def handler(request):
        raise httpx.ReadTimeout("test-secret-key raw-input", request=request)

    client = client_for(handler)
    with pytest.raises(ModelCallError) as caught:
        await client.complete_json(system_prompt="rules", user_payload={})
    assert caught.value.code == "MODEL_TIMEOUT"
    assert "test-secret-key" not in str(caught.value)
    assert "raw-input" not in str(caught.value)
    assert len(client.records) == 1


@pytest.mark.parametrize(
    "content", ['{"ok":', '```json\n{"ok":true}\n```', '{"ok":true,"ok":false}']
)
@pytest.mark.asyncio
async def test_malformed_or_ambiguous_json_is_not_silently_repaired(content):
    client = client_for(lambda request: completion(content))
    with pytest.raises(ModelCallError) as caught:
        await client.complete_json(system_prompt="rules", user_payload={})
    assert caught.value.code == "MODEL_INVALID_RESPONSE"


@pytest.mark.asyncio
async def test_truncated_provider_output_is_rejected_even_if_json_parses():
    client = client_for(lambda request: completion(finish_reason="length"))
    with pytest.raises(ModelCallError) as caught:
        await client.complete_json(system_prompt="rules", user_payload={})
    assert caught.value.code == "MODEL_INVALID_RESPONSE"


@pytest.mark.asyncio
async def test_evidence_outside_the_current_allowlist_is_rejected(raw_request):
    raw_request["sourceDocuments"][0]["sourceId"] = "OTHER_APPROVED_SOURCE"
    request = GenerationRequest.model_validate(raw_request)
    with pytest.raises(EvidenceError) as caught:
        await InlineEvidenceProvider().load(request)
    assert caught.value.code == "EVIDENCE_NOT_ALLOWED"


def test_duplicate_source_id_cannot_hide_conflicting_text(raw_request):
    duplicate = copy.deepcopy(raw_request["sourceDocuments"][0])
    duplicate["text"] = "서로 충돌하는 다른 문서의 원문입니다."
    raw_request["sourceDocuments"].append(duplicate)
    with pytest.raises(ValidationError, match="sourceDocuments"):
        GenerationRequest.model_validate(raw_request)
