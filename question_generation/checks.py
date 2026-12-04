"""Pure structural, official-list and deterministic calculation validation."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from typing import Any

from pydantic import ValidationError

from question_generation.calculation import check_calculation
from schemas.question_generation import (
    BlindResult,
    CheckIssue,
    CodeChecks,
    GenerationRequest,
    Question,
    SourceDocument,
)


def normalize_text(value: str) -> str:
    """Comparison only; never rewrite the original stored question/objective."""
    return " ".join(unicodedata.normalize("NFC", value).split()).casefold()


def _issue(code: str, field: str, message: str, suggestion: str) -> CheckIssue:
    return CheckIssue(code=code, field=field, message=message, suggestion=suggestion)


def validate_candidate(
    raw: dict[str, Any], request: GenerationRequest
) -> tuple[Question | None, CodeChecks]:
    try:
        question = Question.model_validate(raw)
    except ValidationError as error:
        issues = [
            _issue(
                "SCHEMA_VIOLATION",
                "candidate." + ".".join(map(str, item["loc"])),
                str(item["msg"])[:500],
                "JSON 3.0의 필드·번호·개수·길이와 조건부 규칙을 지키세요.",
            )
            for item in error.errors(include_input=False, include_context=False)[:30]
        ]
        return None, CodeChecks(
            structure="FAIL", officialValues="NOT_RUN", calculation="NOT_RUN", issues=issues
        )

    issues: list[CheckIssue] = []
    comparisons = [
        (
            question.conceptCode == request.conceptCode,
            "candidate.conceptCode",
            "개념 코드가 요청과 다릅니다.",
        ),
        (
            question.conceptVersion == request.conceptVersion,
            "candidate.conceptVersion",
            "개념 버전이 요청과 다릅니다.",
        ),
        (
            question.learningObjective in request.learningObjectives,
            "candidate.learningObjective",
            "학습목표가 요청의 공식 문구와 일치하지 않습니다.",
        ),
    ]
    for valid, field, message in comparisons:
        if not valid:
            issues.append(
                _issue(
                    "OFFICIAL_VALUE_MISMATCH",
                    field,
                    message,
                    "요청에서 제공한 값을 그대로 사용하세요.",
                )
            )
    constraints = request.generationConstraints
    if constraints is not None:
        for valid, field in (
            (question.questionCategory == constraints.questionCategory, "questionCategory"),
            (question.correctChoiceNo == constraints.correctChoiceNo, "correctChoiceNo"),
        ):
            if not valid:
                issues.append(
                    _issue(
                        "GENERATION_CONSTRAINT_MISMATCH",
                        "candidate." + field,
                        "문항이 요청한 출제 유형 또는 정답 위치와 다릅니다.",
                        "선택지와 피드백의 대응을 유지하면서 출제 조건을 정확히 따르세요.",
                    )
                )
    available = {
        source.sourceId
        for source in request.sourceDocuments
        if source.approved and source.sourceId in request.allowedSourceIds
    }
    if not set(question.sourceIds).issubset(available):
        issues.append(
            _issue(
                "OFFICIAL_VALUE_MISMATCH",
                "candidate.sourceIds",
                "요청에서 허용하고 승인 본문이 제공된 출처가 아닙니다.",
                "현재 요청의 허용 목록과 승인 원문에 실제로 존재하는 sourceId만 사용하세요.",
            )
        )
    allowed_codes = {definition.code for definition in request.misconceptionDefinitions}
    for choice in question.choices:
        if (
            choice.choiceNo != question.correctChoiceNo
            and choice.misconceptionType not in allowed_codes
        ):
            issues.append(
                _issue(
                    "OFFICIAL_VALUE_MISMATCH",
                    f"candidate.choices[choiceNo={choice.choiceNo}].misconceptionType",
                    "오답의 오개념 코드가 요청의 허용 목록에 없습니다.",
                    "해당 오답을 설명할 수 있는 공식 코드만 사용하세요.",
                )
            )
    official_status = "FAIL" if issues else "PASS"
    if issues:
        return question, CodeChecks(
            structure="PASS", officialValues=official_status, calculation="NOT_RUN", issues=issues
        )
    calculation_goal = re.search(
        r"(?:계산|산출)\s*(?:한다|할\s*수\s*있다)|"
        r"(?:원리금|이자액|금액|미래\s*가치|현재\s*가치|수익률).{0,30}구한다",
        question.learningObjective,
    )
    if request.calculationContext.kind == "NON_CALCULATION" and calculation_goal:
        return question, CodeChecks(
            structure="PASS",
            officialValues="PASS",
            calculation="NOT_RUN",
            issues=[
                _issue(
                    "CALCULATION_OBJECTIVE_REQUIRES_CHECK",
                    "candidate.learningObjective",
                    "수치 산출을 평가하는 학습목표인데 지원 계산 조건이 지정되지 않았습니다.",
                    "등록된 계산 조건을 지정하거나 비계산 학습목표를 선택하세요.",
                )
            ],
        )
    calculation_status, calculation_issues = check_calculation(question, request.calculationContext)
    return question, CodeChecks(
        structure="PASS",
        officialValues="PASS",
        calculation=calculation_status,
        issues=calculation_issues,
    )


def validate_blind_sources(
    result: BlindResult, documents: Sequence[SourceDocument]
) -> list[CheckIssue]:
    allowed = {document.sourceId for document in documents if document.approved}
    if not set(result.sourceIds).issubset(allowed):
        return [
            _issue(
                "VALIDATOR_SOURCE_NOT_ALLOWED",
                "blindResult.sourceIds",
                "독립 풀이가 입력에 제공되지 않은 승인 출처를 반환했습니다.",
                "제공된 승인 원문 sourceId만 사용하도록 독립 풀이를 다시 실행하세요.",
            )
        ]
    return []
