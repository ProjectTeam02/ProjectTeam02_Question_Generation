from __future__ import annotations

import asyncio
import copy
import json

import httpx
import pytest
from conftest import ScriptedClient, generated

from question_generation.api import create_app
from question_generation.checks import validate_candidate
from question_generation.config import service_from_environment
from question_generation.evidence import InlineEvidenceProvider, SnapshotQuestionBank
from question_generation.llm import JsonCompletionClient, ModelCallError, ModelCallRecord
from question_generation.service import QuestionGenerationService
from question_generation.workflow.ports import WorkflowDependencies, WorkflowPolicy
from schemas.question_generation import GenerationRequest

MARKER = "SENSITIVE_MARKER"


def service_for(generator, blind, content, *, evidence=None, policy=None):
    return QuestionGenerationService(
        WorkflowDependencies(
            evidence=evidence or InlineEvidenceProvider(),
            question_bank=SnapshotQuestionBank(),
            generator=generator,
            blind_solver=blind,
            content_validator=content,
        ),
        policy=policy,
    )


@pytest.mark.parametrize(
    ("question_text", "choice_text"),
    [
        ("원금 100만 원을 예금한 뒤 2년 후 받는 금액은 무엇인가요?", "원금과 이자의 합계"),
        ("원금 백만 원을 예금한 뒤 두 해 후 받는 금액은 무엇인가요?", "원금과 이자의 합계"),
        ("복리 예금에서 만기에 받는 금액을 올바르게 고르세요.", "백십만 원"),
        ("원금 １００만 원을 예금하면 만기에 받는 금액은 무엇인가요?", "원금과 이자의 합계"),
    ],
)
def test_non_calculation_mode_does_not_accept_quantitative_wording_bypasses(
    raw_question, raw_request, question_text, choice_text
):
    raw_request["calculationContext"] = {"kind": "NON_CALCULATION"}
    raw_question["question"] = question_text
    for choice, text in zip(
        raw_question["choices"],
        [
            choice_text,
            "초기 원금만 돌려받습니다.",
            "이자만 돌려받습니다.",
            "원금과 무관한 금액입니다.",
        ],
        strict=True,
    ):
        choice["text"] = text
    _, checks = validate_candidate(raw_question, GenerationRequest.model_validate(raw_request))
    assert checks.structure == checks.officialValues == "PASS"
    assert checks.calculation == "NOT_RUN"


@pytest.mark.parametrize("timeout", [float("nan"), float("inf"), True, False])
def test_job_timeout_policy_rejects_nonfinite_and_boolean_values(timeout):
    with pytest.raises(ValueError):
        WorkflowPolicy(job_timeout_seconds=timeout)


@pytest.mark.parametrize(
    "field", ["LLM_TIMEOUT_SECONDS", "LLM_MAX_RETRIES", "MAX_REVISIONS", "JOB_TIMEOUT_SECONDS"]
)
def test_invalid_numeric_environment_values_do_not_reflect_their_contents(monkeypatch, field):
    settings = {
        "LLM_API_KEY": "local-test-key",
        "LLM_BASE_URL": "https://provider.example/v1",
        "QG_MODEL": "test/generator",
        "QV1_MODEL": "test/blind",
        "QV2_MODEL": "test/content",
        "LLM_TIMEOUT_SECONDS": "120",
        "LLM_MAX_RETRIES": "0",
        "MAX_REVISIONS": "0",
        "JOB_TIMEOUT_SECONDS": "300",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(field, MARKER)
    with pytest.raises(ValueError) as caught:
        service_from_environment()
    assert field in str(caught.value)
    assert MARKER not in str(caught.value)


@pytest.mark.parametrize(
    "url",
    [
        "https://provider.example:invalid/v1",
        "https://:443/v1",
        "https:///v1",
        "https://provider.example:70000/v1",
    ],
)
def test_invalid_model_base_urls_are_rejected_during_configuration(url):
    with pytest.raises(ValueError):
        JsonCompletionClient(url, "local-key", "test/model", "generator")


@pytest.mark.asyncio
async def test_provider_value_error_is_sanitized_and_counted_once():
    def handler(request):
        raise ValueError(MARKER)

    client = JsonCompletionClient(
        "https://provider.example/v1",
        "local-test-key",
        "test/model",
        "generator",
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(ModelCallError) as caught:
        await client.complete_json(system_prompt="rules", user_payload={})
    assert MARKER not in str(caught.value)
    assert caught.value.code == "MODEL_HTTP_ERROR"
    assert len(client.records) == 1
    assert client.records[0].errorCode == "MODEL_HTTP_ERROR"


@pytest.mark.asyncio
async def test_partial_provider_usage_does_not_claim_complete_costs(
    raw_question, request_model, blind_pass, content_pass
):
    class RecordedGenerator(ScriptedClient):
        async def complete_json(self, *, system_prompt, user_payload):
            result = await super().complete_json(
                system_prompt=system_prompt, user_payload=user_payload
            )
            self.records.append(
                ModelCallRecord(
                    role="generator",
                    model="test/generator",
                    status="SUCCESS",
                    elapsedMs=1.0,
                    inputTokens=100,
                    outputTokens=100,
                    totalTokens=200,
                    costUsd=0.01,
                    errorCode=None,
                )
            )
            return result

    service = service_for(
        RecordedGenerator(generated(raw_question)),
        ScriptedClient(blind_pass),
        ScriptedClient(content_pass),
    )
    result = await service.generate(request_model)
    assert result["status"] == "SUCCESS"
    assert result["metrics"]["modelCalls"] == 3
    assert result["metrics"]["costComplete"] is False
    assert result["metrics"]["totalCostUsd"] is None
    assert result["metrics"]["costPerApprovedQuestionUsd"] is None
    assert len(result["metrics"]["providerAttempts"]) == 1


@pytest.mark.asyncio
async def test_invalid_evidence_adapter_data_cannot_leak_raw_validation_details(request_model):
    class InvalidEvidence:
        async def load(self, request):
            return [
                {
                    "sourceId": "SRC_EXAMPLE_01",
                    "documentId": "TEST_DOCUMENT",
                    "documentVersion": "test-1",
                    "text": {"sensitive": MARKER},
                    "approved": True,
                }
            ]

        async def supplement(self, request, current):
            return []

    generator = ScriptedClient()
    result = await service_for(
        generator, ScriptedClient(), ScriptedClient(), evidence=InvalidEvidence()
    ).generate(request_model)
    assert result["status"] == "FAILED"
    assert result["questions"] == []
    assert MARKER not in json.dumps(result, ensure_ascii=False)
    assert not generator.calls


@pytest.mark.asyncio
async def test_nonascii_wrong_authentication_header_returns_unauthorized(raw_request, monkeypatch):
    monkeypatch.setenv("LEREN_INTERNAL_API_KEY", "internal-test-key")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        response = await client.post(
            "/internal/v1/question-generation",
            json=raw_request,
            headers=[(b"x-internal-api-key", "잘못된키".encode())],
        )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_job_timeout_returns_no_approved_questions(request_model):
    cancelled = asyncio.Event()

    class SlowGenerator(ScriptedClient):
        async def complete_json(self, *, system_prompt, user_payload):
            try:
                await asyncio.sleep(1)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            raise AssertionError("The test job should already have timed out")

    result = await service_for(
        SlowGenerator(),
        ScriptedClient(),
        ScriptedClient(),
        policy=WorkflowPolicy(job_timeout_seconds=0.02),
    ).generate(request_model)
    assert result["status"] == "FAILED"
    assert result["failure"]["code"] == "JOB_TIMEOUT"
    assert result["questions"] == []
    assert cancelled.is_set()


def conceptual_batch(raw_question, raw_request):
    first = copy.deepcopy(raw_question)
    first.update(
        question="복리와 단리의 차이에 관한 설명으로 가장 적절한 것은 무엇인가요?",
        questionCategory="CONCEPT",
        explanation="복리는 발생한 이자를 원금에 합산하여 다음 기간의 이자도 계산합니다.",
        learningObjective="복리의 이자 계산 기준을 설명한다.",
    )
    texts = [
        "복리도 초기 원금에만 이율을 적용합니다.",
        "복리는 이전 기간 이자를 원금에 합산해 이후 이자를 계산합니다.",
        "복리는 최초 기간에만 이자를 계산합니다.",
        "복리의 만기 원리금에는 원금이 포함되지 않습니다.",
    ]
    for choice, text in zip(first["choices"], texts, strict=True):
        choice["text"] = text
    second = copy.deepcopy(first)
    second["question"] = (
        "복리 예금에서 이전 기간에 발생한 이자는 이후 이자 계산에 어떻게 반영되나요?"
    )
    request = copy.deepcopy(raw_request)
    request.update(
        questionCount=2,
        learningObjectives=[first["learningObjective"]],
        calculationContext={"kind": "NON_CALCULATION"},
    )
    return first, second, GenerationRequest.model_validate(request)


@pytest.mark.asyncio
async def test_two_noncalculation_questions_finish_with_five_model_calls(
    raw_question, raw_request, blind_pass, content_pass
):
    first, second, request = conceptual_batch(raw_question, raw_request)
    generator = ScriptedClient(generated(first, second))
    blind = ScriptedClient(blind_pass, blind_pass)
    content = ScriptedClient(content_pass, content_pass)
    result = await service_for(generator, blind, content).generate(request)
    assert result["status"] == "SUCCESS"
    assert len(result["questions"]) == 2
    assert result["metrics"]["modelCalls"] == 5
    assert (len(generator.calls), len(blind.calls), len(content.calls)) == (1, 2, 2)


@pytest.mark.asyncio
async def test_second_question_rejection_discards_the_first_approved_question(
    raw_question, raw_request, blind_pass, content_pass
):
    first, second, request = conceptual_batch(raw_question, raw_request)
    rejected = {
        "decision": "REJECT",
        "issues": [
            {
                "code": "SOURCE_NOT_SUPPORTING",
                "field": "candidate.sourceIds",
                "message": "문항의 핵심 주장에 대한 근거를 확인하지 못했습니다.",
                "suggestion": "승인 자료를 보완한 뒤 다시 생성하세요.",
            }
        ],
        "feedback": "현재 근거 범위에서는 해당 문항을 통과시킬 수 없습니다.",
    }
    generator = ScriptedClient(generated(first, second))
    blind = ScriptedClient(blind_pass, blind_pass)
    content = ScriptedClient(content_pass, rejected)
    result = await service_for(generator, blind, content).generate(request)
    assert result["status"] == "FAILED"
    assert result["questions"] == []
    assert result["failure"]["questionIndex"] == 1
    assert (len(generator.calls), len(blind.calls), len(content.calls)) == (1, 2, 2)
