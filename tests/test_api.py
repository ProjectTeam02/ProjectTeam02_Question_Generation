from __future__ import annotations

import httpx
import pytest
from conftest import ScriptedClient, generated

from question_generation.api import create_app
from question_generation.evidence import InlineEvidenceProvider, SnapshotQuestionBank
from question_generation.service import QuestionGenerationService
from question_generation.workflow.ports import WorkflowDependencies


@pytest.mark.parametrize(
    ("configured_key", "header_key", "expected_status"),
    [(None, None, 503), ("internal-test-key", None, 401), ("internal-test-key", "wrong", 401)],
)
@pytest.mark.asyncio
async def test_api_requires_configured_matching_internal_authentication(
    raw_request, monkeypatch, configured_key, header_key, expected_status
):
    if configured_key is None:
        monkeypatch.delenv("LEREN_INTERNAL_API_KEY", raising=False)
    else:
        monkeypatch.setenv("LEREN_INTERNAL_API_KEY", configured_key)
    headers = {"X-Internal-API-Key": header_key} if header_key else {}
    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/internal/v1/question-generation", json=raw_request, headers=headers
        )
    assert response.status_code == expected_status


@pytest.mark.asyncio
async def test_api_runs_the_real_workflow_with_injected_model_stubs(
    raw_request, raw_question, blind_pass, content_pass, monkeypatch
):
    monkeypatch.setenv("LEREN_INTERNAL_API_KEY", "internal-test-key")
    generator = ScriptedClient(generated(raw_question))
    blind = ScriptedClient(blind_pass)
    content = ScriptedClient(content_pass)
    service = QuestionGenerationService(
        WorkflowDependencies(
            evidence=InlineEvidenceProvider(),
            question_bank=SnapshotQuestionBank(),
            generator=generator,
            blind_solver=blind,
            content_validator=content,
        )
    )
    app = create_app(service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/internal/v1/question-generation",
            json=raw_request,
            headers={"X-Internal-API-Key": "internal-test-key"},
        )
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "SUCCESS"
    assert result["questions"][0]["correctChoiceNo"] == 2
    assert result["metrics"]["modelCalls"] == 3
    assert (len(generator.calls), len(blind.calls), len(content.calls)) == (1, 1, 1)
    assert "internal-test-key" not in response.text


@pytest.mark.asyncio
async def test_api_rejects_invalid_internal_request_before_generation(raw_request, monkeypatch):
    monkeypatch.setenv("LEREN_INTERNAL_API_KEY", "internal-test-key")
    raw_request["questionCount"] = 0
    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/internal/v1/question-generation",
            json=raw_request,
            headers={"X-Internal-API-Key": "internal-test-key"},
        )
    assert response.status_code == 422
