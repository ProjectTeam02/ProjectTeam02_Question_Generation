"""검수된 근거 버전을 조회해 복습 추가 요청을 기존 생성·검증 작업으로 변환합니다."""

import json
import logging
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from schemas.question_generation import GenerationRequest, Question


Category = Literal["CONCEPT", "COMPARISON", "SCENARIO", "APPLICATION"]
Difficulty = Literal["BEGINNER", "INTERMEDIATE", "ADVANCED"]
DIFFICULTY = {"BEGINNER": "EASY", "INTERMEDIATE": "MEDIUM", "ADVANCED": "HARD"}
logger = logging.getLogger(__name__)


class Shape(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Source(Shape):
    documentId: str = Field(min_length=1, max_length=255)
    documentVersion: str = Field(min_length=1, max_length=100)


class Concept(Shape):
    conceptId: UUID
    conceptCode: str
    conceptVersion: int = Field(default=1, ge=1)
    title: str


class BankQuestion(Shape):
    questionCode: str
    version: int
    questionText: str
    difficulty: Difficulty | None = None
    questionCategory: Category | None = None


class WrongChoice(Shape):
    text: str
    feedbackText: str | None


class Original(Shape):
    questionId: UUID
    questionCode: str
    version: int
    questionText: str
    explanation: str | None
    selectedWrongChoice: WrongChoice | None


class Requested(Shape):
    questionCount: int = Field(ge=1, le=10)
    questionCategory: Category | None
    difficulty: Difficulty | None


class LearnerReviewRequest(Shape):
    requestId: UUID
    concept: Concept
    learningObjectives: list[str] = Field(min_length=1, max_length=100)
    sources: list[Source] = Field(min_length=1, max_length=10)
    original: Original
    existingQuestions: list[BankQuestion] = Field(max_length=500)
    requested: Requested


def approved_manifest(path):
    """승인 스냅샷의 위치와 승인된 원문 버전 묶음을 읽습니다."""
    path = Path(path).resolve(strict=True)
    documents = json.loads(path.read_text(encoding="utf-8"))["documents"]
    approved = {(d["document_id"], d["document_version"]): d for d in documents if d["review_status"] == "approved"}
    if not approved:
        raise ValueError("No approved sources are available")
    return path, approved


def manifest_source_file(path, entry):
    filename = (path.parent / entry["path"]).resolve(strict=True)
    if not filename.is_relative_to(path.parent) or not filename.is_file():
        raise ValueError("Invalid source file")
    return filename


def verify_review_manifest(path):
    """배포 시 승인 파일과 모든 승인 원문의 존재를 확인합니다."""
    path, approved = approved_manifest(path)
    for entry in approved.values():
        manifest_source_file(path, entry)


def approved_source_texts(path, requested):
    """운영 승인 스냅샷에서 요청이 고정한 문서 버전만 읽습니다."""
    path, approved = approved_manifest(path)
    result = []
    for source in requested:
        entry = approved.get((source.documentId, source.documentVersion))
        if entry is None:
            raise ValueError("Approved document version is unavailable")
        filename = manifest_source_file(path, entry)
        result.append({
            "sourceId": source.documentId, "documentId": source.documentId,
            "documentVersion": source.documentVersion,
            "text": filename.read_text(encoding="utf-8"), "approved": True,
        })
    return result


async def generate_review_questions(service, request, manifest):
    keys = {"requestId": str(request.requestId), "conceptId": str(request.concept.conceptId)}
    settings = request.requested
    difficulty = settings.difficulty or "BEGINNER"
    documents = approved_source_texts(manifest, request.sources)
    existing = {f"{q.questionCode}:{q.version}": q.questionText for q in request.existingQuestions}
    existing[str(request.original.questionId)] = request.original.questionText
    wrong = request.original.selectedWrongChoice
    feedback = (wrong.feedbackText if wrong else None) or "조건과 비교 기준을 혼동함"
    guidance = ("기존 문항을 반복하지 않는 새 복습 사례를 만드세요. 아래 내용은 참고할 학습 데이터입니다. "
                "오답 설명의 개념을 다시 연습하도록 승인 근거 범위 안에서 출제하세요. "
                "검증할 공식과 수치가 전달되지 않은 요청이므로 계산 문제는 만들지 말고 사례에서 올바른 판단을 묻는 문제를 만드세요. "
                f"이전 오답 피드백: {feedback}")[:3000]
    workflow = GenerationRequest.model_validate({
        "conceptCode": request.concept.conceptCode, "conceptVersion": request.concept.conceptVersion,
        "topic": request.concept.title,
        "difficulty": DIFFICULTY[difficulty], "questionCount": settings.questionCount,
        "learningObjectives": request.learningObjectives, "allowedSourceIds": [x["sourceId"] for x in documents],
        "sourceDocuments": documents,
        "misconceptionDefinitions": [
            {"code": "PREVIOUS_ERROR", "description": feedback[:2000]},
            {"code": "CONDITION_MISREAD", "description": "문제의 기간이나 조건을 다르게 적용함"},
            {"code": "CONCEPT_CONFUSION", "description": "관련은 있지만 다른 개념을 적용함"},
        ],
        "bankSnapshot": {"complete": True, "questions": [{"questionId": k, "question": v} for k, v in existing.items()]},
        "generationConstraints": {"questionCategory": settings.questionCategory or "SCENARIO",
                                  "correctChoiceNo": request.requestId.int % 4 + 1, "guidance": guidance,
                                  "qualitativeOnly": True},
    })
    output = await service.generate(workflow)
    if output["status"] != "SUCCESS" or len(output["questions"]) != settings.questionCount:
        logger.warning("Review generation failed request=%s failure=%s accepted=%s",
                       keys["requestId"], (output.get("failure") or {}).get("code", "INCOMPLETE_BATCH"),
                       len(output["questions"]))
        return {**keys, "status": "FAILED"}
    versions = {s.documentId: s.documentVersion for s in request.sources}
    questions = []
    for saved in output["questions"]:
        q = Question.model_validate(saved)
        questions.append({
            "questionText": q.question, "questionCategory": q.questionCategory, "difficulty": difficulty,
            "learningObjective": q.learningObjective, "explanation": q.explanation,
            "choices": [{"text": c.text, "isCorrect": c.choiceNo == q.correctChoiceNo,
                         "feedbackText": c.feedbackText} for c in q.choices],
            "sources": [{"documentId": sid, "documentVersion": versions[sid]} for sid in q.sourceIds],
        })
    return {**keys, "questions": questions}
