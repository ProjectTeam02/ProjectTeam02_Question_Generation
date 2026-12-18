from __future__ import annotations

import json

import httpx
import pytest
from conftest import ScriptedClient, generated, revise_explanation
from fastapi.testclient import TestClient

from question_generation.api import create_app
from question_generation.evidence import InlineEvidenceProvider, SnapshotQuestionBank
from question_generation.service import QuestionGenerationService
from question_generation.workflow.ports import WorkflowDependencies, WorkflowPolicy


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


@pytest.fixture
def review_payload(tmp_path, monkeypatch, raw_question, raw_request, blind_pass):
    monkeypatch.setenv("LEREN_INTERNAL_API_KEY", "internal-test-key")
    source = raw_request["sourceDocuments"][0]
    (tmp_path / "source.txt").write_text(source["text"], encoding="utf-8")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"documents": [{
        "document_id": source["sourceId"], "document_version": "test-1",
        "path": "source.txt", "review_status": "approved",
    }]}), encoding="utf-8")
    monkeypatch.setenv("LEREN_REVIEW_SOURCE_MANIFEST", str(manifest))
    raw_question["conceptVersion"] = 2
    raw_question.update(question="복리 예금에서 다음 기간 이자를 적용하는 금액을 고르세요.",
                        explanation="복리는 직전까지 원금에 합산된 이자를 포함한 잔액에 이율을 적용합니다.")
    raw_question["learningObjective"] = "복리 약정을 제시된 상황에 적용한다."
    options = ["처음 낸 돈만", "이전 이자가 포함된 잔액", "가장 최근에 붙은 이자만", "계약 종료 후 예상 잔액"]
    blind_pass["justification"] = "원금과 이전에 합산된 이자가 다음 이자의 기준입니다."
    for choice, code in zip(raw_question["choices"], ["PREVIOUS_ERROR", None, "CONDITION_MISREAD", "CONCEPT_CONFUSION"]):
        choice["misconceptionType"] = code
        choice["text"] = options[choice["choiceNo"] - 1]
    return {
        "requestId": "00000000-0000-4000-8000-000000000001",
        "concept": {"conceptId": "00000000-0000-4000-8000-000000000002",
                    "conceptCode": raw_request["conceptCode"], "conceptVersion": 2, "title": raw_request["topic"]},
        "learningObjectives": [raw_question["learningObjective"]],
        "sources": [{"documentId": source["sourceId"], "documentVersion": "test-1"}],
        "original": {"questionId": "00000000-0000-4000-8000-000000000003", "questionCode": "PREVIOUS",
                     "version": 1, "questionText": "단리와 복리 약정의 차이를 고르세요.",
                     "explanation": None, "selectedWrongChoice": None},
        "existingQuestions": [],
        "requested": {"questionCount": 1, "questionCategory": "APPLICATION", "difficulty": "BEGINNER"},
    }


@pytest.mark.asyncio
async def test_review_route_runs_workflow_with_approved_source_version(
    review_payload, raw_question, blind_pass, content_pass
):
    payload = review_payload
    generator = ScriptedClient(generated(raw_question))
    service = QuestionGenerationService(WorkflowDependencies(
        InlineEvidenceProvider(), SnapshotQuestionBank(), generator,
        ScriptedClient(blind_pass), ScriptedClient(content_pass),
    ))
    path = "/internal/v1/review-reserve-generation"
    headers = {"X-Internal-API-Key": "internal-test-key"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(service)), base_url="http://test"
    ) as client:
        assert (await client.post(path, json=payload)).status_code == 401
        response = await client.post(path, json=payload, headers=headers)
        assert response.status_code == 200
        passed = response.json()["questions"][0]
        assert passed["sources"] == payload["sources"]
        assert passed["choices"][1]["isCorrect"] is True
        assert passed["difficulty"] == "BEGINNER"
        payload["sources"][0]["documentVersion"] = "stale-version"
        rejected = await client.post(path, json=payload, headers=headers)
        assert rejected.json()["status"] == "FAILED"
    assert len(generator.calls) == 1


@pytest.mark.parametrize(
    ("limit", "revision", "expected"),
    [
        (0, None, "stage=duplicates issues=DUPLICATE_CONTENT revisions=0"),
        (1, "valid", None),
        (1, "duplicate", "stage=duplicates issues=DUPLICATE_CONTENT revisions=1"),
        (1, "malformed", "stage=code issues=SCHEMA_VIOLATION revisions=1"),
        (1, "answer", "stage=blind issues=ANSWER_MISMATCH revisions=1"),
        (1, "explanation", "stage=content issues=EXPLANATION_MISMATCH revisions=1"),
    ],
)
async def test_repeat_review_revalidates_revision_and_logs_only_codes(
    review_payload, raw_question, blind_pass, content_pass, limit, revision, expected, caplog
):
    revised = dict(raw_question, question="이자를 재예치한 뒤 이율을 적용하는 기준은 무엇인가요?")
    if revision == "duplicate":
        revised = raw_question
    if revision == "malformed":
        revised["private-model-field"] = "private-model-value"
    solution = blind_pass
    if revision == "answer":
        solution = dict(blind_pass, independentChoiceNo=3, supportedChoiceNos=[3])
    decision = revise_explanation() if revision == "explanation" else content_pass
    generator = ScriptedClient(generated(raw_question), generated(raw_question), generated(revised))
    blind = ScriptedClient(blind_pass, blind_pass, solution)
    content = ScriptedClient(content_pass, content_pass, decision)
    service = QuestionGenerationService(
        WorkflowDependencies(
            InlineEvidenceProvider(), SnapshotQuestionBank(), generator, blind, content
        ),
        policy=WorkflowPolicy(max_revisions=limit),
    )
    path = "/internal/v1/review-reserve-generation"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(service)),
        base_url="http://test",
        headers={"X-Internal-API-Key": "internal-test-key"},
    ) as client:
        first = (await client.post(path, json=review_payload)).json()["questions"][0]
        review_payload["existingQuestions"] = [
            {"questionCode": "FIRST", "version": 1, "questionText": first["questionText"]}
        ]
        review_payload["requestId"] = "00000000-0000-4000-8000-000000000005"
        result = (await client.post(path, json=review_payload)).json()
    assert len(generator.calls) == 2 + limit
    assert len(blind.calls) == len(content.calls) == (3 if limit and revision != "malformed" else 2)
    if limit:
        issues = generator.calls[-1]["user_payload"]["revision"]["issues"]
        assert [issue["code"] for issue in issues] == ["DUPLICATE_CONTENT"]
    if expected is None:
        assert result["questions"][0]["questionText"] == revised["question"]
        assert "Review generation failed" not in caplog.text
        return
    assert result == {
        "requestId": review_payload["requestId"],
        "conceptId": review_payload["concept"]["conceptId"],
        "status": "FAILED",
    }
    assert caplog.messages == [
        f"Review generation failed request={review_payload['requestId']} "
        f"failure=REVISION_LIMIT_EXCEEDED accepted=0 {expected}"
    ]


def test_review_readiness_checks_approved_source_files(tmp_path, monkeypatch):
    manifest = tmp_path / "manifest.json"
    monkeypatch.setenv("LEREN_INTERNAL_API_KEY", "internal-test")
    monkeypatch.setenv("LEREN_REVIEW_SOURCE_MANIFEST", str(manifest))
    client = TestClient(create_app(service=object()))
    assert client.get("/ready").status_code == 503
    manifest.write_text(json.dumps({"documents": [{
        "document_id": "source-1", "document_version": "1",
        "review_status": "approved", "path": "source.txt",
    }]}), encoding="utf-8")
    assert client.get("/ready").status_code == 503
    (tmp_path / "source.txt").write_text("검수한 근거", encoding="utf-8")
    assert client.get("/ready").json()["status"] == "ready"
