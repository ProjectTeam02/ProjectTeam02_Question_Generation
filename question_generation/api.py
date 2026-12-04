from __future__ import annotations

import hmac
import os

from fastapi import FastAPI, Header, HTTPException

from question_generation.config import service_from_environment
from question_generation.service import QuestionGenerationService
from schemas.question_generation import GenerationRequest


def create_app(service: QuestionGenerationService | None = None) -> FastAPI:
    app = FastAPI(title="Leren Question Generation", version="0.1.0")

    @app.get("/health")
    async def health():
        return {"status": "ok", "contractVersion": "internal-1"}

    @app.post("/internal/v1/question-generation")
    async def generate(request: GenerationRequest, x_internal_api_key: str | None = Header(None)):
        expected = os.getenv("LEREN_INTERNAL_API_KEY", "")
        if not expected:
            raise HTTPException(503, "Internal API authentication is not configured")
        if not x_internal_api_key or not hmac.compare_digest(
            x_internal_api_key.encode("utf-8"), expected.encode("utf-8")
        ):
            raise HTTPException(401, "Invalid internal API key")
        try:
            current = service or service_from_environment()
        except ValueError:
            raise HTTPException(503, "Model configuration is incomplete") from None
        return await current.generate(request)

    return app
