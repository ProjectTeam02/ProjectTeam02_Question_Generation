from __future__ import annotations

import os

from question_generation.evidence import InlineEvidenceProvider, SnapshotQuestionBank
from question_generation.llm import JsonCompletionClient
from question_generation.service import QuestionGenerationService
from question_generation.workflow.ports import WorkflowDependencies, WorkflowPolicy
from schemas.question_generation import BlindResult, ContentResult, GeneratorOutput, Question
from pydantic import Field


class StructuredGeneratorOutput(GeneratorOutput):
    questions: list[Question] = Field(max_length=10)


def _number(name, default, converter):
    try:
        return converter(os.getenv(name, default))
    except (ValueError, TypeError):
        raise ValueError(f"Invalid numeric configuration: {name}") from None


def service_from_environment() -> QuestionGenerationService:
    required = ("LLM_API_KEY", "LLM_BASE_URL", "QG_MODEL", "QV1_MODEL", "QV2_MODEL")
    missing = [name for name in required if not os.environ.get(name, "").strip()]
    if missing:
        raise ValueError("Missing configuration: " + ", ".join(missing))
    arguments = {
        "base_url": os.environ["LLM_BASE_URL"],
        "api_key": os.environ["LLM_API_KEY"],
        "timeout_seconds": _number("LLM_TIMEOUT_SECONDS", "120", float),
        "max_retries": _number("LLM_MAX_RETRIES", "0", int),
    }
    structured = os.getenv("LLM_USE_JSON_SCHEMA", "").lower() == "true"
    clients = [
        JsonCompletionClient(model=os.environ[key], role=role, **arguments,
                             response_schema=shape.model_json_schema() if structured else None)
        for key, role, shape in (
            ("QG_MODEL", "generator", StructuredGeneratorOutput),
            ("QV1_MODEL", "blind", BlindResult),
            ("QV2_MODEL", "content", ContentResult),
        )
    ]
    return QuestionGenerationService(
        WorkflowDependencies(InlineEvidenceProvider(), SnapshotQuestionBank(), *clients),
        WorkflowPolicy(
            max_revisions=_number("MAX_REVISIONS", "0", int),
            job_timeout_seconds=_number("JOB_TIMEOUT_SECONDS", "300", float),
        ),
    )
