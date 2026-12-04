from __future__ import annotations

import copy

import pytest
from conftest import ScriptedClient, generated, revise_explanation

from question_generation.evidence import InlineEvidenceProvider, SnapshotQuestionBank
from question_generation.service import QuestionGenerationService
from question_generation.workflow.blind_input import build_blind_input
from question_generation.workflow.ports import WorkflowDependencies, WorkflowPolicy
from schemas.question_generation import GenerationRequest, Question


def make_service(generator, blind, content, *, revisions=0):
    dependencies = WorkflowDependencies(
        evidence=InlineEvidenceProvider(),
        question_bank=SnapshotQuestionBank(),
        generator=generator,
        blind_solver=blind,
        content_validator=content,
    )
    return QuestionGenerationService(dependencies, policy=WorkflowPolicy(max_revisions=revisions))


def all_keys(value):
    if isinstance(value, dict):
        return set(value).union(*(all_keys(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(all_keys(item) for item in value))
    return set()


def test_blind_payload_is_rebuilt_from_the_allowlist(raw_question, request_model):
    question = Question.model_validate(raw_question)
    payload = build_blind_input(question, request_model.sourceDocuments)
    assert set(payload) == {"question", "choices", "referenceMaterials"}
    assert all(set(choice) == {"choiceNo", "text"} for choice in payload["choices"])
    assert all(set(source) == {"sourceId", "text"} for source in payload["referenceMaterials"])
    assert not all_keys(payload) & {
        "correctChoiceNo",
        "explanation",
        "keyPoint",
        "feedbackText",
        "misconceptionType",
        "conceptCode",
        "conceptVersion",
        "documentId",
        "approved",
        "questionIndex",
    }
    payload["choices"][0]["text"] = "다른 문자열"
    assert question.choices[0].text == raw_question["choices"][0]["text"]


@pytest.mark.asyncio
async def test_complete_graph_returns_one_valid_question_with_three_model_calls(
    raw_question, request_model, blind_pass, content_pass
):
    generator = ScriptedClient(generated(raw_question))
    blind = ScriptedClient(blind_pass)
    content = ScriptedClient(content_pass)
    result = await make_service(generator, blind, content).generate(request_model)
    assert result["status"] == "SUCCESS"
    assert result["schemaVersion"] == "3.0"
    assert result["questions"][0]["correctChoiceNo"] == 2
    assert (len(generator.calls), len(blind.calls), len(content.calls)) == (1, 1, 1)
    assert generator.calls[0]["user_payload"]["generationInput"]["questionCount"] == 1
    assert not all_keys(blind.calls[0]["user_payload"]) & {
        "correctChoiceNo",
        "feedbackText",
        "misconceptionType",
        "keyPoint",
        "explanation",
    }


@pytest.mark.asyncio
async def test_content_approval_cannot_override_an_independent_answer_mismatch(
    raw_question, request_model, blind_pass, content_pass
):
    blind_pass.update(independentChoiceNo=1, supportedChoiceNos=[1])
    generator = ScriptedClient(generated(raw_question))
    blind = ScriptedClient(blind_pass)
    content = ScriptedClient(content_pass)
    result = await make_service(generator, blind, content).generate(request_model)
    assert result["status"] == "FAILED"
    assert result["questions"] == []
    assert raw_question["correctChoiceNo"] == 2


@pytest.mark.asyncio
async def test_multiple_answers_cannot_be_approved(
    raw_question, request_model, blind_pass, content_pass
):
    blind_pass.update(
        outcome="MULTIPLE_ANSWERS", independentChoiceNo=None, supportedChoiceNos=[1, 2]
    )
    result = await make_service(
        ScriptedClient(generated(raw_question)),
        ScriptedClient(blind_pass),
        ScriptedClient(content_pass),
    ).generate(request_model)
    assert result["status"] == "FAILED"
    assert result["questions"] == []


@pytest.mark.asyncio
async def test_invalid_blind_json_never_becomes_a_pass(raw_question, request_model, content_pass):
    blind = ScriptedClient('{"outcome":')
    content = ScriptedClient(content_pass)
    result = await make_service(ScriptedClient(generated(raw_question)), blind, content).generate(
        request_model
    )
    assert result["status"] == "FAILED"
    assert result["questions"] == []
    assert len(content.calls) == 0


@pytest.mark.asyncio
async def test_blind_source_ids_must_come_from_the_supplied_evidence(
    raw_question, request_model, blind_pass, content_pass
):
    blind_pass["sourceIds"] = ["INVENTED_SOURCE"]
    result = await make_service(
        ScriptedClient(generated(raw_question)),
        ScriptedClient(blind_pass),
        ScriptedClient(content_pass),
    ).generate(request_model)
    assert result["status"] == "FAILED"
    assert result["questions"] == []


@pytest.mark.asyncio
async def test_revision_runs_both_validators_again_and_uses_the_new_answer(
    raw_question, request_model, blind_pass, content_pass
):
    revised = copy.deepcopy(raw_question)
    revised["explanation"] = "복리 미래가치는 1,000,000 × (1 + 0.05)² = 1,102,500원입니다."
    revised["choices"][1]["choiceNo"] = 4
    revised["choices"][3]["choiceNo"] = 2
    revised["correctChoiceNo"] = 4
    second_blind = {**blind_pass, "independentChoiceNo": 4, "supportedChoiceNos": [4]}
    generator = ScriptedClient(generated(raw_question), generated(revised))
    blind = ScriptedClient(blind_pass, second_blind)
    content = ScriptedClient(revise_explanation(), content_pass)
    result = await make_service(generator, blind, content, revisions=1).generate(request_model)
    assert result["status"] == "SUCCESS"
    assert result["questions"][0]["correctChoiceNo"] == 4
    assert (len(generator.calls), len(blind.calls), len(content.calls)) == (2, 2, 2)
    assert generator.calls[1]["user_payload"]["generationInput"]["questionCount"] == 1
    assert content.calls[1]["user_payload"]["candidate"]["correctChoiceNo"] == 4
    assert raw_question["correctChoiceNo"] == 2


@pytest.mark.asyncio
async def test_revision_limit_ends_the_job_without_extra_calls(
    raw_question, request_model, blind_pass
):
    generator = ScriptedClient(generated(raw_question), generated(raw_question))
    blind = ScriptedClient(blind_pass, blind_pass)
    content = ScriptedClient(revise_explanation(), revise_explanation())
    result = await make_service(generator, blind, content, revisions=1).generate(request_model)
    assert result["status"] == "FAILED"
    assert result["questions"] == []
    assert (len(generator.calls), len(blind.calls), len(content.calls)) == (2, 2, 2)


@pytest.mark.asyncio
async def test_incomplete_generation_batch_is_not_a_partial_success(
    raw_question, raw_request, blind_pass, content_pass
):
    raw_request["questionCount"] = 2
    result = await make_service(
        ScriptedClient(generated(raw_question)),
        ScriptedClient(blind_pass),
        ScriptedClient(content_pass),
    ).generate(GenerationRequest.model_validate(raw_request))
    assert result["status"] == "FAILED"
    assert result["questions"] == []


@pytest.mark.asyncio
async def test_duplicate_questions_in_the_same_batch_are_blocked(
    raw_question, raw_request, blind_pass, content_pass
):
    raw_request["questionCount"] = 2
    result = await make_service(
        ScriptedClient(generated(raw_question, copy.deepcopy(raw_question))),
        ScriptedClient(blind_pass, blind_pass),
        ScriptedClient(content_pass, content_pass),
    ).generate(GenerationRequest.model_validate(raw_request))
    assert result["status"] == "FAILED"
    assert result["questions"] == []


@pytest.mark.asyncio
async def test_existing_bank_duplicate_is_blocked(
    raw_question, raw_request, blind_pass, content_pass
):
    raw_request["bankSnapshot"]["questions"] = [
        {"questionId": "EXISTING_QUESTION", "question": raw_question["question"]}
    ]
    result = await make_service(
        ScriptedClient(generated(raw_question)),
        ScriptedClient(blind_pass),
        ScriptedClient(content_pass),
    ).generate(GenerationRequest.model_validate(raw_request))
    assert result["status"] == "FAILED"
    assert result["questions"] == []


@pytest.mark.asyncio
async def test_incomplete_bank_snapshot_does_not_claim_no_duplicates(
    raw_question, raw_request, blind_pass, content_pass
):
    raw_request["bankSnapshot"]["complete"] = False
    result = await make_service(
        ScriptedClient(generated(raw_question)),
        ScriptedClient(blind_pass),
        ScriptedClient(content_pass),
    ).generate(GenerationRequest.model_validate(raw_request))
    assert result["status"] == "FAILED"
    assert result["questions"] == []


@pytest.mark.asyncio
async def test_unapproved_source_stops_before_any_model_call(
    raw_question, raw_request, blind_pass, content_pass
):
    raw_request["sourceDocuments"][0]["approved"] = False
    generator = ScriptedClient(generated(raw_question))
    blind = ScriptedClient(blind_pass)
    content = ScriptedClient(content_pass)
    result = await make_service(generator, blind, content).generate(
        GenerationRequest.model_validate(raw_request)
    )
    assert result["status"] == "FAILED"
    assert result["questions"] == []
    assert not generator.calls and not blind.calls and not content.calls


@pytest.mark.asyncio
async def test_unchecked_calculation_cannot_reach_the_llm_validators(
    raw_question, raw_request, blind_pass, content_pass
):
    raw_request["calculationContext"] = {"kind": "NON_CALCULATION"}
    blind = ScriptedClient(blind_pass)
    content = ScriptedClient(content_pass)
    result = await make_service(ScriptedClient(generated(raw_question)), blind, content).generate(
        GenerationRequest.model_validate(raw_request)
    )
    assert result["status"] == "FAILED"
    assert result["questions"] == []
    assert not blind.calls and not content.calls
