from typing import Any, TypedDict


class QuestionWorkflowState(TypedDict, total=False):
    job_id: str
    request: dict[str, Any]
    documents: list[dict[str, Any]]
    raw_questions: list[dict[str, Any]]
    validation_only: bool
    index: int
    revisions: dict[str, int]
    code_checks: dict[str, Any] | None
    blind_result: dict[str, Any] | None
    content_result: dict[str, Any] | None
    issues: list[dict[str, Any]]
    failure: dict[str, Any] | None
    route: str
    supplements: int
    final_validations: dict[str, dict[str, Any]]
    validation_history: list[dict[str, Any]]
    model_calls: list[dict[str, Any]]
    duplicate_check: str
    result: dict[str, Any]
