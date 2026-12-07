"""Question JSON 3.0 and explicitly separate internal workflow contracts.

No field performs a zero-based/one-based conversion. Strings retain their
original spelling so official objectives and codes can be compared exactly.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

ChoiceNo = Annotated[StrictInt, Field(ge=1, le=4)]
PositiveVersion = Annotated[StrictInt, Field(ge=1)]
CheckStatus = Literal["PASS", "FAIL", "NOT_RUN", "ERROR"]
CalculationStatus = Literal["PASS", "FAIL", "NOT_RUN", "ERROR", "NOT_APPLICABLE"]
BlindOutcome = Literal[
    "UNIQUE_ANSWER",
    "MULTIPLE_ANSWERS",
    "NO_VALID_ANSWER",
    "AMBIGUOUS_CONDITIONS",
    "INSUFFICIENT_EVIDENCE",
    "CONFLICTING_EVIDENCE",
    "INVALID_INPUT",
]
ContentIssueCode = Literal[
    "VALIDATION_CONTEXT_INVALID",
    "CHECK_NOT_COMPLETED",
    "SCHEMA_VIOLATION",
    "OFFICIAL_VALUE_MISMATCH",
    "ANSWER_MISMATCH",
    "MULTIPLE_ANSWERS",
    "NO_VALID_ANSWER",
    "AMBIGUOUS_CONDITIONS",
    "CALCULATION_ERROR",
    "EXPLANATION_MISMATCH",
    "KEY_POINT_ERROR",
    "INSUFFICIENT_EVIDENCE",
    "CONFLICTING_EVIDENCE",
    "SOURCE_NOT_SUPPORTING",
    "OBJECTIVE_MISMATCH",
    "DISTRACTOR_QUALITY",
    "FEEDBACK_MISMATCH",
    "MISCONCEPTION_MISMATCH",
    "DIFFICULTY_MISMATCH",
    "CATEGORY_MISMATCH",
    "DUPLICATE_CONTENT",
    "UNCLEAR_WORDING",
    "OTHER_CONTENT_ISSUE",
]


def _normalized(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).split()).casefold()


def _unique(values: list[str], field: str) -> list[str]:
    if any(not value.strip() for value in values):
        raise ValueError(f"{field} cannot contain blank strings")
    if len(values) != len(set(values)):
        raise ValueError(f"{field} cannot contain duplicate values")
    return values


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, validate_assignment=True)


class Choice(ContractModel):
    choiceNo: ChoiceNo
    text: str = Field(min_length=1, max_length=500)
    feedbackText: str = Field(max_length=255)
    misconceptionType: str | None

    @field_validator("text")
    @classmethod
    def text_is_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("choice text cannot be blank")
        return value

    @field_validator("misconceptionType")
    @classmethod
    def code_is_not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("misconceptionType must be a code or null")
        return value


class Question(ContractModel):
    schemaVersion: Literal["3.0"]
    conceptCode: str = Field(min_length=1)
    conceptVersion: PositiveVersion
    questionType: Literal["MULTIPLE_CHOICE"]
    questionCategory: Literal["CONCEPT", "COMPARISON", "SCENARIO", "APPLICATION"]
    question: str = Field(min_length=10, max_length=2000)
    choices: list[Choice] = Field(min_length=4, max_length=4)
    correctChoiceNo: ChoiceNo
    explanation: str = Field(min_length=10, max_length=3000)
    keyPoint: str = Field(max_length=255)
    learningObjective: str = Field(min_length=1)
    sourceIds: list[str] = Field(min_length=1, max_length=10)

    @field_validator("conceptCode", "question", "explanation", "learningObjective")
    @classmethod
    def required_text_is_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("required text cannot be blank")
        return value

    @field_validator("sourceIds")
    @classmethod
    def unique_sources(cls, value: list[str]) -> list[str]:
        return _unique(value, "sourceIds")

    @model_validator(mode="after")
    def choice_invariants(self) -> Question:
        if {choice.choiceNo for choice in self.choices} != {1, 2, 3, 4}:
            raise ValueError("choiceNo must contain 1, 2, 3, 4 exactly once")
        texts = [_normalized(choice.text) for choice in self.choices]
        if len(texts) != len(set(texts)):
            raise ValueError("choice text must be distinct after NFC/whitespace normalization")
        for choice in self.choices:
            if choice.choiceNo == self.correctChoiceNo:
                if choice.misconceptionType is not None:
                    raise ValueError("the correct choice must have misconceptionType=null")
            elif choice.misconceptionType is None:
                raise ValueError("every wrong choice must have a misconceptionType code")
        return self


class MisconceptionDefinition(ContractModel):
    code: str = Field(min_length=1, max_length=255)
    description: str = Field(min_length=1, max_length=2000)

    @field_validator("code", "description")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("misconception definition cannot be blank")
        return value


class SourceDocument(ContractModel):
    sourceId: str = Field(min_length=1, max_length=255)
    documentId: str = Field(min_length=1, max_length=255)
    documentVersion: str = Field(min_length=1, max_length=255)
    text: str = Field(min_length=1, max_length=100000)
    approved: bool = True

    @field_validator("sourceId", "documentId", "documentVersion", "text")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("source fields cannot be blank")
        return value


class ExistingQuestion(ContractModel):
    questionId: str = Field(min_length=1)
    question: str = Field(min_length=1, max_length=2000)


class BankSnapshot(ContractModel):
    complete: bool
    questions: list[ExistingQuestion]

    @model_validator(mode="after")
    def unique_identifiers(self) -> BankSnapshot:
        ids = [item.questionId for item in self.questions]
        if len(ids) != len(set(ids)):
            raise ValueError("bank snapshot questionId values must be unique")
        return self


class CalculationContext(ContractModel):
    """Trusted internal scenario data, never part of a generated Question."""

    kind: Literal["NON_CALCULATION", "COMPOUND_FUTURE_VALUE"] = "NON_CALCULATION"
    expectedQuestion: str | None = Field(default=None, min_length=10, max_length=2000)
    principal: Annotated[StrictInt, Field(gt=0, le=1_000_000_000_000)] | None = None
    annualRate: str | None = Field(default=None, max_length=32)
    years: Annotated[StrictInt, Field(ge=1, le=100)] | None = None

    @field_validator("annualRate")
    @classmethod
    def bounded_decimal_rate(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(
            r"(?:0(?:\.[0-9]{1,10})?|1(?:\.0{1,10})?)", value
        ):
            raise ValueError(
                "annualRate must be a finite decimal string between 0 and 1 "
                "(up to 10 decimal places)"
            )
        return value

    @model_validator(mode="after")
    def unused_parameters(self) -> CalculationContext:
        if self.kind == "NON_CALCULATION" and any(
            value is not None
            for value in (self.expectedQuestion, self.principal, self.annualRate, self.years)
        ):
            raise ValueError("NON_CALCULATION cannot carry calculation parameters")
        return self


class GenerationConstraints(ContractModel):
    """Optional authoring constraints; never part of the public Question JSON."""

    questionCategory: Literal["CONCEPT", "COMPARISON", "SCENARIO", "APPLICATION"]
    correctChoiceNo: ChoiceNo
    guidance: str = Field(min_length=1, max_length=3000)
    qualitativeOnly: bool = False


class GenerationRequest(ContractModel):
    """Local implementation input; the final Node HTTP DTO remains separate."""

    conceptCode: str = Field(min_length=1, max_length=255)
    conceptVersion: PositiveVersion
    topic: str = Field(min_length=1, max_length=255)
    difficulty: Literal["EASY", "MEDIUM", "HARD"]
    questionCount: Annotated[StrictInt, Field(ge=1, le=10)]
    learningObjectives: list[str] = Field(min_length=1, max_length=100)
    allowedSourceIds: list[str] = Field(min_length=1, max_length=10)
    sourceDocuments: list[SourceDocument] = Field(max_length=100)
    misconceptionDefinitions: list[MisconceptionDefinition] = Field(max_length=100)
    bankSnapshot: BankSnapshot | None = None
    calculationContext: CalculationContext = Field(default_factory=CalculationContext)
    generationConstraints: GenerationConstraints | None = None

    @field_validator("conceptCode", "topic")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("request text cannot be blank")
        return value

    @field_validator("learningObjectives", "allowedSourceIds")
    @classmethod
    def unique_values(cls, value: list[str], info: Any) -> list[str]:
        return _unique(value, info.field_name)

    @model_validator(mode="after")
    def unique_registries(self) -> GenerationRequest:
        ids = [source.sourceId for source in self.sourceDocuments]
        if len(ids) != len(set(ids)):
            raise ValueError("sourceDocuments sourceId values must be unique")
        codes = [item.code for item in self.misconceptionDefinitions]
        if len(codes) != len(set(codes)):
            raise ValueError("misconceptionDefinitions code values must be unique")
        return self


class GenerationError(ContractModel):
    code: Literal[
        "INSUFFICIENT_EVIDENCE",
        "CONFLICTING_EVIDENCE",
        "NO_APPLICABLE_MISCONCEPTION",
        "GENERATION_FAILED",
    ]
    message: str = Field(min_length=1, max_length=1000)


class GeneratorOutput(ContractModel):
    status: Literal["SUCCESS", "FAILED"]
    # Validate items separately so a repairable item does not become a wrapper error.
    questions: list[dict[str, Any]] = Field(max_length=10)
    error: GenerationError | None

    @model_validator(mode="after")
    def status_invariants(self) -> GeneratorOutput:
        if self.status == "SUCCESS" and (not self.questions or self.error is not None):
            raise ValueError("SUCCESS requires questions and error=null")
        if self.status == "FAILED" and (self.questions or self.error is None):
            raise ValueError("FAILED requires questions=[] and an error")
        return self


class BlindResult(ContractModel):
    outcome: BlindOutcome
    independentChoiceNo: ChoiceNo | None
    supportedChoiceNos: list[ChoiceNo] = Field(max_length=4)
    justification: str = Field(min_length=1, max_length=1000)
    sourceIds: list[str] = Field(max_length=10)

    @field_validator("sourceIds")
    @classmethod
    def unique_sources(cls, value: list[str]) -> list[str]:
        return _unique(value, "sourceIds")

    @model_validator(mode="after")
    def outcome_invariants(self) -> BlindResult:
        if self.supportedChoiceNos != sorted(set(self.supportedChoiceNos)):
            raise ValueError("supportedChoiceNos must be unique and sorted")
        if self.outcome == "UNIQUE_ANSWER":
            if self.independentChoiceNo is None or self.supportedChoiceNos != [
                self.independentChoiceNo
            ]:
                raise ValueError("UNIQUE_ANSWER requires exactly its independentChoiceNo")
        else:
            if self.independentChoiceNo is not None:
                raise ValueError("non-unique outcomes require independentChoiceNo=null")
            if self.outcome == "MULTIPLE_ANSWERS":
                if len(self.supportedChoiceNos) < 2:
                    raise ValueError("MULTIPLE_ANSWERS requires at least two supported choices")
            elif self.supportedChoiceNos:
                raise ValueError("this outcome requires supportedChoiceNos=[]")
        if (
            self.outcome in {"UNIQUE_ANSWER", "MULTIPLE_ANSWERS", "NO_VALID_ANSWER"}
            and not self.sourceIds
        ):
            raise ValueError("decisive answer outcomes require at least one sourceId")
        if not self.justification.strip():
            raise ValueError("justification cannot be blank")
        return self


class ValidationIssue(ContractModel):
    code: ContentIssueCode
    field: str = Field(min_length=1, max_length=255)
    message: str = Field(min_length=1, max_length=500)
    suggestion: str = Field(min_length=1, max_length=500)


class ContentResult(ContractModel):
    decision: Literal["APPROVE", "REVISE", "REJECT"]
    issues: list[ValidationIssue] = Field(max_length=100)
    feedback: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def decision_invariants(self) -> ContentResult:
        if (self.decision == "APPROVE") != (not self.issues):
            raise ValueError("APPROVE requires no issues; REVISE/REJECT require issues")
        if not self.feedback.strip():
            raise ValueError("feedback cannot be blank")
        return self


class CheckIssue(ContractModel):
    code: str = Field(min_length=1, max_length=255)
    field: str = Field(min_length=1, max_length=255)
    message: str = Field(min_length=1, max_length=500)
    suggestion: str = Field(min_length=1, max_length=500)


class CodeChecks(ContractModel):
    structure: CheckStatus
    officialValues: CheckStatus
    calculation: CalculationStatus
    issues: list[CheckIssue] = Field(default_factory=list)
