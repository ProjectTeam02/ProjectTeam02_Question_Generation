from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from question_generation.checks import validate_candidate
from schemas.question_generation import BlindResult, ContentResult, GenerationRequest, Question


def test_reordered_choices_keep_the_explicit_answer_number(raw_question, request_model):
    raw_question["choices"] = [raw_question["choices"][index] for index in (2, 0, 3, 1)]
    question, checks = validate_candidate(raw_question, request_model)
    assert question is not None
    assert [choice.choiceNo for choice in question.choices] == [3, 1, 4, 2]
    assert question.correctChoiceNo == 2
    assert checks.structure == checks.officialValues == checks.calculation == "PASS"


@pytest.mark.parametrize("bad_number", [0, 5, True, "2"])
def test_answer_numbers_are_strictly_one_based(raw_question, bad_number):
    raw_question["correctChoiceNo"] = bad_number
    with pytest.raises(ValidationError):
        Question.model_validate(raw_question)


@pytest.mark.parametrize(
    "mutation", ["duplicate_number", "three_choices", "same_text", "extra_field"]
)
def test_malformed_items_are_not_valid_questions(raw_question, mutation):
    if mutation == "duplicate_number":
        raw_question["choices"][3]["choiceNo"] = 1
    elif mutation == "three_choices":
        raw_question["choices"].pop()
    elif mutation == "same_text":
        raw_question["choices"][3]["text"] = raw_question["choices"][0]["text"]
    else:
        raw_question["cognitiveLevel"] = "APPLICATION"
    with pytest.raises(ValidationError):
        Question.model_validate(raw_question)


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("conceptCode", "ANOTHER_CONCEPT"),
        ("conceptVersion", 2),
        ("learningObjective", "주어진 조건으로 복리 미래가치를 계산한다. "),
        ("sourceIds", ["INVENTED_SOURCE"]),
    ],
)
def test_official_request_values_must_match_exactly(raw_question, request_model, field, bad_value):
    raw_question[field] = bad_value
    _, checks = validate_candidate(raw_question, request_model)
    assert checks.officialValues == "FAIL"


def test_unknown_wrong_choice_misconception_is_rejected(raw_question, request_model):
    raw_question["choices"][0]["misconceptionType"] = "INVENTED_MISCONCEPTION"
    _, checks = validate_candidate(raw_question, request_model)
    assert checks.officialValues == "FAIL"


def test_correct_choice_is_the_only_null_misconception(raw_question, request_model):
    raw_question["choices"][0]["misconceptionType"] = None
    question, checks = validate_candidate(raw_question, request_model)
    assert question is None or "FAIL" in {checks.structure, checks.officialValues}


def test_recognized_calculation_disagrees_with_declared_answer(raw_question, request_model):
    raw_question["correctChoiceNo"] = 1
    raw_question["choices"][0]["misconceptionType"] = None
    raw_question["choices"][1]["misconceptionType"] = "COMPOUND_AS_SIMPLE"
    _, checks = validate_candidate(raw_question, request_model)
    assert checks.calculation == "FAIL"


def test_changed_calculation_conditions_are_not_silently_verified(raw_question, request_model):
    raw_question["question"] = raw_question["question"].replace("2년간", "3년간")
    _, checks = validate_candidate(raw_question, request_model)
    assert checks.calculation == "NOT_RUN"


def test_non_calculation_mode_cannot_hide_an_obvious_numeric_calculation(raw_question, raw_request):
    raw_request["calculationContext"] = {"kind": "NON_CALCULATION"}
    request = GenerationRequest.model_validate(raw_request)
    _, checks = validate_candidate(raw_question, request)
    assert checks.calculation == "NOT_RUN"


def test_trusted_calculation_parameters_must_still_match_the_question(raw_question, raw_request):
    raw_request["calculationContext"]["principal"] = 2000000
    request = GenerationRequest.model_validate(raw_request)
    _, checks = validate_candidate(raw_question, request)
    assert checks.calculation == "ERROR"


def test_two_differently_formatted_correct_amounts_are_not_a_unique_answer(
    raw_question, request_model
):
    raw_question["choices"][0]["text"] = "1102500원"
    _, checks = validate_candidate(raw_question, request_model)
    assert checks.calculation == "FAIL"


@pytest.mark.parametrize(
    "mutation",
    ["unique_without_answer", "multiple_with_answer", "duplicate_supported", "invented_outcome"],
)
def test_blind_result_contradictions_are_invalid(blind_pass, mutation):
    if mutation == "unique_without_answer":
        blind_pass["independentChoiceNo"] = None
    elif mutation == "multiple_with_answer":
        blind_pass["outcome"] = "MULTIPLE_ANSWERS"
        blind_pass["supportedChoiceNos"] = [1, 2]
    elif mutation == "duplicate_supported":
        blind_pass.update(
            outcome="MULTIPLE_ANSWERS", independentChoiceNo=None, supportedChoiceNos=[2, 2]
        )
    else:
        blind_pass["outcome"] = "CERTAIN"
    with pytest.raises(ValidationError):
        BlindResult.model_validate(blind_pass)


def test_content_approval_cannot_contain_issues(content_pass):
    content_pass["issues"] = [
        {
            "code": "ANSWER_MISMATCH",
            "field": "candidate.correctChoiceNo",
            "message": "정답 불일치",
            "suggestion": "근거를 재확인하세요.",
        }
    ]
    with pytest.raises(ValidationError):
        ContentResult.model_validate(content_pass)


def test_example_request_is_not_changed_by_question_validation(raw_question, request_model):
    before = copy.deepcopy(request_model.model_dump())
    validate_candidate(raw_question, request_model)
    assert request_model.model_dump() == before
