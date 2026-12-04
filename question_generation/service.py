from __future__ import annotations

import asyncio
import copy
import time
import uuid
from dataclasses import asdict, is_dataclass
from typing import Any

from pydantic import ValidationError

from question_generation.workflow.graph import build_graph
from question_generation.workflow.nodes.common import failure
from question_generation.workflow.ports import WorkflowDependencies, WorkflowPolicy
from schemas.question_generation import GenerationRequest


class QuestionGenerationService:
    def __init__(self, dependencies: WorkflowDependencies, policy: WorkflowPolicy | None = None):
        self.dependencies = dependencies
        self.policy = policy or WorkflowPolicy()
        self.graph = build_graph(dependencies, self.policy)
        # A service owns its clients. Serial execution prevents usage records from mixing jobs.
        self._lock = asyncio.Lock()

    async def generate(self, request: GenerationRequest | dict[str, Any]) -> dict[str, Any]:
        async with self._lock:
            return await self._generate(request)

    async def validate_existing(
        self, request: GenerationRequest | dict[str, Any], candidate: dict[str, Any]
    ) -> dict[str, Any]:
        """Run all evidence/code/QV1/QV2/duplicate checks without generating or editing."""
        async with self._lock:
            return await self._generate(request, candidate=candidate, validation_only=True)

    async def _generate(
        self, raw_request, *, candidate=None, validation_only=False
    ) -> dict[str, Any]:
        started = time.perf_counter()
        job_id = str(uuid.uuid4())
        clients = {}
        for role, client in (
            ("generator", self.dependencies.generator),
            ("blind", self.dependencies.blind_solver),
            ("content", self.dependencies.content_validator),
        ):
            if id(client) not in clients:
                clients[id(client)] = {
                    "client": client,
                    "offset": len(getattr(client, "records", [])),
                    "roles": [],
                }
            clients[id(client)]["roles"].append(role)
        state = None
        try:
            request = GenerationRequest.model_validate(raw_request)
        except ValidationError:
            result = self._failed(
                job_id, "INVALID_REQUEST", "Request does not match the internal contract"
            )
        else:
            if validation_only and (request.questionCount != 1 or not isinstance(candidate, dict)):
                result = self._failed(
                    job_id, "INVALID_REQUEST", "Revalidation requires one saved candidate"
                )
                result["metrics"] = {
                    "modelCalls": 0,
                    "totalCostUsd": 0,
                    "costComplete": True,
                    "providerAttempts": [],
                    "approvedQuestionCount": 0,
                }
                result["operation"] = "VALIDATE_EXISTING"
                return result
            initial = {
                "job_id": job_id,
                "request": request.model_dump(mode="json"),
                "documents": [],
                "raw_questions": [copy.deepcopy(candidate)] if validation_only else [],
                "validation_only": validation_only,
                "index": 0,
                "revisions": {},
                "code_checks": None,
                "blind_result": None,
                "content_result": None,
                "failure": None,
                "issues": [],
                "supplements": 0,
                "final_validations": {},
                "validation_history": [],
                "model_calls": [],
                "duplicate_check": "NOT_RUN",
            }
            limit = 30 + request.questionCount * (10 + self.policy.max_revisions * 10)
            try:
                async with asyncio.timeout(self.policy.job_timeout_seconds):
                    state = await self.graph.ainvoke(initial, config={"recursion_limit": limit})
                result = state["result"]
            except TimeoutError:
                result = self._failed(
                    job_id, "JOB_TIMEOUT", "Generation job exceeded its time limit"
                )
            except Exception:
                # No provider body, request data or credential is reflected in a public error.
                result = self._failed(
                    job_id, "INTERNAL_ERROR", "Generation workflow could not complete"
                )
        records = []
        logical_calls = state.get("model_calls", []) if state else []
        coverage_complete = state is not None
        attempt_count = 0
        for group in clients.values():
            current = getattr(group["client"], "records", [])[group["offset"] :]
            logical_count = sum(call["role"] in group["roles"] for call in logical_calls)
            coverage_complete = coverage_complete and len(current) >= logical_count
            attempt_count += max(len(current), logical_count)
            for record in current:
                records.append(asdict(record) if is_dataclass(record) else dict(record))
        costs = [record.get("costUsd") for record in records]
        cost_known = bool(records) and coverage_complete and all(cost is not None for cost in costs)
        result["metrics"] = {
            "elapsedMs": round((time.perf_counter() - started) * 1000, 3),
            "modelCalls": attempt_count,
            "logicalCalls": logical_calls,
            "providerAttempts": records,
            "totalCostUsd": round(sum(costs), 10) if cost_known else None,
            "costComplete": cost_known,
            "providerAttemptCoverageComplete": coverage_complete,
            "approvedQuestionCount": len(result["questions"]),
            "costPerApprovedQuestionUsd": (
                round(sum(costs) / len(result["questions"]), 10)
                if cost_known and result["questions"]
                else None
            ),
        }
        if validation_only:
            result["operation"] = "VALIDATE_EXISTING"
        return result

    @staticmethod
    def _failed(job_id, code, message):
        return {
            "schemaVersion": "3.0",
            "contractVersion": "internal-1",
            "jobId": job_id,
            "status": "FAILED",
            "questions": [],
            "validation": [],
            "validationHistory": [],
            "sourceDocuments": {},
            "failure": failure(code, message),
            "checks": {"finalDuplicates": "NOT_RUN"},
        }


__all__ = ["QuestionGenerationService", "WorkflowPolicy", "WorkflowDependencies"]
