"""Only the two additional boss slots may create new model calls."""

import copy

import pytest
from test_stage_runner import pilot as pilot

from question_generation.boss_extension import file_hashes, parser, run
from question_generation.pilot_runtime import write_json
from question_generation.stage_config import read_json
from question_generation.stage_runner import demo_service
from question_generation.stage_runner import run as run_parent


@pytest.fixture
async def extension(pilot):
    old_config, data, parent, parent_arguments = pilot
    await run_parent(parent_arguments("--demo"))
    config = old_config.parent / "01-economic-foundations-19.json"
    directory = parent.parent / "extended-sonnet-bank"
    original_files = file_hashes(parent)

    def arguments(*extra):
        return parser().parse_args(
            [
                "--demo",
                "--parent-run",
                str(parent),
                "--parent-config",
                str(old_config),
                "--config",
                str(config),
                "--data-dir",
                str(data),
                "--run-dir",
                str(directory),
                *extra,
            ]
        )

    return parent, directory, config, arguments, original_files


@pytest.mark.asyncio
async def test_extension_only_generates_two_new_boss_slots_and_retains_originals(extension):
    parent, directory, _, arguments, original_files = extension
    observed = []

    def factory(slot):
        observed.append(slot.slotId)
        return demo_service(slot)

    summary = await run(arguments(), service_factory=factory)
    assert observed == ["1-5-Q06", "1-5-Q07"]
    assert summary["acceptedCount"] == summary["expectedCount"] == 19
    assert summary["importedApprovedCount"] == 17
    assert summary["additionalApprovedCount"] == 2
    assert summary["bossInitialHp"] == 6
    assert summary["workflowCallCount"] == 6
    assert summary["knownCostUsd"] == 0.0
    state = read_json(directory / "state.json")
    assert {c["slotId"] for c in state["calls"]} == {"1-5-Q06", "1-5-Q07"}
    assert len(read_json(directory / "additional-boss-questions.json")) == 2
    assert len(read_json(directory / "questions.json")) == 19
    assert len(read_json(directory / "stages/1-5.json")["questions"]) == 7
    assert read_json(directory / "prepared-manifest.json")["questionCount"] == 19
    parent_state = read_json(parent / "state.json")
    for sid, entry in parent_state["slots"].items():
        assert state["slots"][sid]["question"] == entry["question"]
        assert state["slots"][sid]["importedFrom"] == str(parent.resolve())
    assert file_hashes(parent) == original_files

    for sid in ("1-5-Q06", "1-5-Q07"):
        calls = directory / state["slots"][sid]["attempts"][-1]["directory"] / "calls"
        generator = read_json(next(calls.glob("*-generator-input.json")))["userPayload"]
        blind = read_json(next(calls.glob("*-blind-input.json")))["userPayload"]
        bank = generator["existingQuestions"]
        assert len(bank) == 18 + (sid == "1-5-Q07")
        assert set(blind) == {"question", "choices", "referenceMaterials"}


@pytest.mark.asyncio
async def test_completed_extension_resume_never_recalls_an_approved_slot(extension):
    parent, directory, _, arguments, original_files = extension
    await run(arguments())
    before = copy.deepcopy(read_json(directory / "state.json"))

    def forbidden(_):
        raise AssertionError("Completed slots must not call any model")

    summary = await run(arguments("--resume", "--retry-failed"), service_factory=forbidden)
    assert summary["acceptedCount"] == 19
    assert read_json(directory / "state.json")["calls"] == before["calls"]
    assert read_json(directory / "state.json")["slots"] == before["slots"]
    assert file_hashes(parent) == original_files


@pytest.mark.asyncio
async def test_extension_rejects_drift_in_a_previously_generated_slot_before_model_calls(extension):
    parent, _, config, arguments, original_files = extension
    boss_path = config.parent / "../stages/1-5-seven.json"
    boss = read_json(boss_path)
    boss["slots"][0]["guidance"] += " 기존 출제 조건을 변경한 테스트."
    write_json(boss_path, boss)

    def forbidden(_):
        raise AssertionError("Configuration drift must be rejected before a model call")

    with pytest.raises(ValueError, match="previously generated slot"):
        await run(arguments(), service_factory=forbidden)
    assert file_hashes(parent) == original_files


@pytest.mark.asyncio
async def test_parent_historical_file_change_is_detected_on_resume(extension):
    parent, directory, _, arguments, _ = extension
    await run(arguments())
    before_calls = copy.deepcopy(read_json(directory / "state.json")["calls"])
    with (parent / "questions.txt").open("a", encoding="utf-8") as stream:
        stream.write("\nHistorical file changed by test.\n")

    def forbidden(_):
        raise AssertionError("Changed parent must be rejected before a model call")

    with pytest.raises(ValueError, match="Historical parent files changed"):
        await run(arguments("--resume"), service_factory=forbidden)
    assert read_json(directory / "state.json")["calls"] == before_calls
