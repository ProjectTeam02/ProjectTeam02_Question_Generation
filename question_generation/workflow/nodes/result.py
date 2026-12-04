from question_generation.checks import normalize_text
from question_generation.workflow.nodes.common import failure, snapshot
from question_generation.workflow.ports import WorkflowDependencies
from question_generation.workflow.state import QuestionWorkflowState
from schemas.question_generation import GenerationRequest, Question


def advance(state: QuestionWorkflowState):
    final = {**state["final_validations"], str(state["index"]): snapshot(state)}
    remaining = [index for index in range(len(state["raw_questions"])) if str(index) not in final]
    return {
        "final_validations": final,
        "index": remaining[0] if remaining else state["index"],
        "route": "code" if remaining else "duplicates",
        "code_checks": None,
        "blind_result": None,
        "content_result": None,
    }


def duplicate_node(dependencies: WorkflowDependencies):
    async def duplicates(state: QuestionWorkflowState):
        request = GenerationRequest.model_validate(state["request"])
        seen: set[str] = set()
        for index, raw in enumerate(state["raw_questions"]):
            question = Question.model_validate(raw)
            text = normalize_text(question.question)
            try:
                bank_duplicate = await dependencies.question_bank.is_duplicate(question, request)
            except Exception as exc:
                return {
                    "failure": failure(
                        getattr(exc, "code", "DUPLICATE_CHECK_FAILED"),
                        "Final question-bank lookup did not complete",
                        index,
                    )
                }
            if text in seen or bank_duplicate:
                final = dict(state["final_validations"])
                final.pop(str(index), None)
                issue = {
                    "code": "DUPLICATE_CONTENT",
                    "field": "candidate.question",
                    "message": "같은 요청 또는 제공된 문제은행과 본문이 중복됩니다.",
                    "suggestion": "같은 주개념을 평가하는 별개의 문제로 다시 생성하세요.",
                }
                return {
                    "index": index,
                    "final_validations": final,
                    "issues": [issue],
                    "code_checks": None,
                    "blind_result": None,
                    "content_result": None,
                    "route": "revise",
                    "duplicate_check": "FAIL",
                }
            seen.add(text)
        return {"route": "finish", "duplicate_check": "PASS"}

    return duplicates


def finish(state: QuestionWorkflowState):
    error = state.get("failure")
    request = GenerationRequest.model_validate(state["request"])
    final = state["final_validations"]
    if not error and len(final) != request.questionCount:
        error = failure(
            "VALIDATION_INCOMPLETE", "Not all requested questions have final validation"
        )
    # Only final, validated candidates can leave the workflow as usable questions.
    return {
        "result": {
            "schemaVersion": "3.0",
            "contractVersion": "internal-1",
            "jobId": state["job_id"],
            "status": "FAILED" if error else "SUCCESS",
            "topic": request.topic,
            "difficulty": request.difficulty,
            "questions": [] if error else state["raw_questions"],
            "validation": [final[str(index)] for index in sorted(map(int, final))],
            "validationHistory": state["validation_history"],
            "sourceDocuments": {
                doc["sourceId"]: {
                    "documentId": doc["documentId"],
                    "documentVersion": doc["documentVersion"],
                }
                for doc in state["documents"]
            },
            "failure": error,
            "checks": {
                "duplicateScope": "NORMALIZED_EXACT_TEXT_IN_COMPLETE_REQUEST_SNAPSHOT",
                "finalDuplicates": state.get("duplicate_check", "NOT_RUN"),
            },
        }
    }
