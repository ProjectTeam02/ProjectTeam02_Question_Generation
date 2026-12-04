"""Read-only approved evidence and complete local question-bank snapshots."""

from __future__ import annotations

import re

from question_generation.checks import normalize_text
from schemas.question_generation import (
    ExistingQuestion,
    GenerationRequest,
    Question,
    SourceDocument,
)


class EvidenceError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class BankLookupError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class InlineEvidenceProvider:
    """Use only request-provided, approved sources; no web or database writes."""

    async def load(self, request: GenerationRequest) -> list[SourceDocument]:
        return self._validate(request, request.sourceDocuments, allow_empty=False)

    async def supplement(
        self, request: GenerationRequest, current: list[SourceDocument]
    ) -> list[SourceDocument]:
        """Extension point for a bounded approved registry adapter.

        The inline implementation has no extra material to retrieve. A custom
        adapter must keep the same request allowlist; newly discovered sources
        require Node to update that allowlist before another generation job.
        """
        self._validate(request, current, allow_empty=True)
        return []

    @staticmethod
    def _validate(
        request: GenerationRequest,
        documents: list[SourceDocument],
        *,
        allow_empty: bool,
    ) -> list[SourceDocument]:
        if not documents and not allow_empty:
            raise EvidenceError("INSUFFICIENT_EVIDENCE", "No approved source text was provided.")
        if len(documents) > 10:
            raise EvidenceError("EVIDENCE_LIMIT_EXCEEDED", "At most ten sources are supported.")
        allowed = set(request.allowedSourceIds)
        seen: dict[str, SourceDocument] = {}
        for document in documents:
            if document.sourceId not in allowed:
                raise EvidenceError(
                    "EVIDENCE_NOT_ALLOWED", "A source is outside this request's allowed source IDs."
                )
            if document.approved is not True:
                raise EvidenceError("EVIDENCE_NOT_APPROVED", "A source is not approved for use.")
            if not document.text.strip():
                raise EvidenceError("INSUFFICIENT_EVIDENCE", "A source has no usable text.")
            previous = seen.get(document.sourceId)
            if previous is not None:
                conflict = (
                    previous.documentId != document.documentId
                    or previous.documentVersion != document.documentVersion
                    or previous.text != document.text
                )
                raise EvidenceError(
                    "CONFLICTING_EVIDENCE" if conflict else "DUPLICATE_EVIDENCE",
                    "A source ID was supplied more than once with conflicting data."
                    if conflict
                    else "A source ID was supplied more than once.",
                )
            seen[document.sourceId] = document
        return [document.model_copy(deep=True) for document in documents]


class SnapshotQuestionBank:
    """Check an explicitly complete request snapshot without owning a DB.

    Duplicate blocking covers normalized exact text. Similarity ranking only
    selects bounded candidates for the LLM's content review; it is not a claim
    that all semantic duplicates in an external live bank have been ruled out.
    """

    def __init__(self, *, candidate_limit: int = 10) -> None:
        if type(candidate_limit) is not int or not 1 <= candidate_limit <= 50:
            raise ValueError("candidate_limit must be between 1 and 50")
        self.candidate_limit = candidate_limit

    @staticmethod
    def _questions(request: GenerationRequest) -> list[ExistingQuestion]:
        snapshot = request.bankSnapshot
        if snapshot is None or snapshot.complete is not True:
            raise BankLookupError(
                "DUPLICATE_CHECK_INCOMPLETE", "A complete question-bank snapshot is required."
            )
        return snapshot.questions

    async def is_duplicate(self, question: Question, request: GenerationRequest) -> bool:
        target = normalize_text(question.question)
        return any(
            normalize_text(existing.question) == target for existing in self._questions(request)
        )

    async def find_similar(
        self, question: Question, request: GenerationRequest
    ) -> list[ExistingQuestion]:
        target = normalize_text(question.question)
        target_tokens = set(re.findall(r"[0-9a-z가-힣]+", target))
        ranked: list[tuple[float, int, ExistingQuestion]] = []
        for index, existing in enumerate(self._questions(request)):
            normalized = normalize_text(existing.question)
            if normalized == target:
                ranked.append((1.0, index, existing))
                continue
            tokens = set(re.findall(r"[0-9a-z가-힣]+", normalized))
            union = target_tokens | tokens
            score = len(target_tokens & tokens) / len(union) if union else 0.0
            if score >= 0.25:
                ranked.append((score, index, existing))
        ranked.sort(key=lambda value: (-value[0], value[1]))
        return [entry.model_copy(deep=True) for _, _, entry in ranked[: self.candidate_limit]]
