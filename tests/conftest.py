from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from schemas.question_generation import GenerationRequest

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def raw_question() -> dict[str, Any]:
    return json.loads((EXAMPLES / "question.json").read_text(encoding="utf-8"))


@pytest.fixture
def raw_request() -> dict[str, Any]:
    return json.loads((EXAMPLES / "request.json").read_text(encoding="utf-8"))


@pytest.fixture
def request_model(raw_request: dict[str, Any]) -> GenerationRequest:
    return GenerationRequest.model_validate(raw_request)


@pytest.fixture
def blind_pass() -> dict[str, Any]:
    return {
        "outcome": "UNIQUE_ANSWER",
        "independentChoiceNo": 2,
        "supportedChoiceNos": [2],
        "justification": "복리 공식에 따라 1,000,000 × 1.05² = 1,102,500원입니다.",
        "sourceIds": ["SRC_EXAMPLE_01"],
    }


@pytest.fixture
def content_pass() -> dict[str, Any]:
    return {
        "decision": "APPROVE",
        "issues": [],
        "feedback": "제공된 범위에서 정답·해설·근거·오개념의 의미가 일치합니다.",
    }


class ScriptedClient:
    """Return explicit test responses while recording the actual prompt inputs."""

    def __init__(self, *responses: dict[str, Any] | str | Exception):
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.records: list[Any] = []

    async def complete_json(
        self, *, system_prompt: str, user_payload: dict[str, Any]
    ) -> dict[str, Any] | str:
        self.calls.append(
            {"system_prompt": system_prompt, "user_payload": copy.deepcopy(user_payload)}
        )
        if not self.responses:
            raise AssertionError("Unexpected extra model call: no scripted response remains")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return copy.deepcopy(response)


def generated(*questions: dict[str, Any]) -> dict[str, Any]:
    return {"status": "SUCCESS", "questions": list(questions), "error": None}


def revise_explanation() -> dict[str, Any]:
    return {
        "decision": "REVISE",
        "issues": [
            {
                "code": "EXPLANATION_MISMATCH",
                "field": "candidate.explanation",
                "message": "정답의 이유가 충분히 설명되지 않았습니다.",
                "suggestion": "복리 공식의 대입과 결과를 설명하고 재검증하세요.",
            }
        ],
        "feedback": "해설을 수정한 뒤 전체 검증을 다시 수행하세요.",
    }
