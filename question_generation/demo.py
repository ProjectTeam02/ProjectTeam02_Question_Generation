"""An explicitly synthetic example; it never performs a paid model call."""

from __future__ import annotations

import copy
from typing import Any

from question_generation.evidence import InlineEvidenceProvider, SnapshotQuestionBank
from question_generation.service import QuestionGenerationService
from question_generation.workflow.ports import WorkflowDependencies


class ScriptedClient:
    def __init__(self, responses: list[dict[str, Any]]):
        self.responses = copy.deepcopy(responses)

    async def complete_json(self, *, system_prompt: str, user_payload: dict[str, Any]):
        if not self.responses:
            raise ValueError("Demo response exhausted")
        return self.responses.pop(0)


def demo_service(question: dict[str, Any]) -> QuestionGenerationService:
    blind = {
        "outcome": "UNIQUE_ANSWER",
        "independentChoiceNo": question["correctChoiceNo"],
        "supportedChoiceNos": [question["correctChoiceNo"]],
        "justification": "데모용 고정 풀이 결과이며 실제 모델 검증 결과가 아닙니다.",
        "sourceIds": question["sourceIds"],
    }
    content = {
        "decision": "APPROVE",
        "issues": [],
        "feedback": "데모용 고정 판정이며 사람 검수나 실제 AI 평가를 대신하지 않습니다.",
    }
    return QuestionGenerationService(
        WorkflowDependencies(
            InlineEvidenceProvider(),
            SnapshotQuestionBank(),
            ScriptedClient([{"status": "SUCCESS", "questions": [question], "error": None}]),
            ScriptedClient([blind]),
            ScriptedClient([content]),
        )
    )
