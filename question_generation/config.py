from __future__ import annotations

import os

from question_generation.evidence import InlineEvidenceProvider, SnapshotQuestionBank
from question_generation.llm import JsonCompletionClient
from question_generation.service import QuestionGenerationService
from question_generation.workflow.ports import WorkflowDependencies, WorkflowPolicy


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
    clients = [
        JsonCompletionClient(model=os.environ[key], role=role, **arguments)
        for key, role in (
            ("QG_MODEL", "generator"),
            ("QV1_MODEL", "blind"),
            ("QV2_MODEL", "content"),
        )
    ]
    return QuestionGenerationService(
        WorkflowDependencies(InlineEvidenceProvider(), SnapshotQuestionBank(), *clients),
        WorkflowPolicy(
            max_revisions=_number("MAX_REVISIONS", "0", int),
            job_timeout_seconds=_number("JOB_TIMEOUT_SECONDS", "300", float),
        ),
    )
