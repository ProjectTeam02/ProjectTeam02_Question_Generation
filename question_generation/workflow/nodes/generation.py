from typing import Any

from question_generation.workflow.nodes.common import failure, invoke
from question_generation.workflow.ports import WorkflowDependencies, WorkflowPolicy
from question_generation.workflow.prompts import QUESTION_GENERATION_SYSTEM_PROMPT
from question_generation.workflow.state import QuestionWorkflowState
from schemas.question_generation import GenerationRequest, GeneratorOutput


def generation_payload(state: QuestionWorkflowState, *, revision: bool = False) -> dict[str, Any]:
    request = GenerationRequest.model_validate(state["request"])
    payload = {
        "generationInput": {
            "conceptCode": request.conceptCode,
            "conceptVersion": request.conceptVersion,
            "topic": request.topic,
            "difficulty": request.difficulty,
            "questionCount": 1 if revision else request.questionCount,
            "learningObjectives": request.learningObjectives,
        },
        "allowedSourceIds": request.allowedSourceIds,
        "referenceMaterials": [
            {"sourceId": doc["sourceId"], "text": doc["text"]} for doc in state["documents"]
        ],
        "misconceptionDefinitions": [d.model_dump() for d in request.misconceptionDefinitions],
        "existingQuestions": [q.model_dump() for q in request.bankSnapshot.questions[:30]]
        if request.bankSnapshot
        else [],
        "calculationContext": request.calculationContext.model_dump(mode="json"),
    }
    if request.generationConstraints is not None:
        payload["generationConstraints"] = request.generationConstraints.model_dump(mode="json")
    if revision:
        payload["revision"] = {
            "candidate": state["raw_questions"][state["index"]],
            "issues": state["issues"],
            "blindResult": state.get("blind_result"),
            "contentResult": state.get("content_result"),
            "otherQuestions": [
                question
                for index, question in enumerate(state["raw_questions"])
                if index != state["index"]
            ],
        }
    return payload


def generation_prompt() -> str:
    return QUESTION_GENERATION_SYSTEM_PROMPT + (
        "\n애플리케이션의 calculationContext.kind가 COMPOUND_FUTURE_VALUE이면 "
        "expectedQuestion을 문제 본문으로 그대로 사용한다. 계산 금액 선택지는 "
        "숫자와 쉼표 다음에 원을 붙인 형식으로 쓴다. calculationContext는 내부 출제 조건이며 "
        "문항 JSON에 추가하지 않는다. NON_CALCULATION이면 초기 지원 범위에 맞춰 "
        "문제와 선택지에 숫자·구체적인 수량·수식이 없는 개념 중심 문항을 만든다. "
        "revision이 있으면 지정된 문항 하나만 수정한다. "
        "generationConstraints가 있으면 questionCategory와 정답의 choiceNo를 정확히 맞추고 "
        "guidance의 평가 초점과 상황 조건을 따른다. 정답 위치를 맞출 때에는 선택지 객체 전체를 "
        "배치하고 정답·피드백·오개념의 대응을 유지한다. "
        "내부 조건 필드는 문항 JSON에 추가하지 않는다."
    )


def generation_node(dependencies: WorkflowDependencies, policy: WorkflowPolicy):
    async def generate(state: QuestionWorkflowState):
        response, error, calls = await invoke(
            dependencies.generator,
            "generator",
            generation_prompt(),
            generation_payload(state),
            GeneratorOutput,
            state,
        )
        if error:
            return {"failure": error, "model_calls": calls}
        assert isinstance(response, GeneratorOutput)
        if response.status == "FAILED":
            assert response.error is not None
            if (
                response.error.code == "INSUFFICIENT_EVIDENCE"
                and state.get("supplements", 0) < policy.max_evidence_supplements
            ):
                return {"model_calls": calls, "route": "supplement"}
            return {
                "model_calls": calls,
                "failure": failure(
                    response.error.code, "Generator could not create the requested candidates"
                ),
            }
        request = GenerationRequest.model_validate(state["request"])
        if len(response.questions) != request.questionCount:
            return {
                "model_calls": calls,
                "failure": failure(
                    "QUESTION_COUNT_MISMATCH",
                    "Generator did not return the complete requested batch",
                ),
            }
        return {
            "raw_questions": response.questions,
            "index": 0,
            "route": "code",
            "code_checks": None,
            "blind_result": None,
            "content_result": None,
            "model_calls": calls,
        }

    return generate
