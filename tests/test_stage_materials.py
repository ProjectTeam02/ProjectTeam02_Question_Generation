import json
from copy import deepcopy

import pytest

from scripts.prepare_stage_materials import (
    GOAL_SOURCES,
    NEW_FORMULA,
    OLD_FORMULA,
    SOURCE_ID,
    build_classification,
    correct_formula,
    sha,
)


def write_rows(path, rows):
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


def test_correction_changes_only_one_formula_and_is_traceable_and_idempotent(tmp_path):
    path = tmp_path / "kdi.json"
    rows = [
        {"id": "other", "term": "다른 자료", "definition": "보존할 정의"},
        {
            "id": SOURCE_ID,
            "term": "복리이자",
            "definition": f"원금 A, 이율 r: {OLD_FORMULA}",
            "source_url": "https://example.org/original",
            "retrieved_at": "original-date",
        },
    ]
    write_rows(path, rows)
    original = path.read_bytes()
    log_path = tmp_path / "log.json"
    log = correct_formula(path, tmp_path / "backup", log_path)
    revised = json.loads(path.read_text(encoding="utf-8"))
    assert revised[0] == rows[0]
    assert revised[1]["definition"] == rows[1]["definition"].replace(OLD_FORMULA, NEW_FORMULA)
    assert revised[1]["retrieved_at"] == "original-date"
    assert revised[1]["source_url"] == rows[1]["source_url"]
    assert (tmp_path / "backup/kdi.json").read_bytes() == original
    assert log["beforeDatasetSha256"] == sha(original)
    assert all(case["pass"] for case in log["verification"]["examples"])
    before_second = path.read_bytes()
    assert correct_formula(path, tmp_path / "backup", log_path) == log
    assert path.read_bytes() == before_second


def test_unexpected_formula_is_not_automatically_rewritten(tmp_path):
    path = tmp_path / "kdi.json"
    write_rows(path, [{"id": SOURCE_ID, "definition": "unknown formula"}])
    before = path.read_bytes()
    with pytest.raises(ValueError, match="no automatic edit"):
        correct_formula(path, tmp_path / "backup", tmp_path / "log.json")
    assert path.read_bytes() == before
    assert not (tmp_path / "backup").exists()


def fixture_catalog(tmp_path):
    stages = []
    ids = {SOURCE_ID}
    for stage_no, goals in enumerate(GOAL_SOURCES, 1):
        candidates = sorted({key for goal in goals for key in goal})
        ids.update(candidates)
        stages.append(
            {
                "stageNo": stage_no,
                "stageName": f"Stage {stage_no}",
                "generationAttempts": len(goals),
                "pilotTopics": [f"Topic {i}" for i in range(len(goals))],
                "candidateSources": [{"sourceId": key} for key in candidates],
            }
        )
    path = tmp_path / "catalog.json"
    write_rows(
        path,
        [
            {"id": key, "term": key, "definition": "제공된 원문 근거입니다."}
            for key in sorted(ids | {"unreviewed-record"})
        ],
    )
    return {"kdi": path}, {"stages": stages}


def test_mapping_keeps_unreviewed_records_and_multiple_stage_links_separate(tmp_path):
    datasets, plan = fixture_catalog(tmp_path)
    mapping, manifest = build_classification(datasets, plan, {"sourceId": SOURCE_ID})
    by_id = {row["sourceId"]: row for row in mapping["sources"]}
    assert len(manifest["slots"]) == 30
    assert len(manifest["pilotPhases"]["first"]) == 9
    assert len(manifest["pilotPhases"]["remaining"]) == 21
    assert by_id["unreviewed-record"]["pilotStageNos"] == []
    assert by_id["unreviewed-record"]["status"] == "UNREVIEWED_NOT_SCHEDULED"
    assert by_id["bok2026-0179"]["pilotStageNos"] == [4]
    assert by_id["bok2026-0179"]["supportingStageNos"] == [3]
    assert by_id[SOURCE_ID]["pilotUsage"] == "NOT_SCHEDULED"
    assert all(slot["officialConceptCode"] is None for slot in manifest["slots"])


def test_goal_cannot_select_a_source_outside_its_stage_pool(tmp_path):
    datasets, plan = fixture_catalog(tmp_path)
    changed = deepcopy(plan)
    changed["stages"][0]["candidateSources"] = []
    with pytest.raises(ValueError, match="outside the reviewed stage pool"):
        build_classification(datasets, changed, {"sourceId": SOURCE_ID})


def test_duplicate_source_ids_across_datasets_are_rejected(tmp_path):
    datasets, plan = fixture_catalog(tmp_path)
    datasets["duplicate"] = datasets["kdi"]
    with pytest.raises(ValueError, match="unique across both"):
        build_classification(datasets, plan, {"sourceId": SOURCE_ID})
