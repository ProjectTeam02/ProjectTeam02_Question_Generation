import json
from pathlib import Path

import pytest

from scripts.compare_stage_runs import compare, summarize


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def fixture_run(directory: Path, generator, costs):
    question = {
        "question": "조건을 <script>로 해석하지 않는 테스트 문제입니다.",
        "explanation": "근거와 조건을 확인하는 설명입니다.",
        "correctChoiceNo": 1,
        "keyPoint": "핵심 원리",
        "choices": [{"choiceNo": i, "text": f"선택지 {i}"} for i in range(1, 5)],
    }
    calls = []
    for role, status, value in costs:
        calls.append(
            {
                "slotId": "1-1-Q01",
                "role": role,
                "costUsd": value,
                "providerAttempts": [{"status": status, "inputTokens": 10, "outputTokens": 20}],
            }
        )
    save(
        directory / "state.json",
        {
            "policy": {
                "models": {"QG_MODEL": generator, "QV1_MODEL": "sonnet", "QV2_MODEL": "sonnet"}
            },
            "calls": calls,
            "stopReason": None,
            "slots": {
                "1-1-Q01": {
                    "status": "SUCCESS",
                    "question": question,
                    "attempts": [
                        {"status": "FAILED", "directory": "attempts/first"},
                        {"status": "SUCCESS", "directory": "attempts/second"},
                    ],
                }
            },
        },
    )
    save(directory / "attempts/first/result.json", {"failure": {"code": "MODEL_INVALID_RESPONSE"}})
    save(
        directory / "prepared-manifest.json",
        {
            "questionCount": 1,
            "fingerprint": "same-sources-and-config",
            "stages": [{"stageCode": "1-1", "title": "예시", "slots": [{"slotId": "1-1-Q01"}]}],
        },
    )


def test_cost_normalization_retains_failed_and_revalidation_costs_separately(tmp_path):
    fixture_run(
        tmp_path,
        "sonnet",
        [
            ("generator", "FAILED", 0.001),
            ("generator", "SUCCESS", 0.002),
            ("blind", "SUCCESS", 0.02),
            ("content", "SUCCESS", 0.03),
            ("content", "SUCCESS", 0.04),
        ],
    )
    result, _, _ = summarize(tmp_path)
    assert result["operationalCostUsd"] == pytest.approx(0.093)
    assert result["firstTripletCostUsd"] == pytest.approx(0.052)
    assert result["additionalCostBeyondFirstTripletsUsd"] == pytest.approx(0.041)
    assert result["firstAttemptAcceptedCount"] == 0 and result["acceptedCount"] == 1


def test_comparison_verifies_controls_and_escapes_question_html(tmp_path):
    left, right = tmp_path / "left", tmp_path / "right"
    for path, model in [(left, "sonnet"), (right, "haiku")]:
        fixture_run(
            path,
            model,
            [
                ("generator", "SUCCESS", 0.01),
                ("blind", "SUCCESS", 0.02),
                ("content", "SUCCESS", 0.03),
            ],
        )
    output = tmp_path / "comparison"
    report = compare(left, right, output)
    assert all(report["checks"].values())
    assert report["operationalSavingPercent"] == 0
    html = output.with_suffix(".html").read_text(encoding="utf-8")
    assert "&lt;script&gt;" in html and "<script>" not in html
