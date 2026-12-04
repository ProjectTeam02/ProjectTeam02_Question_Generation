"""Both historical five-question and confirmed seven-question boss plans replay."""

import copy

import pytest
from pydantic import ValidationError
from test_stage_runner import pilot as pilot

from question_generation.pilot_runtime import write_json
from question_generation.stage_config import StageBlueprint, prepare_topic, read_json
from question_generation.stage_runner import run


def seven_boss(config):
    path = config.parent / "../stages/1-5.json"
    stage = read_json(path)
    stage["schemaVersion"] = "stage-plan-2"
    for number in (6, 7):
        slot = copy.deepcopy(stage["slots"][number - 6])
        slot["slotId"] = f"1-5-Q{number:02}"
        stage["slots"].append(slot)
    write_json(path, stage)
    return path


def test_new_stage_version_accepts_seven_slots_and_keeps_legacy_strict(pilot):
    config, data, _, _ = pilot
    prepared = prepare_topic(config, data)
    assert sum(len(stage.slots) for stage in prepared.stages) == 17
    path = seven_boss(config)
    prepared = prepare_topic(config, data)
    assert [len(stage.slots) for stage in prepared.stages] == [3, 3, 3, 3, 7]
    raw = read_json(path)
    raw["schemaVersion"] = "stage-plan-1"
    with pytest.raises(ValidationError, match="BOSS needs 5"):
        StageBlueprint.model_validate(raw)
    raw["schemaVersion"] = "stage-plan-2"
    raw["slots"] = raw["slots"][:5]
    with pytest.raises(ValidationError, match="BOSS needs 7"):
        StageBlueprint.model_validate(raw)


def test_duplicate_ids_are_rejected_in_extended_slots(pilot):
    config, data, _, _ = pilot
    path = seven_boss(config)
    raw = read_json(path)
    raw["slots"][-1]["slotId"] = "1-1-Q01"
    write_json(path, raw)
    with pytest.raises(ValueError, match="Slot IDs must be unique"):
        prepare_topic(config, data)


@pytest.mark.asyncio
async def test_extended_prepare_exports_nineteen_requests_without_api(pilot, monkeypatch):
    config, _, directory, arguments = pilot
    seven_boss(config)

    def forbidden(*_, **__):
        raise AssertionError("Preparation must not call a model or load credentials")

    monkeypatch.setattr("question_generation.stage_runner.load_env_file", forbidden)
    summary = await run(arguments(), service_factory=forbidden)
    assert summary["expectedCount"] == 19
    assert read_json(directory / "prepared-manifest.json")["questionCount"] == 19
    assert len(list((directory / "prepared-requests").glob("*.json"))) == 19


@pytest.mark.asyncio
async def test_default_demo_runs_every_configured_slot_and_exports_seven_boss_questions(pilot):
    config, _, directory, arguments = pilot
    seven_boss(config)
    summary = await run(arguments("--demo"))
    assert summary["acceptedCount"] == summary["expectedCount"] == 19
    assert summary["status"] == "COMPLETE_FOR_REVIEW"
    assert summary["workflowCallCount"] == 57
    assert len(read_json(directory / "questions.json")) == 19
    boss = read_json(directory / "stages/1-5.json")
    assert boss["expectedCount"] == len(boss["questions"]) == 7
