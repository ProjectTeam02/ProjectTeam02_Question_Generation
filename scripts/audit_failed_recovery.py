"""Export reproducible recovery notes and recovered-only questions. No API calls."""

from __future__ import annotations

import argparse
import hashlib
from collections import Counter, defaultdict
from decimal import Decimal
from html import escape
from pathlib import Path

from question_generation.pilot_runtime import write_json
from question_generation.stage_config import PROJECT_ROOT, read_json
from question_generation.workflow.nodes.common import candidate_digest
from schemas.question_generation import Question


def audit(directory: Path, plan_path: Path):
    state = read_json(directory / "state.json")
    plan = read_json(plan_path)
    parent_path = Path(state["parentRun"])
    if not (parent_path / "state.json").is_file():
        parent_path = directory.parent / parent_path.name
    parent = read_json(parent_path / "state.json")
    sonnet_path = directory.parent / "topic-1-sonnet"
    sonnet = read_json(sonnet_path / "state.json")
    changed = [
        name
        for name, expected in plan["parentFileHashes"].items()
        if not (parent_path / name).is_file()
        or hashlib.sha256((parent_path / name).read_bytes()).hexdigest() != expected
    ]
    imported_changes = [
        sid
        for sid in state["importedApprovedSlotIds"]
        if state["slots"][sid]["question"] != parent["slots"][sid]["question"]
    ]
    per_role = defaultdict(lambda: {"calls": 0, "costUsd": Decimal(0)})
    for call in state["calls"]:
        per_role[call["role"]]["calls"] += 1
        if call["costUsd"] is not None:
            per_role[call["role"]]["costUsd"] += Decimal(str(call["costUsd"]))
    records, questions, assignments, failures, check_errors = [], [], [], [], []
    for sid in sorted(state["targetFailedSlotIds"]):
        entry = state["slots"][sid]
        attempts = []
        for attempt in entry["attempts"]:
            path = directory / attempt["directory"]
            result = read_json(path / "result.json")
            history = result.get("validationHistory", [])
            latest = history[-1] if history else {}
            attempts.append(
                {
                    "path": str(path),
                    "status": attempt["status"],
                    "treatment": attempt["treatment"],
                    "failure": result.get("failure"),
                    "contentIssues": (latest.get("contentResult") or {}).get("issues", []),
                    "codeIssues": (latest.get("codeChecks") or {}).get("issues", []),
                    "providerAttempts": result["metrics"]["providerAttempts"],
                    "costUsd": result["metrics"]["totalCostUsd"],
                }
            )
            for source in (path / "calls").glob("*-blind-input.json"):
                if set(read_json(source)["userPayload"]) != {
                    "question",
                    "choices",
                    "referenceMaterials",
                }:
                    check_errors.append(f"{sid}: blind solver input fields changed")
        record = {"slotId": sid, "status": entry["status"], "attempts": attempts}
        records.append(record)
        if entry["status"] == "SUCCESS":
            question = entry["question"]
            Question.model_validate(question)
            final = read_json(directory / entry["attempts"][-1]["directory"] / "result.json")
            validation = final["validation"][0]
            if not (
                validation["candidateDigest"] == candidate_digest(question)
                and validation["blindResult"]["outcome"] == "UNIQUE_ANSWER"
                and validation["blindResult"]["independentChoiceNo"] == question["correctChoiceNo"]
                and validation["contentResult"]["decision"] == "APPROVE"
                and not validation["codeChecks"]["issues"]
            ):
                check_errors.append(f"{sid}: final validation mismatch")
            assignments.append({"slotId": sid, "questionIndex": len(questions)})
            questions.append(question)
        else:
            failures.append(record)
    total = Decimal(str(parent["knownCostUsd"])) + Decimal(str(state["knownCostUsd"]))
    accepted = sum(e["status"] == "SUCCESS" for e in state["slots"].values())
    original_trials = records[[r["slotId"] for r in records].index(state["trialSlotId"])]
    report = {
        "asOf": "2026-11-25",
        "scope": "FAILED_SLOTS_ONLY_RECOVERY",
        "parentRun": str(parent_path),
        "recoveryRun": str(directory),
        "baselineSonnet": {
            "approved": 17,
            "costUsd": sonnet["knownCostUsd"],
            "models": sonnet["policy"]["models"],
        },
        "baselineHaiku4000": {
            "approved": 7,
            "costUsd": parent["knownCostUsd"],
            "models": parent["policy"]["models"],
        },
        "recoveryPolicy": state["policy"],
        "trialHistory": original_trials,
        "importedApprovedCount": len(state["importedApprovedSlotIds"]),
        "newlyApprovedCount": len(questions),
        "acceptedCount": accepted,
        "unresolvedSlotIds": [r["slotId"] for r in failures],
        "phaseCostUsd": state["knownCostUsd"],
        "haikuCumulativeCostUsd": float(total),
        "costComplete": state["costComplete"],
        "stopReason": state["stopReason"],
        "rolesThisPhase": {k: {**v, "costUsd": float(v["costUsd"])} for k, v in per_role.items()},
        "treatmentCounts": dict(Counter(a["treatment"] for r in records for a in r["attempts"])),
        "verification": {
            "baselineFilesChecked": len(plan["parentFileHashes"]),
            "changedBaselineFiles": changed,
            "changedImportedQuestions": imported_changes,
            "newCallsOnImportedSlots": [
                c["callId"]
                for c in state["calls"]
                if c["slotId"] in state["importedApprovedSlotIds"]
            ],
            "validationErrors": check_errors,
            "inFlight": state["inFlight"],
        },
        "slots": records,
        "humanReviewStatus": "PENDING",
        "manualReviewNotes": [
            {
                "slotId": "1-5-Q01",
                "observation": "동시에 할 수 없다는 조건과 하나를 고르면 나머지를 포기한다는 "
                "해설 사이에 "
                "순차 수행 가능성이 없는지 사람이 확인해야 합니다.",
            },
            {
                "slotId": "1-5-Q03",
                "observation": "카페 약속의 다른 추가 비용이 없다는 전제가 필요한지 "
                "검토해야 합니다. "
                "문제는 즐거움과 독서 만족의 비교만 명시합니다.",
            },
            {
                "slotId": "1-5-Q02",
                "observation": "같은 시간에 하나만 선택한다는 조건을 더 명확히 할지 확인하고, "
                "해설의 기회비용이 없다는 표현은 예약금 자체에 한정되는지 검토해야 합니다.",
            },
        ],
        "limitations": [
            "Pass counts are this experiment's automated validation results, not accuracy scores.",
            "This phase inherits seven accepted 4000-token questions and the prior phase's cost.",
            "Feedback repairs change the input; "
            "their improvements cannot be attributed to token cap alone.",
            "Sonnet history includes code fixes, rechecks and manual edits; "
            "this is not a randomized trial.",
            "EXP concept/source identifiers and editorial sources "
            "require production review before DB import.",
            "The $1 phase budget is a pre-call reservation policy, "
            "not a provider hard spending cap.",
        ],
    }
    write_json(directory / "model-change-log-20261125.json", report)
    write_json(directory / "recovered-questions.json", questions)
    write_json(directory / "recovered-assignments.json", assignments)
    write_json(directory / "unresolved-failures.json", failures)
    note = [
        "Leren 문제 생성 모델·설정 변경 기록 / 2026-11-25",
        "",
        "목적: 기존 하이쿠 실패 10문항만 재생성. 통과한 7문항은 재호출·수정하지 않음.",
        "",
        "1. 모델과 설정 변경",
        "소넷 기준: 생성기·독립 풀이·내용 검증 모두 anthropic/claude-sonnet-5.5.",
        "하이쿠 비교: 생성기만 anthropic/claude-haiku-5.5, 두 검증기는 소넷 유지.",
        "이번 후속 단계: 생성기 출력 상한 4,000 → 8,000, 검증기는 4,000 유지.",
        "기존 프롬프트·개념·자료·학습목표·정답 위치 조건 유지. .env 모델 설정은 수정하지 않음.",
        "같은 요청의 내부 자동 수정과 HTTP 재시도는 0회. 실패 문항별 후속 생성은 최대 3회.",
        "",
        "2. 단일 문항 시험과 재시도 처리",
        "1-2-Q03 첫 시험은 상한만 변경: 출력 4,905토큰, 정상 JSON·정답 일치. "
        "내용 검증은 선택지 길이 불균형으로 REVISE.",
        "같은 문항의 두 번째 시험은 검증 피드백을 추가하여 APPROVE. 이후 나머지 실패 문항 진행.",
        "OUTPUT_CAP_ONLY: 상한만 변경. "
        "CAP_AND_VALIDATOR_FEEDBACK: 기존 후보와 내용 검증 지적도 전달.",
        "CAP_AND_SCHEMA_FEEDBACK: "
        "문항만 반환하고 내부 status/questions/error 포장이 빠진 오류를 생성기에 전달.",
        "CAP_AND_CODE_FEEDBACK: 코드 검사에서 발견한 비계산 조건 위반 등도 생성기에 전달.",
        "형식 오류를 코드가 자동 보정하여 통과시키지 않음. 재생성 후 전체 검증을 다시 수행.",
        "문항을 사람이 대신 작성하거나 검증 기준을 완화하지 않음. "
        "독립 풀이에는 생성 정답·피드백을 노출하지 않음.",
        "",
        "3. 현재 결과와 비용 (실제 제공자 사용량 기준)",
        f"소넷 기준: 17/17 통과, ${sonnet['knownCostUsd']:.7f}.",
        f"하이쿠 4,000 기준: 7/17 통과, ${parent['knownCostUsd']:.7f}.",
        f"이번 추가 통과: {len(questions)}개. 기존 7개 포함 현재 {accepted}/17개.",
        f"이번 단계 비용: ${state['knownCostUsd']:.7f}. 이전 하이쿠 단계 포함 누적: ${total:.7f}.",
        "소넷 실험 비용을 하이쿠 누적에 합산하지 않음. "
        "실패·검증·재생성 비용은 각 단계 비용에 포함.",
        f"미통과 문항: {', '.join(report['unresolvedSlotIds']) or '없음'}.",
        "",
        "4. 무결성 확인",
        f"원본 파일 {len(plan['parentFileHashes'])}개 해시 확인. 변경 파일: {changed}.",
        f"기존 통과 문항 변경: {imported_changes}. 새 검증 오류: {check_errors}.",
        "",
        "5. 보고서에 쓸 때 주의",
        "상한 확대는 잘린 JSON 문제를 개선했지만 "
        "선택지 품질·복수 정답 가능성·오개념 연결까지 보장하지 않음.",
        "상한만 바꾼 결과와 피드백까지 바꾼 결과를 분리해 설명해야 함.",
        "이번 단계만의 비용을 17문항 생성 총비용으로 쓰면 "
        "기존 7문항과 앞선 실패 비용이 빠지므로 부정확함.",
        "단일 실험의 자동 통과율은 모델의 일반적인 정확도·교육 효과·성능 동등성을 증명하지 않음.",
        "소넷 기준에는 코드 오류 수정·재검증·일부 수동 문항 수정이 포함되어 "
        "완전히 같은 조건의 대조 실험이 아님.",
        "운영 DB 저장·공개는 수행하지 않았으며 "
        "EXP 개념/출처 코드와 보충 자료는 별도 검수가 필요함.",
        "자동 검증 통과와 사람의 최종 검수는 구분함. 보스 1-5-Q01의 순차 수행 가능성, "
        "1-5-Q03의 다른 추가 비용 전제는 검수 시 다시 확인할 항목으로 남김.",
        "1-5-Q02도 같은 시간에 하나만 선택한다는 조건, "
        "예약금 자체만 대안 비교에서 제외한다는 해설 표현을 검수할 항목으로 남김.",
        "",
        "6. 문항별 시도 이력",
    ]
    for record in records:
        note.append(f"{record['slotId']} / {record['status']}")
        for n, attempt in enumerate(record["attempts"], 1):
            issues = [i["code"] for i in attempt["contentIssues"] + attempt["codeIssues"]]
            reason = ", ".join(issues) or (attempt["failure"] or {}).get("code", "없음")
            note.append(
                f"  {n}차: {attempt['treatment']} / {attempt['status']} / "
                f"${attempt['costUsd']:.7f} / 지적: {reason}"
            )
    (directory / "model-change-log-20261125.txt").write_text(
        "\n".join(note) + "\n", encoding="utf-8-sig"
    )
    cards = []
    for assignment, q in zip(assignments, questions, strict=True):
        choices = "".join(
            f"<li>{escape(c['text'])}</li>"
            for c in sorted(q["choices"], key=lambda c: c["choiceNo"])
        )
        cards.append(
            f"<article><p>{escape(assignment['slotId'])} · {escape(q['conceptCode'])}</p>"
            f"<h2>{escape(q['question'])}</h2><ol>{choices}</ol><details><summary>정답·해설</summary>"
            f"<p>정답 {q['correctChoiceNo']}번</p><p>{escape(q['explanation'])}</p>"
            f"<p>핵심: {escape(q['keyPoint'])}</p><p>출처: {escape(', '.join(q['sourceIds']))}</p>"
            "</details></article>"
        )
    html = (
        "<!doctype html><html lang='ko'><meta charset='utf-8'><title>실패 문항 재생성 결과</title>"
        "<style>body{font-family:system-ui;max-width:960px;margin:40px auto;"
        "padding:0 24px;line-height:1.7;background:#f4f7fb}"
        "article{background:white;padding:24px;margin:24px 0;border-radius:12px}"
        "h2{font-size:19px}li{margin:12px 0}</style>"
        f"<h1>실패 문항 재생성 결과 {len(questions)}개</h1>"
        "<p>기존 통과 7문항은 이 목록에서 제외했습니다. 검증을 통과한 재생성 문항만 표시합니다.</p>"
        + "".join(cards)
        + "</html>"
    )
    (directory / "recovered-review.html").write_text(html, encoding="utf-8")
    verification = report["verification"]
    assert not any(
        verification[k]
        for k in (
            "changedBaselineFiles",
            "changedImportedQuestions",
            "newCallsOnImportedSlots",
            "validationErrors",
            "inFlight",
        )
    ), verification
    return {
        k: report[k]
        for k in (
            "acceptedCount",
            "newlyApprovedCount",
            "unresolvedSlotIds",
            "phaseCostUsd",
            "haikuCumulativeCostUsd",
            "verification",
        )
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run-dir", type=Path, default=PROJECT_ROOT / "run-results/topic-1-haiku-8000"
    )
    parser.add_argument(
        "--plan", type=Path, default=PROJECT_ROOT / "plans/haiku-8000-recovery-plan-20261125.json"
    )
    args = parser.parse_args()
    print(audit(args.run_dir, args.plan))
