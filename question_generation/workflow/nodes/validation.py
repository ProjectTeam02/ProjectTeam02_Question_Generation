from question_generation.checks import validate_blind_sources, validate_candidate
from question_generation.workflow.blind_input import build_blind_input
from question_generation.workflow.nodes.common import failure, invoke, snapshot
from question_generation.workflow.ports import WorkflowDependencies
from question_generation.workflow.prompts import (
    BLIND_VALIDATION_SYSTEM_PROMPT,
    CONTENT_VALIDATION_SYSTEM_PROMPT,
)
from question_generation.workflow.state import QuestionWorkflowState
from schemas.question_generation import (
    BlindResult,
    ContentResult,
    GenerationRequest,
    Question,
    SourceDocument,
)


def _issue(code: str, field: str, message: str) -> dict:
    return {
        "code": code,
        "field": field,
        "message": message,
        "suggestion": "문항과 승인 근거를 확인하고 완성된 문항을 다시 생성하세요.",
    }


def validation_nodes(dependencies: WorkflowDependencies):
    async def check_code(state: QuestionWorkflowState):
        request = GenerationRequest.model_validate(state["request"])
        question, checks = validate_candidate(state["raw_questions"][state["index"]], request)
        data = checks.model_dump(mode="json")
        temporary = {**state, "code_checks": data, "blind_result": None, "content_result": None}
        update = {
            "code_checks": data,
            "blind_result": None,
            "content_result": None,
            "issues": data["issues"],
        }
        qualitative_retry = (request.generationConstraints is not None
                             and request.generationConstraints.qualitativeOnly
                             and any(issue.code == "CALCULATION_CHECK_NOT_SUPPORTED" for issue in checks.issues))
        if (
            checks.structure != "PASS"
            or checks.officialValues != "PASS"
            or checks.calculation == "FAIL"
            or qualitative_retry
        ):
            return {
                **update,
                "route": "revise",
                "validation_history": [*state["validation_history"], snapshot(temporary)],
            }
        if checks.calculation not in {"PASS", "NOT_APPLICABLE"}:
            return {
                **update,
                "failure": failure(
                    "CALCULATION_CHECK_INCOMPLETE",
                    "The required calculation check did not complete",
                    state["index"],
                ),
                "validation_history": [*state["validation_history"], snapshot(temporary)],
            }
        assert question is not None
        return {**update, "route": "blind"}

    async def blind(state: QuestionWorkflowState):
        question = Question.model_validate(state["raw_questions"][state["index"]])
        documents = [SourceDocument.model_validate(doc) for doc in state["documents"]]
        response, error, calls = await invoke(
            dependencies.blind_solver,
            "blind",
            BLIND_VALIDATION_SYSTEM_PROMPT,
            build_blind_input(question, documents),
            BlindResult,
            state,
        )
        if error:
            return {"failure": error, "model_calls": calls}
        assert isinstance(response, BlindResult)
        source_issues = validate_blind_sources(response, documents)
        if source_issues:
            return {
                "failure": failure(
                    "MODEL_INVALID_RESPONSE",
                    "Blind solver returned an unprovided source",
                    state["index"],
                ),
                "model_calls": calls,
            }
        data = response.model_dump(mode="json")
        update = {"blind_result": data, "model_calls": calls}
        blocked = {"INVALID_INPUT", "INSUFFICIENT_EVIDENCE", "CONFLICTING_EVIDENCE"}
        if response.outcome in blocked:
            temporary = {**state, **update}
            return {
                **update,
                "failure": failure(
                    response.outcome, "Independent solving could not complete", state["index"]
                ),
                "validation_history": [*state["validation_history"], snapshot(temporary)],
            }
        return {**update, "route": "content"}

    async def content(state: QuestionWorkflowState):
        request = GenerationRequest.model_validate(state["request"])
        question = Question.model_validate(state["raw_questions"][state["index"]])
        try:
            existing = await dependencies.question_bank.find_similar(question, request)
        except Exception as exc:
            return {
                "failure": failure(
                    getattr(exc, "code", "DUPLICATE_CHECK_FAILED"),
                    "Question-bank lookup did not complete",
                    state["index"],
                )
            }
        context = {
            "conceptCode": request.conceptCode,
            "conceptVersion": request.conceptVersion,
            "learningObjectives": request.learningObjectives,
            "difficulty": request.difficulty,
            "misconceptionDefinitions": [
                item.model_dump() for item in request.misconceptionDefinitions
            ],
        }
        if request.generationConstraints is not None:
            context["generationConstraints"] = request.generationConstraints.model_dump(mode="json")
        payload = {
            "requestContext": context,
            "candidate": question.model_dump(mode="json"),
            "referenceMaterials": state["documents"],
            "blindResult": state["blind_result"],
            "codeChecks": state["code_checks"],
            "existingQuestions": [item.model_dump(mode="json") for item in existing],
        }
        response, error, calls = await invoke(
            dependencies.content_validator,
            "content",
            CONTENT_VALIDATION_SYSTEM_PROMPT,
            payload,
            ContentResult,
            state,
        )
        if error:
            return {"failure": error, "model_calls": calls}
        assert isinstance(response, ContentResult)
        data = response.model_dump(mode="json")
        update = {"content_result": data, "model_calls": calls}
        temporary = {**state, **update}
        update["validation_history"] = [*state["validation_history"], snapshot(temporary)]
        if response.decision == "REJECT":
            return {
                **update,
                "failure": failure(
                    "CONTENT_REJECTED", "Content validator rejected the candidate", state["index"]
                ),
            }
        issues = [issue.model_dump() for issue in response.issues]
        independent = BlindResult.model_validate(state["blind_result"])
        if (
            independent.outcome != "UNIQUE_ANSWER"
            or independent.independentChoiceNo != question.correctChoiceNo
        ):
            issues.append(
                _issue(
                    "ANSWER_MISMATCH",
                    "candidate.correctChoiceNo",
                    "생성 답이 독립 풀이의 유일한 정답과 일치하지 않습니다.",
                )
            )
        if response.decision == "REVISE" or issues:
            return {**update, "issues": issues, "route": "revise"}
        return {**update, "issues": [], "route": "advance"}

    return check_code, blind, content
