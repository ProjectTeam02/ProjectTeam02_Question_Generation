from __future__ import annotations

import copy

import pytest
from conftest import ScriptedClient, revise_explanation

from question_generation.calculation import _looks_like_calculation
from question_generation.evidence import InlineEvidenceProvider, SnapshotQuestionBank
from question_generation.service import QuestionGenerationService
from question_generation.workflow.ports import WorkflowDependencies, WorkflowPolicy
from schemas.question_generation import Question


@pytest.mark.parametrize(
    "text,expected",
    [
        ("선택을 위해 실제로 현금을 지출한 금액만 해당하는 것", False),
        ("일부 금액만 해당하며 다른 조건은 그대로인 것", False),
        ("경제 현상을 이해하기 위해 핵심 관계를 단순화한 것", False),
        ("사회 전체의 선택과 자원 배분을 설명한 것", False),
        ("공원에서 친구들과 산책하는 활동을 선택한 것", False),
        ("이 활동들은 같은 시간대여서 이 중 하나만 선택할 수 있다.", False),
        ("조건에 반해 이미 지출한 금액만 판단에 넣은 것", False),
        ("같은 시간에 두 일을 동시에 할 수는 없어 하나만 선택해야 한다.", False),
        ("이미 한 일과 앞으로 할 일을 구분하는 판단", False),
        ("이 일을 포기하면 얻지 못할 편익을 판단한다.", False),
        ("원금 백만 원을 예금한 경우의 선택", True),
        ("삼년간 예금한 뒤의 원리금을 고르세요.", True),
        ("이일 후 받는 금액을 고르세요.", True),
        ("두 해 후 받는 금액을 고르세요.", True),
        ("두해후 받는 금액을 고르세요.", True),
        ("세 시간동안 일한 경우의 비용", True),
        ("한달이 지난 뒤의 금액", True),
        ("일주일 동안의 비용을 고르세요.", True),
        ("네 배가 된 금액을 고르세요.", True),
        ("사 회 반복한 경우", True),
        ("영 원을 지급한 경우", True),
        ("원금 １００만 원을 예금한 경우", True),
    ],
)
def test_quantity_word_boundaries_preserve_actual_amounts(raw_question, text, expected):
    raw_question["question"] = text
    for index, choice in enumerate(raw_question["choices"]):
        choice["text"] = ["핵심 원리", "원금에 반영", "조건을 확인", "기간을 구분"][index]
    assert _looks_like_calculation(Question.model_validate(raw_question)) is expected


def make_service(generator, blind, content, revisions=0):
    return QuestionGenerationService(
        WorkflowDependencies(
            InlineEvidenceProvider(), SnapshotQuestionBank(), generator, blind, content
        ),
        WorkflowPolicy(max_revisions=revisions),
    )


@pytest.mark.asyncio
async def test_saved_candidate_is_fully_revalidated_without_a_generator_call(
    raw_question, request_model, blind_pass, content_pass
):
    original = copy.deepcopy(raw_question)
    generator = ScriptedClient()
    blind, content = ScriptedClient(blind_pass), ScriptedClient(content_pass)
    result = await make_service(generator, blind, content).validate_existing(
        request_model, raw_question
    )
    assert result["status"] == "SUCCESS"
    assert result["operation"] == "VALIDATE_EXISTING"
    assert result["metrics"]["modelCalls"] == 2
    assert result["questions"] == [original] and raw_question == original
    assert not generator.calls
    assert len(blind.calls) == len(content.calls) == 1


@pytest.mark.asyncio
async def test_revalidation_never_auto_regenerates_even_if_revision_limit_is_positive(
    raw_question, request_model, blind_pass
):
    generator = ScriptedClient()
    result = await make_service(
        generator, ScriptedClient(blind_pass), ScriptedClient(revise_explanation()), revisions=2
    ).validate_existing(request_model, raw_question)
    assert result["status"] == "FAILED"
    assert result["failure"]["code"] == "EXISTING_CANDIDATE_REQUIRES_EDIT"
    assert not generator.calls


@pytest.mark.asyncio
async def test_invalid_saved_candidate_is_stopped_before_model_calls(raw_question, request_model):
    raw_question["correctChoiceNo"] = 0
    clients = [ScriptedClient() for _ in range(3)]
    result = await make_service(*clients).validate_existing(request_model, raw_question)
    assert result["status"] == "FAILED"
    assert all(not c.calls for c in clients)


@pytest.mark.asyncio
async def test_revalidation_requires_one_dict_candidate(request_model):
    clients = [ScriptedClient() for _ in range(3)]
    result = await make_service(*clients).validate_existing(request_model, None)
    assert result["status"] == "FAILED"
    assert result["failure"]["code"] == "INVALID_REQUEST"
    assert all(not c.calls for c in clients)
