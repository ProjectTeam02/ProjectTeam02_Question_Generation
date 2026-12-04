"""Resume only a prior pilot's failed slots in an independently audited phase."""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
from pathlib import Path

from question_generation.config import service_from_environment
from question_generation.pilot_runtime import (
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
from question_generation.stage_runner import (
    accepted_question,
    current_bank,
    demo_service,
    positive_money,
)
from question_generation.workflow.nodes.generation import generation_prompt
from question_generation.workflow.ports import WorkflowDependencies
from question_generation.workflow.prompts import (
    BLIND_VALIDATION_SYSTEM_PROMPT,
    CONTENT_VALIDATION_SYSTEM_PROMPT,
)


class FeedbackClient:
    def __init__(self, client, feedback):
        self.client, self.feedback = client, feedback

    @property
    def records(self):
        return self.client.records

    async def complete_json(self, *, system_prompt, user_payload):
        payload = copy.deepcopy(user_payload)
        if self.feedback is not None:
            payload["revision"] = self.feedback
        return await self.client.complete_json(system_prompt=system_prompt, user_payload=payload)


def last_feedback(parent: Path, entry):
    for attempt in reversed(entry["attempts"]):
        directory = parent / attempt["directory"]
        path = directory / "result.json"
        if not path.exists():
            continue
        result = read_json(path)
        histories = result.get("validationHistory", [])
        if not histories:
            # A valid question object is still an invalid internal response when
            # the required status/questions/error envelope is missing. Request a
            # new model response; never silently wrap or accept the old output.
            outputs = sorted((directory / "calls").glob("*-generator-output.json"))
            if outputs and (result.get("failure") or {}).get("code") == "MODEL_INVALID_RESPONSE":
                raw = read_json(outputs[-1])
                if isinstance(raw, dict) and "question" in raw and "status" not in raw:
                    return {
                        "candidate": raw,
                        "issues": [
                            {
                                "code": "INVALID_RESPONSE_ENVELOPE",
                                "field": "$",
                                "message": "문항만 반환하여 status/questions/error가 없습니다.",
                                "suggestion": (
                                    '완성 문항을 {"status":"SUCCESS","questions":[문항],'
                                    '"error":null} 안에 반환하세요. 내용도 다시 점검하세요.'
                                ),
                            }
                        ],
                        "contentResult": None,
                        "blindResult": None,
                        "otherQuestions": [],
                        "feedbackSource": "CODE_RESPONSE_SCHEMA",
                    }
            continue
        history = histories[-1]
        content = history.get("contentResult") or {}
        issues = content.get("issues") or (history.get("codeChecks") or {}).get("issues") or []
        if not issues:
            continue
        candidate = None
        if (directory / "candidate.json").exists():
            candidate = read_json(directory / "candidate.json")
        else:
            outputs = sorted((directory / "calls").glob("*-generator-output.json"))
            if outputs:
                questions = read_json(outputs[-1]).get("questions", [])
                if len(questions) == 1:
                    candidate = questions[0]
        if candidate is not None:
            return {
                "candidate": candidate,
                "issues": issues,
                "contentResult": content,
                "blindResult": None,
                "otherQuestions": [],
                "feedbackSource": "CONTENT_VALIDATOR" if content.get("issues") else "CODE_CHECKS",
            }
    return None


def initialize(args, prepared, mode):
    parent = args.parent_run.resolve()
    original = read_json(parent / "state.json")
    manifest = read_json(parent / "prepared-manifest.json")
    if manifest["fingerprint"] != prepared.fingerprint:
        raise ValueError("Parent curriculum/source snapshot changed")
    if original["inFlight"] is not None or original["stopReason"] is not None:
        raise ValueError("Parent has an unresolved call or budget stop")
    if (parent / ".runner.lock").exists():
        raise ValueError("Parent run is active")
    failed = [
        q.slotId
        for s in prepared.stages
        for q in s.slots
        if original["slots"].get(q.slotId, {}).get("status") == "FAILED"
    ]
    if args.trial_slot not in failed:
        raise ValueError("Trial slot must be one of the parent's failed slots")
    models = original["policy"]["models"]
    if mode == "LIVE":
        expected = {
            "QG_MODEL": "anthropic/claude-haiku-5.5",
            "QV1_MODEL": "anthropic/claude-sonnet-5.5",
            "QV2_MODEL": "anthropic/claude-sonnet-5.5",
        }
        if any(models.get(k) != v for k, v in expected.items()):
            raise ValueError("Recovery expects Haiku generation and Sonnet validators")
    policy = {
        "maxCostUsd": args.max_cost_usd,
        "callReserveUsd": 0.15,
        "generatorMaxOutputTokens": args.generator_tokens,
        "validatorMaxOutputTokens": args.validator_tokens,
        "transportRetries": 0,
        "maxRevisions": 0,
        "models": models,
        "maxGenerationsPerFailedSlot": args.max_slot_attempts,
        "budgetSemantics": "NEW_PHASE_PRE_CALL_RESERVATION_NOT_PROVIDER_HARD_CAP",
    }
    identity = digest(
        {
            "parentState": original,
            "prepared": prepared.fingerprint,
            "policy": policy,
            "mode": mode,
            "trialSlot": args.trial_slot,
            "prompts": [
                generation_prompt(),
                BLIND_VALIDATION_SYSTEM_PROMPT,
                CONTENT_VALIDATION_SYSTEM_PROMPT,
            ],
        }
    )
    journal = open_journal(args.run_dir / "state.json", identity, mode, policy, resume=args.resume)
    if "parentRun" not in journal.state:
        journal.state.update(
            {
                "parentRun": str(parent),
                "parentKnownCostUsd": original["knownCostUsd"],
                "importedApprovedSlotIds": [],
                "targetFailedSlotIds": failed,
                "trialSlotId": args.trial_slot,
                "trialPassed": False,
            }
        )
        for sid, entry in original["slots"].items():
            if entry["status"] == "SUCCESS":
                imported = copy.deepcopy(entry)
                for attempt in imported["attempts"]:
                    attempt["directory"] = str((parent / attempt["directory"]).resolve())
                imported["importedFrom"] = str(parent)
                journal.state["slots"][sid] = imported
                journal.state["importedApprovedSlotIds"].append(sid)
            elif sid in failed:
                journal.state["slots"][sid] = {
                    "status": "PENDING",
                    "attempts": [],
                    "parentFailure": entry.get("failure"),
                }
        journal.save()
        write_json(args.run_dir / "parent-state-snapshot.json", original)
        write_json(args.run_dir / "prepared-manifest.json", manifest)
        write_json(args.run_dir / "source-provenance.json", prepared.provenance)
        write_json(
            args.run_dir / "experiment-design.json",
            {
                "parent": str(parent),
                "parentKnownCostUsd": original["knownCostUsd"],
                "importedApprovedSlots": journal.state["importedApprovedSlotIds"],
                "targetFailedSlots": failed,
                "trialSlot": args.trial_slot,
                "trialTreatment": "Generator output cap only: 4000 to 8000; validators stay 4000.",
                "remainingTreatments": "Truncated output: cap only. Content rejection: cap plus "
                "previous validator feedback. No hand-written replacement questions.",
                "costScope": "New phase only; parent costs disclosed separately.",
            },
        )
    return journal, original


def export_phase(prepared, journal, directory):
    summary = export_review(prepared, journal, directory)
    state = journal.state
    summary.update(
        {
            "parentRun": state["parentRun"],
            "parentKnownCostUsd": state["parentKnownCostUsd"],
            "importedApprovedCount": len(state["importedApprovedSlotIds"]),
            "newlyApprovedCount": sum(
                state["slots"][s]["status"] == "SUCCESS" for s in state["targetFailedSlotIds"]
            ),
            "cumulativeKnownCostIncludingParentUsd": round(
                state["parentKnownCostUsd"] + state["knownCostUsd"], 10
            ),
            "trialPassed": state["trialPassed"],
        }
    )
    write_json(directory / "summary.json", summary)
    path = directory / "review.html"
    html = path.read_text(encoding="utf-8")
    notice = (
        f"<p class='notice'>이전 4,000토큰 실험의 통과 문항 "
        f"{summary['importedApprovedCount']}개를 포함합니다. "
        f"이번 단계에서 추가 통과: {summary['newlyApprovedCount']}개. "
        f"이번 단계 비용: ${state['knownCostUsd']:.6f}, "
        f"이전 단계 포함 누적: ${summary['cumulativeKnownCostIncludingParentUsd']:.6f}. "
        f"생성기 출력 상한 {state['policy']['generatorMaxOutputTokens']}, "
        f"검증기 출력 상한 {state['policy']['validatorMaxOutputTokens']}토큰.</p>"
    )
    path.write_text(html.replace("<nav>", notice + "<nav>", 1), encoding="utf-8")
    return summary


async def run(args, *, service_factory=None):
    mode = "LIVE" if args.execute else "DEMO"
    prepared = prepare_topic(args.config, args.data_dir)
    args.run_dir = args.run_dir.resolve()
    if args.run_dir == args.parent_run.resolve():
        raise ValueError("Keep the 4000-token experiment in its original folder")
    if not args.resume and args.run_dir.exists() and any(args.run_dir.iterdir()):
        raise ValueError("New phase needs an empty output directory")
    args.run_dir.mkdir(parents=True, exist_ok=True)
    with RunLock(args.run_dir):
        journal, original = initialize(args, prepared, mode)
        state = journal.state
        if mode == "LIVE":
            load_env_file(args.env_file)
            for key in ("QG_MODEL", "QV1_MODEL", "QV2_MODEL"):
                os.environ[key] = state["policy"]["models"][key]
            os.environ["LLM_MAX_RETRIES"] = os.environ["MAX_REVISIONS"] = "0"
        if args.phase == "remaining" and not state["trialPassed"]:
            raise ValueError("The 8000-token trial must pass before other failed slots run")
        for sid, entry in state["slots"].items():
            if entry["status"] == "RUNNING":
                raise ValueError("Interrupted recovery attempt needs review before resuming")
        target = {args.trial_slot} if args.phase == "trial" else set(state["targetFailedSlotIds"])
        if args.slots:
            if not set(args.slots) <= target:
                raise ValueError("Only failed parent slots in this phase may be selected")
            target = set(args.slots)
        try:
            for stage in prepared.stages:
                for slot in stage.slots:
                    if slot.slotId not in target or state["stopReason"]:
                        continue
                    entry = state["slots"][slot.slotId]
                    if entry["status"] == "SUCCESS":
                        continue
                    if entry["status"] == "FAILED" and not args.retry_failed:
                        continue
                    if len(entry["attempts"]) >= args.max_slot_attempts:
                        continue
                    feedback = None
                    if args.phase != "trial" or entry["attempts"]:
                        feedback = last_feedback(args.run_dir, entry) if entry["attempts"] else None
                        feedback = feedback or last_feedback(
                            args.parent_run, original["slots"][slot.slotId]
                        )
                    treatment = "OUTPUT_CAP_ONLY"
                    if feedback:
                        treatment = {
                            "CODE_RESPONSE_SCHEMA": "CAP_AND_SCHEMA_FEEDBACK",
                            "CODE_CHECKS": "CAP_AND_CODE_FEEDBACK",
                        }.get(feedback.get("feedbackSource"), "CAP_AND_VALIDATOR_FEEDBACK")
                    number = len(entry["attempts"]) + 1
                    relative = Path("attempts") / slot.slotId / f"attempt-{number:02d}"
                    directory = args.run_dir / relative
                    if directory.exists():
                        raise ValueError("Do not overwrite an earlier recovery attempt")
                    directory.mkdir(parents=True)
                    request = prepared.request(
                        stage, slot, current_bank(prepared, state, exclude_slot=slot.slotId)
                    )
                    write_json(directory / "request.json", request.model_dump(mode="json"))
                    write_json(
                        directory / "treatment.json",
                        {
                            "treatment": treatment,
                            "generatorMaxOutputTokens": args.generator_tokens,
                            "validatorMaxOutputTokens": args.validator_tokens,
                            "feedbackIssueCodes": [i["code"] for i in feedback["issues"]]
                            if feedback
                            else [],
                            "handEditedQuestion": False,
                        },
                    )
                    entry["status"] = "RUNNING"
                    entry["attempts"].append(
                        {
                            "directory": relative.as_posix(),
                            "status": "RUNNING",
                            "operation": "GENERATE",
                            "treatment": treatment,
                        }
                    )
                    journal.save()
                    factory = service_factory or (
                        demo_service if mode == "DEMO" else lambda _: service_from_environment()
                    )
                    original_service = factory(slot)
                    wrapped = []
                    for role, client in (
                        ("generator", original_service.dependencies.generator),
                        ("blind", original_service.dependencies.blind_solver),
                        ("content", original_service.dependencies.content_validator),
                    ):
                        client.max_output_tokens = (
                            args.generator_tokens if role == "generator" else args.validator_tokens
                        )
                        if getattr(client, "max_retries", 0):
                            raise ValueError("Recovery requires HTTP retries=0")
                        recorded = RecordedClient(
                            client, journal, directory, role, slot.slotId, number
                        )
                        wrapped.append(
                            FeedbackClient(recorded, feedback) if role == "generator" else recorded
                        )
                    service = QuestionGenerationService(
                        WorkflowDependencies(
                            original_service.dependencies.evidence,
                            original_service.dependencies.question_bank,
                            *wrapped,
                        ),
                        original_service.policy,
                    )
                    result = await service.generate(request)
                    result.update({"executionMode": mode, "recoveryTreatment": treatment})
                    write_json(directory / "result.json", result)
                    question = accepted_question(result, request)
                    entry["status"] = "SUCCESS" if question else "FAILED"
                    entry["attempts"][-1]["status"] = entry["status"]
                    if question:
                        entry["question"] = question
                        entry.pop("failure", None)
                        if slot.slotId == args.trial_slot:
                            state["trialPassed"] = True
                    else:
                        entry["failure"] = result.get("failure") or "EXPORT_CHECK_FAILED"
                    journal.save()
                    export_phase(prepared, journal, args.run_dir)
                    print(
                        json.dumps(
                            {
                                "slotId": slot.slotId,
                                "status": entry["status"],
                                "treatment": treatment,
                                "phaseCostUsd": state["knownCostUsd"],
                                "stopReason": state["stopReason"],
                            },
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
        finally:
            summary = export_phase(prepared, journal, args.run_dir)
        return summary


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--execute", action="store_true")
    mode.add_argument("--demo", action="store_true")
    p.add_argument("--parent-run", type=Path, required=True)
    p.add_argument("--run-dir", type=Path, required=True)
    p.add_argument("--phase", choices=["trial", "remaining"], default="trial")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--retry-failed", action="store_true")
    p.add_argument("--slot", action="append", dest="slots")
    p.add_argument("--trial-slot", default="1-2-Q03")
    p.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    p.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    p.add_argument("--env-file", type=Path, default=PROJECT_ROOT / ".env")
    p.add_argument("--generator-tokens", type=int, choices=[8000], default=8000)
    p.add_argument("--validator-tokens", type=int, choices=[4000], default=4000)
    p.add_argument("--max-slot-attempts", type=int, choices=[1, 2, 3], default=3)
    p.add_argument("--max-cost-usd", type=positive_money, default=1.0)
    return p


def main():
    args = parser().parse_args()
    try:
        summary = asyncio.run(run(args))
    except (ValueError, OSError) as exc:
        print(json.dumps({"status": "BLOCKED", "reason": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(summary, ensure_ascii=False))
    if summary["stopReason"] is not None:
        return 2
    if args.phase == "trial":
        return 0 if summary["trialPassed"] else 1
    return 0 if summary["acceptedCount"] == summary["expectedCount"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
