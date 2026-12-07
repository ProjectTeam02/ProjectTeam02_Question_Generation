from __future__ import annotations

import hmac
import logging
import os

from fastapi import FastAPI, Header, HTTPException

from question_generation.config import service_from_environment
from question_generation.learner_review import (
    LearnerReviewRequest,
    generate_review_questions,
    verify_review_manifest,
)
from question_generation.service import QuestionGenerationService
from schemas.question_generation import GenerationRequest

logger = logging.getLogger(__name__)


def create_app(service: QuestionGenerationService | None = None) -> FastAPI:
    app = FastAPI(title="Leren Question Generation", version="0.1.0")

    @app.get("/health")
    async def health():
        return {"status": "ok", "contractVersion": "internal-1"}

    def require_internal_key(x_internal_api_key):
        expected = os.getenv("LEREN_INTERNAL_API_KEY", "")
        if not expected:
            raise HTTPException(503, "Internal API authentication is not configured")
        if not x_internal_api_key or not hmac.compare_digest(
            x_internal_api_key.encode("utf-8"), expected.encode("utf-8")
        ):
            raise HTTPException(401, "Invalid internal API key")

    def generation_service():
        try:
            return service or service_from_environment()
        except ValueError:
            raise HTTPException(503, "Model configuration is incomplete") from None

    @app.get("/ready")
    async def ready():
        # 유료 모델 호출 전에 운영 키, 모델 설정, 승인 원문의 배치를 확인합니다.
        if not os.getenv("LEREN_INTERNAL_API_KEY", "").strip():
            raise HTTPException(503, "Internal API authentication is not configured")
        generation_service()
        try:
            verify_review_manifest(os.getenv("LEREN_REVIEW_SOURCE_MANIFEST", ""))
        except (OSError, ValueError, KeyError, TypeError):
            raise HTTPException(503, "Approved review sources are unavailable") from None
        return {"status": "ready", "contractVersion": "internal-1"}

    @app.post("/internal/v1/question-generation")
    async def generate(request: GenerationRequest, x_internal_api_key: str | None = Header(None)):
        require_internal_key(x_internal_api_key)
        return await generation_service().generate(request)

    @app.post("/internal/v1/review-reserve-generation")
    async def generate_review(request: LearnerReviewRequest, x_internal_api_key: str | None = Header(None)):
        require_internal_key(x_internal_api_key)
        manifest = os.getenv("LEREN_REVIEW_SOURCE_MANIFEST")
        if not manifest:
            raise HTTPException(503, "Approved review source manifest is not configured")
        try:
            return await generate_review_questions(generation_service(), request, manifest)
        except (OSError, ValueError, KeyError, TypeError) as error:
            # 원문이나 인증 설정을 응답에 포함하지 않습니다.
            logger.warning("Review generation input unavailable request=%s type=%s",
                           request.requestId, type(error).__name__)
            return {"requestId": str(request.requestId), "conceptId": str(request.concept.conceptId), "status": "FAILED"}

    return app
