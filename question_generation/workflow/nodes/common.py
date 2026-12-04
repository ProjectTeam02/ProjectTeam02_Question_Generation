from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any

from pydantic import BaseModel, ValidationError

from question_generation.workflow.ports import JsonCompletionPort
from question_generation.workflow.state import QuestionWorkflowState


def failure(code: str, message: str, index: int | None = None) -> dict[str, Any]:
    if not isinstance(code, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code):
        code = "INTERNAL_ERROR"
    return {"code": code, "message": message, "questionIndex": index}


def parse_object(raw: dict[str, Any] | str) -> dict[str, Any]:
    def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON keys")
            result[key] = value
        return result

    if isinstance(raw, str):
        raw = json.loads(raw, object_pairs_hook=unique_keys)
    if not isinstance(raw, dict):
        raise ValueError("Model response must be a JSON object")
    return raw


def candidate_digest(candidate: dict[str, Any]) -> str:
    value = json.dumps(candidate, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(value.encode()).hexdigest()


def snapshot(state: QuestionWorkflowState) -> dict[str, Any]:
    index = state["index"]
    return {
        "questionIndex": index,
        "revision": state["revisions"].get(str(index), 0),
        "candidateDigest": candidate_digest(state["raw_questions"][index]),
        "codeChecks": state.get("code_checks"),
        "blindResult": state.get("blind_result"),
        "contentResult": state.get("content_result"),
    }


async def invoke(
    client: JsonCompletionPort,
    role: str,
    system_prompt: str,
    payload: dict[str, Any],
    model: type[BaseModel],
    state: QuestionWorkflowState,
) -> tuple[BaseModel | None, dict[str, Any] | None, list[dict[str, Any]]]:
    started = time.perf_counter()
    call: dict[str, Any] = {"role": role, "status": "FAILED"}
    error = None
    response = None
    try:
        response = model.model_validate(
            parse_object(
                await client.complete_json(system_prompt=system_prompt, user_payload=payload)
            )
        )
        call["status"] = "SUCCESS"
    except (ValidationError, ValueError, TypeError):
        error = failure(
            "MODEL_INVALID_RESPONSE", f"{role} returned an invalid response", state["index"]
        )
    except Exception as exc:
        code = getattr(exc, "code", "MODEL_CALL_FAILED")
        allowed = {"MODEL_TIMEOUT", "MODEL_HTTP_ERROR", "MODEL_INVALID_RESPONSE"}
        error = failure(
            code if code in allowed else "MODEL_CALL_FAILED", f"{role} call failed", state["index"]
        )
    call["elapsedMs"] = round((time.perf_counter() - started) * 1000, 3)
    call["errorCode"] = error["code"] if error else None
    return response, error, [*state.get("model_calls", []), call]
