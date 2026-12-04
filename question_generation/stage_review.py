"""Readable review artifacts. The public question objects remain JSON 3.0."""

from __future__ import annotations

from collections import Counter
from html import escape
from pathlib import Path

from question_generation.pilot_runtime import write_json
from question_generation.workflow.nodes.common import candidate_digest


def export_review(prepared, journal, directory: Path):
    state = journal.state
    questions, assignments, sections = [], [], []
    mode = state["executionMode"]
    demo = mode == "DEMO"
    for stage in prepared.stages:
        cards, stage_questions = [], []
        for slot in stage.slots:
            entry = state["slots"].get(slot.slotId, {})
            question = entry.get("question") if entry.get("status") == "SUCCESS" else None
            if question is None:
                continue
            question_index = len(questions)
            questions.append(question)
            stage_questions.append(question)
            assignments.append(
                {
                    "slotId": slot.slotId,
                    "stageCode": stage.stageCode,
                    "stageType": stage.stageType,
                    "difficulty": slot.difficulty,
                    "questionIndex": question_index,
                    "conceptCode": question["conceptCode"],
                    "conceptId": None,
                    "reviewStatus": "DEMO_ONLY" if demo else "NEEDS_HUMAN_REVIEW",
                }
            )
            choices = "".join(
                f"<li>{escape(c['text'])}</li>"
                for c in sorted(question["choices"], key=lambda c: c["choiceNo"])
            )
            feedback = "".join(
                f"<p><b>{c['choiceNo']}번</b> {escape(c['feedbackText'])} "
                f"<small>{escape(c['misconceptionType'] or '정답')}</small></p>"
                for c in sorted(question["choices"], key=lambda c: c["choiceNo"])
            )
            cards.append(
                f"<article><small>{escape(slot.slotId)} · {escape(question['conceptCode'])}"
                f" · {escape(question['questionCategory'])}</small>"
                f"<h3>{escape(question['question'])}</h3><ol>{choices}</ol>"
                f"<details><summary>정답·해설·선택지 피드백 보기</summary>"
                f"<p><b>정답: {question['correctChoiceNo']}번</b></p>"
                f"<p>{escape(question['explanation'])}</p>"
                f"<p><b>다시 기억해요:</b> {escape(question['keyPoint'])}</p>{feedback}"
                f"<p>학습 목표: {escape(question['learningObjective'])}</p>"
                f"<p>근거 ID: {escape(', '.join(question['sourceIds']))}</p></details></article>"
            )
        complete = len(stage_questions) == len(stage.slots)
        write_json(
            directory / "stages" / f"{stage.stageCode}.json",
            {
                "executionMode": mode,
                "stageCode": stage.stageCode,
                "status": "COMPLETE_FOR_REVIEW" if complete else "PARTIAL",
                "expectedCount": len(stage.slots),
                "questions": stage_questions,
            },
        )
        sections.append(
            f"<section id='{escape(stage.stageCode)}'><h2>"
            f"{escape(stage.stageCode)} {escape(stage.title)} "
            f"<small>{len(stage_questions)}/{len(stage.slots)}문항</small></h2>"
            + ("".join(cards) or "<p>아직 검증을 통과한 문항이 없습니다.</p>")
            + "</section>"
        )
    expected = sum(len(s.slots) for s in prepared.stages)
    status = "COMPLETE_FOR_REVIEW" if len(questions) == expected else "PARTIAL_FOR_REVIEW"
    if mode == "PREPARE":
        status = "PREPARED_NO_API_CALLS"
    if state["stopReason"]:
        status = "STOPPED_" + state["stopReason"]
    summary = {
        "executionMode": mode,
        "status": status,
        "acceptedCount": len(questions),
        "expectedCount": expected,
        "knownCostUsd": state["knownCostUsd"],
        "totalCostUsd": state["knownCostUsd"] if state["costComplete"] else None,
        "costComplete": state["costComplete"],
        "providerCallCount": len(state["calls"]) if mode == "LIVE" else 0,
        "workflowCallCount": len(state["calls"]),
        "stopReason": state["stopReason"],
        "answerPositionCounts": dict(Counter(q["correctChoiceNo"] for q in questions)),
        "slotStatuses": {k: v["status"] for k, v in state["slots"].items()},
        "productionReady": False,
    }
    write_json(directory / "questions.json", questions)
    write_json(directory / "assignments.json", assignments)
    write_json(directory / "summary.json", summary)
    write_json(
        directory / "bank-snapshot.json",
        {
            "scope": "ISOLATED_EXPERIMENT_NOT_PRODUCTION_BANK",
            "bankSnapshot": {
                "complete": True,
                "questions": [
                    *[q.model_dump() for q in prepared.seed_bank.questions],
                    *[
                        {"questionId": "accepted:" + candidate_digest(q), "question": q["question"]}
                        for a, q in zip(assignments, questions)
                    ],
                ],
            },
        },
    )
    notice = (
        "오프라인 DEMO입니다. 생성·검증은 고정 응답이며 실제 학습용 문제가 아닙니다."
        if demo
        else "AI 검증 통과 문항입니다. 사람 검수·공식 개념 연결·DB 공개는 별도입니다."
    )
    if mode == "PREPARE":
        notice = "출제 설정과 근거만 준비했습니다. API 호출과 문제 생성은 아직 하지 않았습니다."
    models = state.get("policy", {}).get("models", {})
    model_line = " · ".join(
        f"{label}: {escape(str(models[key]))}"
        for label, key in (
            ("문제 생성", "QG_MODEL"),
            ("독립 풀이", "QV1_MODEL"),
            ("내용 검증", "QV2_MODEL"),
        )
        if key in models
    )
    body = (
        f"<h1>{escape(prepared.topic.title)} 문제 검수</h1>"
        f"<p class='notice'>{notice}</p><p>{escape(status)} · "
        f"{len(questions)}/{expected}문항 · 확인된 비용 ${state['knownCostUsd']:.6f}"
        f"{' (전체 비용 불명: 추가 호출 중단)' if not state['costComplete'] else ''}</p>"
        + (f"<p><small>{model_line}</small></p>" if model_line else "")
        + "<nav>"
        + " ".join(f"<a href='#{s.stageCode}'>{s.stageCode}</a>" for s in prepared.stages)
        + "</nav>"
        + "".join(sections)
    )
    source_rows = []
    for sid, origin in prepared.provenance["sources"].items():
        if "originUrl" in origin:
            label = f"{origin['publisher']} / {origin['sourceSection']}"
            url = origin["originUrl"]
            label = f"<a href='{escape(url, quote=True)}'>{escape(label)}</a>"
            label += " · 한국어 편집 요약 / 사람 검토 전 / 운영 승인 아님"
        else:
            record = origin["record"]
            label = escape(f"{origin['dataset'].upper()} / {record['term']}")
        source_rows.append(f"<li><b>{escape(sid)}</b>: {label}</li>")
    body += "<section><h2>근거 자료</h2><ul>" + "".join(source_rows) + "</ul></section>"
    html = (
        """<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>문제 검수</title><style>
body{max-width:960px;margin:36px auto;padding:0 20px;background:#f4f7fa;color:#183149;
font-family:'Malgun Gothic',sans-serif;line-height:1.75}section{margin-top:38px}
article{background:white;border:1px solid #dce6eb;border-radius:12px;padding:22px;margin:18px 0}
small{color:#587083;font-size:12px}li{padding:4px 0}summary{cursor:pointer;color:#087d78}
.notice{padding:16px;background:#fff1d7;border-radius:8px}nav a{margin-right:12px}
details{border-top:1px solid #dce6eb;padding-top:14px}a{color:#087d78}
</style>"""
        + body
        + "</html>"
    )
    (directory / "review.html").write_text(html, encoding="utf-8")
    lines = [
        f"{prepared.topic.title} · {mode} · {status}",
        f"검증 통과: {len(questions)}/{expected}문항",
        f"확인된 비용: ${state['knownCostUsd']:.6f}",
        notice,
        "",
    ]
    for assignment, question in zip(assignments, questions):
        lines += [assignment["slotId"], question["question"]]
        lines += [
            f"{c['choiceNo']}. {c['text']}"
            for c in sorted(question["choices"], key=lambda c: c["choiceNo"])
        ]
        lines += [
            f"정답: {question['correctChoiceNo']}번",
            question["explanation"],
            "핵심: " + question["keyPoint"],
            "근거: " + ", ".join(question["sourceIds"]),
            "",
        ]
    (directory / "questions.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary
