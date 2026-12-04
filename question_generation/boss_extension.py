"""Add only two Sonnet boss slots, retaining the original comparison bank."""

from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import json
import os
from pathlib import Path

from question_generation.config import service_from_environment
from question_generation.failed_recovery import FeedbackClient, last_feedback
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
    write_preparation,
)
from question_generation.workflow.nodes.generation import generation_prompt
from question_generation.workflow.ports import WorkflowDependencies
from question_generation.workflow.prompts import (
    BLIND_VALIDATION_SYSTEM_PROMPT,
    CONTENT_VALIDATION_SYSTEM_PROMPT,
)

ADDITIONAL_SLOTS = {"1-5-Q06", "1-5-Q07"}
SONNET = "anthropic/claude-sonnet-5.5"


def file_hashes(directory):
    return {
        p.relative_to(directory).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(directory.rglob("*"))
        if p.is_file()
    }


def initialize(args, prepared, mode):
    parent = args.parent_run.resolve()
    if args.run_dir == parent or args.run_dir.is_relative_to(parent):
        raise ValueError("Keep the original comparison run separate")
    old = prepare_topic(args.parent_config, args.data_dir)
    original = read_json(parent / "state.json")
    if read_json(parent / "prepared-manifest.json")["fingerprint"] != old.fingerprint:
        raise ValueError("Original configuration or sources changed")
    if original["executionMode"] != mode or original["inFlight"] or original["stopReason"]:
        raise ValueError("Parent must be a completed run of the same execution mode")
    if (parent / ".runner.lock").exists():
        raise ValueError("Parent run is active")
    prior = {q.slotId: q for s in old.stages for q in s.slots}
    slots = {q.slotId: (s, q) for s in prepared.stages for q in s.slots}
    if len(prior) != 17 or set(slots) - set(prior) != ADDITIONAL_SLOTS:
        raise ValueError("Extension must add exactly Q06 and Q07 to the existing17 slots")
    if prepared.provenance != old.provenance or prepared.seed_bank != old.seed_bank:
        raise ValueError("Keep the same source and seed-bank snapshot")
    for sid, q in prior.items():
        if sid not in slots or q != slots[sid][1]:
            raise ValueError("Do not alter a previously generated slot")
    if set(original["slots"]) != set(prior):
        raise ValueError("Parent slot list is incomplete")
    for sid, entry in original["slots"].items():
        if entry["status"] != "SUCCESS":
            raise ValueError("All17 parent slots must already be successful")
        stage, slot = slots[sid]
        result = read_json(parent / entry["attempts"][-1]["directory"] / "result.json")
        request = prepared.request(stage, slot, prepared.seed_bank)
        if accepted_question(result, request) != entry["question"]:
            raise ValueError("Imported question no longer matches its validation")
    models = original["policy"]["models"]
    if mode == "LIVE" and any(
        models.get(k) != SONNET for k in ("QG_MODEL", "QV1_MODEL", "QV2_MODEL")
    ):
        raise ValueError("Only extend the all-Sonnet bank")
    policy = {
        "models": models,
        "maxCostUsd": args.max_cost_usd,
        "callReserveUsd": 0.15,
        "maxOutputTokens": 4000,
        "maxRevisions": 0,
        "transportRetries": 0,
        "maxGenerationsPerAdditionalSlot": 3,
        "budgetSemantics": "NEW_PHASE_PRE_CALL_RESERVATION_NOT_PROVIDER_HARD_CAP",
    }
    identity = digest(
        {
            "parentState": original,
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
    journal = open_journal(args.run_dir / "state.json", identity, mode, policy, resume=args.resume)
    if "parentRun" not in journal.state:
        journal.state.update(
            {
                "parentRun": str(parent),
                "parentKnownCostUsd": original["knownCostUsd"],
                "importedApprovedSlotIds": sorted(prior),
                "additionalSlotIds": sorted(ADDITIONAL_SLOTS),
            }
        )
        for sid, entry in original["slots"].items():
            imported = copy.deepcopy(entry)
            for attempt in imported["attempts"]:
                attempt["directory"] = str((parent / attempt["directory"]).resolve())
            imported["importedFrom"] = str(parent)
            journal.state["slots"][sid] = imported
        for sid in ADDITIONAL_SLOTS:
            journal.state["slots"][sid] = {"status": "PENDING", "attempts": []}
        journal.save()
        write_json(args.run_dir / "parent-state-snapshot.json", original)
        write_json(args.run_dir / "parent-file-hashes.json", file_hashes(parent))
    if file_hashes(parent) != read_json(args.run_dir / "parent-file-hashes.json"):
        raise ValueError("Historical parent files changed")
    write_preparation(prepared, args.run_dir)
    return journal


def export(prepared, journal, directory):
    summary = export_review(prepared, journal, directory)
    state = journal.state
    questions = [
        state["slots"][s]["question"]
        for s in sorted(ADDITIONAL_SLOTS)
        if state["slots"][s]["status"] == "SUCCESS"
    ]
    summary.update(
        {
            "importedApprovedCount": 17,
            "additionalApprovedCount": len(questions),
            "parentKnownCostUsd": state["parentKnownCostUsd"],
            "cumulativeKnownCostIncludingParentUsd": round(
                state["parentKnownCostUsd"] + state["knownCostUsd"], 10
            ),
            "bossInitialHp": 6,
            "bossQuestionCount": 7,
        }
    )
    write_json(directory / "summary.json", summary)
    write_json(directory / "additional-boss-questions.json", questions)
    text = []
    for sid in sorted(ADDITIONAL_SLOTS):
        entry = state["slots"][sid]
        if entry["status"] != "SUCCESS":
            continue
        q = entry["question"]
        text.extend(
            [
                sid,
                q["question"],
                *[f"{c['choiceNo']}. {c['text']}" for c in q["choices"]],
                f"정답: {q['correctChoiceNo']}번",
                q["explanation"],
                "핵심: " + q["keyPoint"],
                "근거: " + ", ".join(q["sourceIds"]),
                "",
            ]
        )
    (directory / "additional-boss-questions.txt").write_text("\n".join(text), encoding="utf-8-sig")
    path = directory / "review.html"
    notice = (
        "<p class='notice'>기존 소넷17문항에 보스2문항을 추가한 결과입니다. "
        f"이번 추가 단계 비용 ${state['knownCostUsd']:.6f}, "
        f"이전 소넷 실험 포함 누적 ${summary['cumulativeKnownCostIncludingParentUsd']:.6f}. "
        "기존 모델 비교 실험과 비용 범위를 구분합니다. 보스 편성7문항·HP6 기준입니다.</p>"
    )
    path.write_text(
        path.read_text(encoding="utf-8").replace("<nav>", notice + "<nav>", 1), encoding="utf-8"
    )
    return summary


async def run(args, *, service_factory=None):
    args.run_dir = args.run_dir.resolve()
    mode = "LIVE" if args.execute else "DEMO"
    prepared = prepare_topic(args.config, args.data_dir)
    if not args.resume and args.run_dir.exists() and any(args.run_dir.iterdir()):
        raise ValueError("Use an empty output folder for the added boss questions")
    args.run_dir.mkdir(parents=True, exist_ok=True)
    with RunLock(args.run_dir):
        journal = initialize(args, prepared, mode)
        state = journal.state
        if mode == "LIVE":
            load_env_file(args.env_file)
            for key in ("QG_MODEL", "QV1_MODEL", "QV2_MODEL"):
                os.environ[key] = SONNET
            os.environ["LLM_MAX_RETRIES"] = os.environ["MAX_REVISIONS"] = "0"
        if any(e["status"] == "RUNNING" for e in state["slots"].values()):
            raise ValueError("Interrupted attempt needs review before resuming")
        try:
            for stage in prepared.stages:
                for slot in stage.slots:
                    if slot.slotId not in ADDITIONAL_SLOTS or state["stopReason"]:
                        continue
                    entry = state["slots"][slot.slotId]
                    if entry["status"] == "SUCCESS":
                        continue
                    if entry["status"] == "FAILED" and not args.retry_failed:
                        continue
                    if len(entry["attempts"]) >= 3:
                        continue
                    feedback = last_feedback(args.run_dir, entry)
                    number = len(entry["attempts"]) + 1
                    relative = Path("attempts") / slot.slotId / f"attempt-{number:02d}"
                    path = args.run_dir / relative
                    path.mkdir(parents=True, exist_ok=False)
                    request = prepared.request(stage, slot, current_bank(prepared, state))
                    write_json(path / "request.json", request.model_dump(mode="json"))
                    write_json(path / "feedback.json", feedback)
                    entry["status"] = "RUNNING"
                    entry["attempts"].append(
                        {
                            "directory": relative.as_posix(),
                            "status": "RUNNING",
                            "operation": "GENERATE",
                        }
                    )
                    journal.save()
                    factory = service_factory or (
                        demo_service if mode == "DEMO" else lambda _: service_from_environment()
                    )
                    service = factory(slot)
                    wrapped = []
                    for role, client in (
                        ("generator", service.dependencies.generator),
                        ("blind", service.dependencies.blind_solver),
                        ("content", service.dependencies.content_validator),
                    ):
                        client.max_output_tokens = 4000
                        recorded = RecordedClient(client, journal, path, role, slot.slotId, number)
                        wrapped.append(
                            FeedbackClient(recorded, feedback) if role == "generator" else recorded
                        )
                    result = await QuestionGenerationService(
                        WorkflowDependencies(
                            service.dependencies.evidence,
                            service.dependencies.question_bank,
                            *wrapped,
                        ),
                        service.policy,
                    ).generate(request)
                    result["executionMode"] = mode
                    write_json(path / "result.json", result)
                    question = accepted_question(result, request)
                    entry["status"] = "SUCCESS" if question else "FAILED"
                    entry["attempts"][-1]["status"] = entry["status"]
                    if question:
                        entry["question"] = question
                        entry.pop("failure", None)
                    else:
                        entry["failure"] = result.get("failure") or "EXPORT_CHECK_FAILED"
                    journal.save()
                    export(prepared, journal, args.run_dir)
                    print(
                        json.dumps(
                            {
                                "slotId": slot.slotId,
                                "status": entry["status"],
                                "phaseCostUsd": state["knownCostUsd"],
                            }
                        ),
                        flush=True,
                    )
        finally:
            summary = export(prepared, journal, args.run_dir)
        return summary


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--execute", action="store_true")
    mode.add_argument("--demo", action="store_true")
    p.add_argument("--parent-run", type=Path, default=PROJECT_ROOT / "run-results/topic-1-sonnet")
    p.add_argument("--parent-config", type=Path, default=DEFAULT_CONFIG)
    p.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "configs/topics/01-economic-foundations-19.json",
    )
    p.add_argument("--run-dir", type=Path, default=PROJECT_ROOT / "run-results/topic-1-sonnet-19")
    p.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    p.add_argument("--env-file", type=Path, default=PROJECT_ROOT / ".env")
    p.add_argument("--max-cost-usd", type=positive_money, default=0.75)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--retry-failed", action="store_true")
    return p


def main():
    try:
        result = asyncio.run(run(parser().parse_args()))
    except (ValueError, OSError) as exc:
        print(json.dumps({"status": "BLOCKED", "reason": str(exc)}))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    if result["stopReason"] or not result["costComplete"]:
        return 2
    return 0 if result["acceptedCount"] == result["expectedCount"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
