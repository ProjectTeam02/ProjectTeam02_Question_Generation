from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any, Protocol

from schemas.question_generation import (
    ExistingQuestion,
    GenerationRequest,
    Question,
    SourceDocument,
)


class JsonCompletionPort(Protocol):
    async def complete_json(
        self, *, system_prompt: str, user_payload: dict[str, Any]
    ) -> dict[str, Any] | str: ...


class EvidencePort(Protocol):
    async def load(self, request: GenerationRequest) -> list[SourceDocument]: ...

    async def supplement(
        self, request: GenerationRequest, current: list[SourceDocument]
    ) -> list[SourceDocument]: ...


class QuestionBankPort(Protocol):
    async def find_similar(
        self, question: Question, request: GenerationRequest
    ) -> list[ExistingQuestion]: ...

    async def is_duplicate(self, question: Question, request: GenerationRequest) -> bool: ...


@dataclass(frozen=True)
class WorkflowPolicy:
    max_revisions: int = 0
    max_evidence_supplements: int = 0
    job_timeout_seconds: float = 300.0
    max_evidence_characters: int = 40_000

    def __post_init__(self) -> None:
        for value in (self.max_revisions, self.max_evidence_supplements):
            if type(value) is not int or not 0 <= value <= 3:
                raise ValueError("Revision and supplement limits must be integers from 0 to 3")
        if (
            type(self.job_timeout_seconds) not in {int, float}
            or not isfinite(self.job_timeout_seconds)
            or self.job_timeout_seconds <= 0
            or type(self.max_evidence_characters) is not int
            or self.max_evidence_characters < 1
        ):
            raise ValueError("Timeout and evidence limit must be positive")


@dataclass(frozen=True)
class WorkflowDependencies:
    evidence: EvidencePort
    question_bank: QuestionBankPort
    generator: JsonCompletionPort
    blind_solver: JsonCompletionPort
    content_validator: JsonCompletionPort
