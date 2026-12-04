"""Read saved experiments and write a cost/coverage comparison. No model calls."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from decimal import Decimal
from html import escape
from pathlib import Path
from statistics import mean

from question_generation.pilot_runtime import write_json
from question_generation.stage_config import read_json


def summarize(directory: Path):
    state = read_json(directory / "state.json")
    manifest = read_json(directory / "prepared-manifest.json")
    roles = defaultdict(lambda: {"calls": 0, "costUsd": Decimal(0), "input": 0, "output": 0})
    first_roles = {}
    unknown = 0
    for call in state["calls"]:
        role = call["role"]
        roles[role]["calls"] += 1
        if call["costUsd"] is None:
            unknown += 1
        else:
            roles[role]["costUsd"] += Decimal(str(call["costUsd"]))
        for record in call["providerAttempts"]:
            roles[role]["input"] += record.get("inputTokens") or 0
            roles[role]["output"] += record.get("outputTokens") or 0
            # First successful provider response per slot/role. Includes a judge's
            # REVISE/REJECT: provider success alone does not imply approved content.
            key = (call["slotId"], role)
            if record["status"] == "SUCCESS" and call["costUsd"] is not None:
                first_roles.setdefault(key, Decimal(str(call["costUsd"])))
    failures = []
    first_accepted = 0
    questions = []
    for slot_id, entry in state["slots"].items():
        first_accepted += entry["attempts"][0]["status"] == "SUCCESS"
        if entry["status"] == "SUCCESS":
            questions.append(entry["question"])
        for attempt in entry["attempts"]:
            if attempt["status"] == "FAILED":
                result = read_json(directory / attempt["directory"] / "result.json")
                failures.append(
                    {
                        "slotId": slot_id,
                        "operation": attempt.get("operation", "GENERATE"),
                        "reason": (result.get("failure") or {}).get("code"),
                        "attempt": attempt["directory"],
                    }
                )
    expected = manifest["questionCount"]
    first_path_complete = len(first_roles) == expected * 3
    first_cost = sum(first_roles.values(), Decimal(0))
    total = sum(
        (Decimal(str(c["costUsd"])) for c in state["calls"] if c["costUsd"] is not None), Decimal(0)
    )
    report = {
        "directory": str(directory.resolve()),
        "models": state["policy"]["models"],
        "acceptedCount": len(questions),
        "expectedCount": expected,
        "attemptedSlotCount": len(state["slots"]),
        "firstAttemptAcceptedCount": first_accepted,
        "failureHistory": failures,
        "unknownCostCalls": unknown,
        "operationalCostUsd": float(total) if unknown == 0 else None,
        "costPerAcceptedUsd": float(total / len(questions)) if questions and unknown == 0 else None,
        "firstTripletCostUsd": float(first_cost) if first_path_complete else None,
        "firstTripletCallsAvailable": len(first_roles),
        "additionalCostBeyondFirstTripletsUsd": float(total - first_cost)
        if first_path_complete
        else None,
        "firstTripletDefinition": "First successful provider response for generator/QV1/QV2 "
        "per slot. Failed HTTP calls, rejected JSON and rechecks are not included in this "
        "normalized cost. It is not a claim of approval in a single uninterrupted attempt.",
        "roles": {k: {**v, "costUsd": float(v["costUsd"])} for k, v in roles.items()},
        "meanQuestionCharacters": round(mean(len(q["question"]) for q in questions), 1)
        if questions
        else None,
        "meanExplanationCharacters": round(mean(len(q["explanation"]) for q in questions), 1)
        if questions
        else None,
        "answerPositionCounts": dict(Counter(q["correctChoiceNo"] for q in questions)),
        "stopReason": state["stopReason"],
        "firstTripletBySlotUsd": {
            slot: float(
                sum(first_roles[(slot, role)] for role in ("generator", "blind", "content"))
            )
            for slot in state["slots"]
            if all((slot, role) in first_roles for role in ("generator", "blind", "content"))
        },
        "completeForReview": len(questions) == expected and state["stopReason"] is None,
    }
    return report, state, manifest


def question_html(question):
    if question is None:
        return "<p>검증을 통과한 문항이 없습니다. 실패 이유는 실행 기록을 확인하세요.</p>"
    text = f"<h3>{escape(question['question'])}</h3><ol>"
    text += "".join(
        f"<li>{escape(c['text'])}</li>"
        for c in sorted(question["choices"], key=lambda x: x["choiceNo"])
    )
    return (
        text + "</ol><details><summary>정답·해설 보기</summary>"
        f"<p>정답 {question['correctChoiceNo']}번</p>"
        f"<p>{escape(question['explanation'])}</p>"
        f"<p>핵심: {escape(question['keyPoint'])}</p></details>"
    )


def compare(sonnet: Path, haiku: Path, output: Path):
    left, ls, lm = summarize(sonnet)
    right, rs, rm = summarize(haiku)
    checks = {
        "sameCurriculumSourceAndBaselineFingerprint": lm["fingerprint"] == rm["fingerprint"],
        "sameBlindModel": left["models"]["QV1_MODEL"] == right["models"]["QV1_MODEL"],
        "sameContentModel": left["models"]["QV2_MODEL"] == right["models"]["QV2_MODEL"],
    }
    report = {
        "scope": "GENERATOR_MODEL_COMPARISON_WITH_SONNET_VALIDATORS",
        "checks": checks,
        "sonnet": left,
        "haiku": right,
        "limitations": [
            "One run per generator; not a general accuracy or educational-effect study.",
            "Both arms use their own progressively accepted questions for duplicate checks.",
            "Sonnet history includes a quantity-detector fix, a key-limit failure and edits.",
            "First-triplet cost removes rechecks and other attempts but is a retrospective "
            "cost normalization, not a newly randomized controlled experiment.",
            "Passing the same Sonnet validators does not establish equal content quality.",
        ],
    }
    shared = sorted(
        slot
        for slot, entry in ls["slots"].items()
        if entry["status"] == "SUCCESS" and rs["slots"].get(slot, {}).get("status") == "SUCCESS"
    )
    shared_left = sum(left["firstTripletBySlotUsd"][slot] for slot in shared)
    shared_right = sum(right["firstTripletBySlotUsd"][slot] for slot in shared)
    report["sharedApprovedCohort"] = {
        "slots": shared,
        "count": len(shared),
        "sonnetFirstTripletCostUsd": round(shared_left, 10),
        "haikuFirstTripletCostUsd": round(shared_right, 10),
        "savingPercent": round((1 - shared_right / shared_left) * 100, 2) if shared_left else None,
        "qualification": "Survivor cohort only. Excludes failed slots, retries and rechecks; "
        "not the cost of obtaining a complete 17-question bank.",
    }
    if left["operationalCostUsd"] and right["operationalCostUsd"] is not None:
        report["operationalSavingPercent"] = round(
            (1 - right["operationalCostUsd"] / left["operationalCostUsd"]) * 100, 2
        )
    if left["firstTripletCostUsd"] and right["firstTripletCostUsd"] is not None:
        report["normalizedSavingPercent"] = round(
            (1 - right["firstTripletCostUsd"] / left["firstTripletCostUsd"]) * 100, 2
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    write_json(output.with_suffix(".json"), report)

    def money(value):
        return f"${value:.6f}" if value is not None else "미완료로 산출하지 않음"
    lines = [
        "경제 기초: Sonnet 생성기와 Haiku 생성기 비교",
        "",
        "문제 생성기만 변경. 독립 풀이와 내용 검증은 두 실험 모두 Sonnet 5.5.",
        "같은 17개 출제 자리·자료·목표·오개념 목록, 실험별 문제은행 분리.",
        "",
    ]
    for label, result in [("Sonnet", left), ("Haiku", right)]:
        lines += [
            label,
            f"  최종 검증 통과: {result['acceptedCount']}/{result['expectedCount']}",
            f"  첫 시도 통과: {result['firstAttemptAcceptedCount']}/{result['expectedCount']}",
            f"  전체 운영 비용: {money(result['operationalCostUsd'])}",
            f"  첫 생성·검증 호출 묶음 비용: {money(result['firstTripletCostUsd'])}",
            f"  통과 문항당 운영 비용: {money(result['costPerAcceptedUsd'])}",
            f"  생성기 전체 비용: ${result['roles'].get('generator', {}).get('costUsd')}",
            f"  실패 이력: {len(result['failureHistory'])}건",
            "",
        ]
    lines += [
        "첫 호출 묶음 비용은 자리별 생성기·독립 풀이·내용 검증기의 첫 정상 응답 비용입니다.",
        "HTTP 실패·JSON 실패·추가 재검증 비용은 전체 운영 비용에 포함하고 이 값에서는 제외합니다.",
        "소넷의 첫 시도 실패에는 코드 오탐과 키 한도 문제가 있어 모델 품질 오류와 구분해야 합니다.",
        "동일 검증기 통과가 학습 품질 동등성을 증명하지는 않습니다. 사람의 비교 검수가 필요합니다.",
    ]
    output.with_suffix(".txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    rows = []
    for label, key in [
        ("최종 통과 문항", "acceptedCount"),
        ("첫 시도 통과", "firstAttemptAcceptedCount"),
        ("전체 운영 비용(USD)", "operationalCostUsd"),
        ("첫 호출 묶음 비용(USD)", "firstTripletCostUsd"),
    ]:
        lv, rv = left[key], right[key]
        if key.endswith("Usd"):
            lv, rv = money(lv), money(rv)
        rows.append(f"<tr><th>{label}</th><td>{lv}</td><td>{rv}</td></tr>")
    cards = []
    for stage in lm["stages"]:
        cards.append(f"<h2>{escape(stage['stageCode'])} {escape(stage['title'])}</h2>")
        for slot in stage["slots"]:
            sid = slot["slotId"]
            pair = []
            for state in (ls, rs):
                entry = state["slots"].get(sid, {})
                pair.append(
                    question_html(
                        entry.get("question") if entry.get("status") == "SUCCESS" else None
                    )
                )
            cards.append(
                f"<h3>{escape(sid)}</h3><div class='pair'><article><b>Sonnet</b>"
                + pair[0]
                + "</article><article><b>Haiku</b>"
                + pair[1]
                + "</article></div>"
            )
    html = """<!doctype html><html lang='ko'><meta charset='utf-8'>
<meta name='viewport' content='width=device-width,initial-scale=1'><title>생성 모델 비교</title>
<style>body{font-family:'Malgun Gothic',sans-serif;max-width:1250px;margin:30px auto;
padding:0 20px;line-height:1.7;color:#183149;background:#f4f7fa}.pair{display:grid;
grid-template-columns:1fr 1fr;gap:18px}article{background:white;border:1px solid #dce6eb;
padding:20px;border-radius:10px}table{border-collapse:collapse;width:100%;background:white}
td,th{border:1px solid #dce6eb;padding:12px}summary{cursor:pointer;color:#087d78}
.note{background:#fff2da;padding:15px}@media(max-width:850px){.pair{grid-template-columns:1fr}}
</style><h1>경제 기초 생성 모델 비교</h1><p>생성기: Sonnet 5.5 / Haiku 5.5<br>
독립 풀이·내용 검증: 두 실험 모두 Sonnet 5.5</p><p class='note'>
소넷에는 코드 오류 수정·키 한도 중단·추가 재검증 이력이 있습니다.
전체 운영 비용과 첫 호출 묶음 비용을
구분해서 보세요. 검증기 통과만으로 두 모델의 품질이 같다고 결론 내릴 수 없습니다.</p>
<table><tr><th>항목</th><th>Sonnet</th><th>Haiku</th></tr>"""
    html += "".join(rows) + "</table>" + "".join(cards) + "</html>"
    output.with_suffix(".html").write_text(html, encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sonnet", type=Path, required=True)
    parser.add_argument("--haiku", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = compare(args.sonnet, args.haiku, args.output)
    print(
        json.dumps(
            {
                "sonnet": report["sonnet"]["acceptedCount"],
                "haiku": report["haiku"]["acceptedCount"],
                "output": str(args.output),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
