"""One reusable runner for configurable stages. Default mode never calls an API."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
from pathlib import Path

from question_generation.checks import normalize_text, validate_candidate
from question_generation.config import service_from_environment
from question_generation.evidence import InlineEvidenceProvider, SnapshotQuestionBank
from question_generation.llm import ModelCallRecord
from question_generation.pilot_runtime import (
    Journal,
    RecordedClient,
    RunLock,
    load_env_file,
    open_journal,
    write_json,
)
from question_generation.service import QuestionGenerationService
from question_generation.stage_config import (
    DEFAULT_CONFIG,
    DEFAULT_DATA_DIR,
    PROJECT_ROOT,
    digest,
    prepare_topic,
    read_json,
)
from question_generation.stage_review import export_review
from question_generation.workflow.nodes.common import candidate_digest
from question_generation.workflow.nodes.generation import generation_prompt
from question_generation.workflow.ports import WorkflowDependencies, WorkflowPolicy
from question_generation.workflow.prompts import (
    BLIND_VALIDATION_SYSTEM_PROMPT,
    CONTENT_VALIDATION_SYSTEM_PROMPT,
)
from schemas.question_generation import BankSnapshot, ExistingQuestion


class OfflineClient:
    """Deliberately synthetic plumbing fixture, never educational validation."""

    def __init__(self, role: str, slot_id: str):
        self.role, self.slot_id = role, slot_id
        self.records = []

    async def complete_json(self, *, system_prompt, user_payload):
        self.records.append(
            ModelCallRecord(self.role, "OFFLINE_DEMO", "SUCCESS", 0.0, 0, 0, 0, 0.0, None)
        )
        if self.role == "generator":
            conditions = user_payload["generationConstraints"]
            target = conditions["correctChoiceNo"]
            request = user_payload["generationInput"]
            codes = [d["code"] for d in user_payload["misconceptionDefinitions"]]
            label = "".join("가나다라마바사아자차"[int(c)] for c in self.slot_id if c.isdigit())
            choices, wrong = [], 0
            for no in range(1, 5):
                correct = no == target
                choices.append(
                    {
                        "choiceNo": no,
                        "text": "제공된 근거로 개념을 판단한다."
                        if correct
                        else (
                            "근거를 확인하지 않고 단정한다.",
                            "선택지의 길이만으로 정답을 고른다.",
                            "문제의 조건을 무시하고 판단한다.",
                        )[wrong],
                        "feedbackText": "실제 학습용 해설이 아닌 오프라인 동작 확인용 문장입니다.",
                        "misconceptionType": None if correct else codes[wrong],
                    }
                )
                if not correct:
                    wrong += 1
            question = {
                "schemaVersion": "3.0",
                "conceptCode": request["conceptCode"],
                "conceptVersion": request["conceptVersion"],
                "questionType": "MULTIPLE_CHOICE",
                "questionCategory": conditions["questionCategory"],
                "question": f"오프라인 데모 식별표 {label}에서 근거를 다루는 태도로 알맞은 것은?",
                "choices": choices,
                "correctChoiceNo": target,
                "explanation": (
                    "이 문항은 고정 응답으로 실행 흐름만 확인하는 예시이며 실제 학습용이 아닙니다."
                ),
                "keyPoint": "DEMO 결과는 문제 품질이나 정답 정확도의 평가가 아닙니다.",
                "learningObjective": request["learningObjectives"][0],
                "sourceIds": [user_payload["allowedSourceIds"][0]],
            }
            return {"status": "SUCCESS", "questions": [question], "error": None}
        if self.role == "blind":
            no = next(
                c["choiceNo"]
                for c in user_payload["choices"]
                if c["text"] == "제공된 근거로 개념을 판단한다."
            )
            return {
                "outcome": "UNIQUE_ANSWER",
                "independentChoiceNo": no,
                "supportedChoiceNos": [no],
                "justification": "고정 응답 데모 풀이입니다.",
                "sourceIds": [user_payload["referenceMaterials"][0]["sourceId"]],
            }
        return {"decision": "APPROVE", "issues": [], "feedback": "고정 응답 데모 검증입니다."}


def demo_service(slot):
    return QuestionGenerationService(
        WorkflowDependencies(
            InlineEvidenceProvider(),
            SnapshotQuestionBank(),
            *[OfflineClient(role, slot.slotId) for role in ("generator", "blind", "content")],
        ),
        WorkflowPolicy(max_revisions=0),
    )


def current_bank(prepared, state, *, exclude_slot=None):
    questions = [q.model_copy(deep=True) for q in prepared.seed_bank.questions]
    questions += [
        ExistingQuestion(
            questionId="accepted:" + candidate_digest(value["question"]),
            question=value["question"]["question"],
        )
        for key, value in state["slots"].items()
        if value["status"] == "SUCCESS" and key != exclude_slot
    ]
    return BankSnapshot(complete=True, questions=questions)


def accepted_question(result, request):
    """Recheck export boundaries, including replay of a saved completed attempt."""
    if result.get("status") != "SUCCESS" or len(result.get("questions", [])) != 1:
        return None
    raw = result["questions"][0]
    question, code = validate_candidate(raw, request)
    if question is None or code.structure != "PASS" or code.officialValues != "PASS":
        return None
    if code.calculation not in {"PASS", "NOT_APPLICABLE"}:
        return None
    if result.get("checks", {}).get("finalDuplicates") != "PASS":
        return None
    validations = result.get("validation", [])
    if len(validations) != 1:
        return None
    v = validations[0]
    blind, content = v.get("blindResult") or {}, v.get("contentResult") or {}
    if (
        v.get("candidateDigest") != candidate_digest(raw)
        or blind.get("outcome") != "UNIQUE_ANSWER"
        or blind.get("independentChoiceNo") != question.correctChoiceNo
        or content.get("decision") != "APPROVE"
        or content.get("issues") != []
    ):
        return None
    if any(
        normalize_text(q.question) == normalize_text(question.question)
        for q in request.bankSnapshot.questions
    ):
        return None
    return question.model_dump(mode="json")


def recover_slots(prepared, journal, directory):
    for stage in prepared.stages:
        for slot in stage.slots:
            entry = journal.state["slots"].get(slot.slotId)
            if entry is None or entry["status"] != "RUNNING":
                continue
            attempt = entry["attempts"][-1]
            path = directory / attempt["directory"] / "result.json"
            question = None
            if path.exists():
                request = prepared.request(stage, slot, current_bank(prepared, journal.state))
                question = accepted_question(read_json(path), request)
            entry["status"] = "SUCCESS" if question else "FAILED"
            attempt["status"] = entry["status"]
            if question:
                entry["question"] = question
            else:
                entry["failure"] = "INTERRUPTED_ATTEMPT_REQUIRES_EXPLICIT_RETRY"
            journal.save()


def write_preparation(prepared, directory):
    path = directory / "prepared-manifest.json"
    if path.exists() and read_json(path)["fingerprint"] != prepared.fingerprint:
        raise ValueError("Prepared configuration changed; choose a new run directory")
    write_json(
        path,
        {
            "status": "PREPARED_NO_API_CALLS",
            "fingerprint": prepared.fingerprint,
            "scope": "EXPERIMENT_ONLY",
            "topic": prepared.topic.model_dump(mode="json"),
            "stages": [s.model_dump(mode="json") for s in prepared.stages],
            "questionCount": sum(len(stage.slots) for stage in prepared.stages),
            "productionReady": False,
        },
    )
    write_json(directory / "source-provenance.json", prepared.provenance)
    for stage in prepared.stages:
        for slot in stage.slots:
            request = prepared.request(stage, slot, prepared.seed_bank)
            write_json(
                directory / "prepared-requests" / f"{slot.slotId}.json",
                request.model_dump(mode="json"),
            )


async def run(arguments, *, service_factory=None):
    prepared = prepare_topic(arguments.config, arguments.data_dir)
    mode = "LIVE" if arguments.execute else "DEMO" if arguments.demo else "PREPARE"
    stage_filter, slot_filter = set(arguments.stage or []), set(arguments.slot or [])
    candidate_path = getattr(arguments, "revalidate_candidate", None)
    candidate = None
    if candidate_path is not None:
        if mode == "PREPARE" or not arguments.resume or len(slot_filter) != 1 or stage_filter:
            raise ValueError("Revalidation requires --execute/--demo, --resume and one --slot")
        if arguments.retry_failed:
            raise ValueError("Do not combine saved-candidate validation with --retry-failed")
        candidate = read_json(candidate_path)
        if isinstance(candidate, dict) and "questions" in candidate:
            if len(candidate["questions"]) != 1:
                raise ValueError("Select exactly one saved question")
            candidate = candidate["questions"][0]
        if not isinstance(candidate, dict):
            raise ValueError("Saved candidate must be a Question object")
    if stage_filter - {s.stageCode for s in prepared.stages}:
        raise ValueError("Unknown stage code")
    if slot_filter - {q.slotId for s in prepared.stages for q in s.slots}:
        raise ValueError("Unknown slot ID")
    if stage_filter and slot_filter:
        raise ValueError("Choose --stage or --slot, not both")
    directory = arguments.run_dir.resolve()
    if (
        directory.exists()
        and any(directory.iterdir())
        and not (directory / "prepared-manifest.json").exists()
        and not (directory / "state.json").exists()
    ):
        raise ValueError("Output folder is not empty and is not a pilot run; choose another folder")
    directory.mkdir(parents=True, exist_ok=True)
    with RunLock(directory):
        if mode == "PREPARE" and (directory / "state.json").exists():
            raise ValueError("Execution already exists here; use --resume or another run directory")
        write_preparation(prepared, directory)
        if mode == "PREPARE":
            if arguments.resume or arguments.retry_failed:
                raise ValueError("--resume and --retry-failed require execution mode")
            state = {
                "executionMode": "PREPARE",
                "slots": {},
                "calls": [],
                "stopReason": None,
                "knownCostUsd": 0.0,
                "costComplete": True,
            }
            summary = export_review(prepared, Journal(directory / "unused.json", state), directory)
            summary["status"] = "PREPARED_NO_API_CALLS"
            write_json(directory / "summary.json", summary)
            return summary
        if arguments.retry_failed and not arguments.resume:
            raise ValueError("--retry-failed requires --resume")
        if mode == "LIVE":
            load_env_file(arguments.env_file)
            for option, name in (
                ("generator_model", "QG_MODEL"),
                ("blind_model", "QV1_MODEL"),
                ("content_model", "QV2_MODEL"),
            ):
                value = getattr(arguments, option, None)
                if value is not None:
                    # Per-run override: retain the user's .env exactly as it is.
                    os.environ[name] = value
            # One recorded HTTP attempt per logical call makes costs auditable.
            os.environ["LLM_MAX_RETRIES"] = "0"
            os.environ["MAX_REVISIONS"] = "0"
            if service_factory is None:
                # Validate model configuration before an execution journal is created.
                service_from_environment()
            model_policy = {
                name: os.environ.get(name, "")
                for name in (
                    "LLM_BASE_URL",
                    "QG_MODEL",
                    "QV1_MODEL",
                    "QV2_MODEL",
                    "LLM_TIMEOUT_SECONDS",
                    "JOB_TIMEOUT_SECONDS",
                )
            }
        else:
            model_policy = {"model": "OFFLINE_DEMO"}
        policy = {
            "maxCostUsd": arguments.max_cost_usd,
            "callReserveUsd": arguments.call_reserve_usd,
            "maxOutputTokens": arguments.max_output_tokens,
            "transportRetries": 0,
            "maxRevisions": 0,
            "budgetSemantics": "PRE_CALL_RESERVATION_NOT_PROVIDER_HARD_SPEND_CAP",
            "models": model_policy,
        }
        identity = digest(
            {
                "prepared": prepared.fingerprint,
                "policy": policy,
                "mode": mode,
                "prompts": [
                    generation_prompt(),
                    BLIND_VALIDATION_SYSTEM_PROMPT,
                    CONTENT_VALIDATION_SYSTEM_PROMPT,
                ],
            }
        )
        journal = open_journal(
            directory / "state.json", identity, mode, policy, resume=arguments.resume
        )
        recover_slots(prepared, journal, directory)
        attempted = 0
        job_limit = arguments.limit or sum(len(stage.slots) for stage in prepared.stages)
        try:
            for stage in prepared.stages:
                for slot in stage.slots:
                    if stage_filter and stage.stageCode not in stage_filter:
                        continue
                    if slot_filter and slot.slotId not in slot_filter:
                        continue
                    if journal.state["stopReason"] or attempted >= job_limit:
                        break
                    previous = journal.state["slots"].get(slot.slotId)
                    if candidate_path is not None:
                        if previous is None:
                            raise ValueError(
                                "The selected slot has no earlier attempt to revalidate"
                            )
                        if previous["status"] == "SUCCESS" and candidate_digest(
                            previous["question"]
                        ) == candidate_digest(candidate):
                            continue  # Already validated this exact version; do not charge twice.
                    elif previous:
                        if previous["status"] == "SUCCESS" or not arguments.retry_failed:
                            continue
                        extra = sum(
                            max(
                                0,
                                sum(
                                    a.get("operation", "GENERATE") == "GENERATE"
                                    for a in s["attempts"]
                                )
                                - 1,
                            )
                            for s in journal.state["slots"].values()
                        )
                        if extra >= prepared.topic.maxExtraAttempts:
                            continue
                    entry = previous or {"status": "PENDING", "attempts": []}
                    attempt_no = len(entry["attempts"]) + 1
                    relative = Path("attempts") / slot.slotId / f"attempt-{attempt_no:02d}"
                    attempt_dir = directory / relative
                    if attempt_dir.exists():
                        raise ValueError(
                            "Attempt directory already exists; do not overwrite records"
                        )
                    attempt_dir.mkdir(parents=True)
                    request = prepared.request(
                        stage, slot, current_bank(prepared, journal.state, exclude_slot=slot.slotId)
                    )
                    write_json(attempt_dir / "request.json", request.model_dump(mode="json"))
                    operation = "VALIDATE_EXISTING" if candidate_path is not None else "GENERATE"
                    if candidate_path is not None:
                        write_json(attempt_dir / "candidate.json", candidate)
                        write_json(
                            attempt_dir / "candidate-provenance.json",
                            {
                                "operation": operation,
                                "sourcePath": str(candidate_path.resolve()),
                                "candidateDigest": candidate_digest(candidate),
                                "generatorCalled": False,
                            },
                        )
                    entry["status"] = "RUNNING"
                    entry["attempts"].append(
                        {
                            "directory": relative.as_posix(),
                            "status": "RUNNING",
                            "operation": operation,
                        }
                    )
                    journal.state["slots"][slot.slotId] = entry
                    journal.save()
                    factory = service_factory or (
                        demo_service if mode == "DEMO" else lambda _: service_from_environment()
                    )
                    original = factory(slot)
                    wrapped = []
                    for role, client in (
                        ("generator", original.dependencies.generator),
                        ("blind", original.dependencies.blind_solver),
                        ("content", original.dependencies.content_validator),
                    ):
                        if hasattr(client, "max_output_tokens"):
                            client.max_output_tokens = arguments.max_output_tokens
                        if getattr(client, "max_retries", 0) != 0:
                            raise ValueError("Stage runner requires transport retries=0")
                        wrapped.append(
                            RecordedClient(
                                client, journal, attempt_dir, role, slot.slotId, attempt_no
                            )
                        )
                    service = QuestionGenerationService(
                        WorkflowDependencies(
                            original.dependencies.evidence,
                            original.dependencies.question_bank,
                            *wrapped,
                        ),
                        original.policy,
                    )
                    result = (
                        await service.validate_existing(request, candidate)
                        if candidate_path is not None
                        else await service.generate(request)
                    )
                    result["executionMode"] = mode
                    write_json(attempt_dir / "result.json", result)
                    question = accepted_question(result, request)
                    entry["status"] = "SUCCESS" if question else "FAILED"
                    entry["attempts"][-1]["status"] = entry["status"]
                    if question:
                        entry["question"] = question
                        entry.pop("failure", None)
                    else:
                        entry["failure"] = result.get("failure") or "EXPORT_BOUNDARY_FAILED"
                    journal.save()
                    attempted += 1
                    export_review(prepared, journal, directory)
                    print(
                        json.dumps(
                            {
                                "slotId": slot.slotId,
                                "status": entry["status"],
                                "knownCostUsd": journal.state["knownCostUsd"],
                                "stopReason": journal.state["stopReason"],
                            },
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
        finally:
            summary = export_review(prepared, journal, directory)
        return summary


def positive_money(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("Budget values must be positive and finite")
    return number


def bounded_integer(value):
    number = int(value)
    if not 1 <= number <= 8000:
        raise argparse.ArgumentTypeError("Value must be between 1 and 8000")
    return number


def model_id(value):
    if not value or any(c.isspace() for c in value):
        raise argparse.ArgumentTypeError("Use an exact model ID without whitespace")
    return value


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--prepare", action="store_true", help="Prepare only; default, no API calls")
    modes.add_argument("--demo", action="store_true", help="Offline synthetic workflow check")
    modes.add_argument("--execute", action="store_true", help="Make paid provider calls")
    p.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    p.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    p.add_argument("--env-file", type=Path, default=PROJECT_ROOT / ".env")
    p.add_argument("--generator-model", type=model_id, help="Override QG_MODEL for this run")
    p.add_argument("--blind-model", type=model_id, help="Override QV1_MODEL for this run")
    p.add_argument("--content-model", type=model_id, help="Override QV2_MODEL for this run")
    p.add_argument("--run-dir", type=Path, required=True)
    p.add_argument("--stage", action="append", help="Select stage(s), e.g. 1-2 or 1-5")
    p.add_argument("--slot", action="append", help="Select individual slot(s), e.g. 1-2-Q01")
    p.add_argument(
        "--limit",
        type=bounded_integer,
        help="Maximum jobs this invocation; default all configured slots",
    )
    p.add_argument("--resume", action="store_true", help="Skip completed jobs in the same run")
    p.add_argument("--retry-failed", action="store_true", help="Explicitly retry failed slots")
    p.add_argument(
        "--revalidate-candidate",
        type=Path,
        help="Recheck one saved/edited question without calling the generator",
    )
    p.add_argument("--max-cost-usd", type=positive_money, default=2.0)
    p.add_argument("--call-reserve-usd", type=positive_money, default=0.15)
    p.add_argument("--max-output-tokens", type=bounded_integer, default=4000)
    return p


def main():
    p = parser()
    arguments = p.parse_args()
    if arguments.call_reserve_usd > arguments.max_cost_usd:
        p.error("Call reserve must not exceed the total budget")
    try:
        summary = asyncio.run(run(arguments))
    except (ValueError, OSError) as exc:
        # Configuration messages do not include secrets or provider response bodies.
        print(json.dumps({"status": "BLOCKED", "reason": str(exc)}, ensure_ascii=False))
        return 2
    except KeyboardInterrupt:
        print("Interrupted. Inspect state.json before resuming a paid call.")
        return 130
    print(
        json.dumps(
            {**summary, "outputDirectory": str(arguments.run_dir.resolve())}, ensure_ascii=False
        )
    )
    if summary["stopReason"]:
        return 2
    return 1 if "FAILED" in summary["slotStatuses"].values() else 0


if __name__ == "__main__":
    raise SystemExit(main())
