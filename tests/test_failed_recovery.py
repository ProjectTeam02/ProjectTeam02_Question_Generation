import copy

import pytest
from test_stage_runner import pilot as pilot

from question_generation.failed_recovery import FeedbackClient, last_feedback, parser, run
from question_generation.pilot_runtime import write_json
from question_generation.stage_config import read_json
from question_generation.stage_runner import demo_service
from question_generation.stage_runner import run as run_parent


@pytest.fixture
async def recovery(pilot):
    config, data, parent, arguments = pilot
    await run_parent(arguments("--demo"))
    state = read_json(parent / "state.json")
    keep = {"1-1-Q01", "1-1-Q02", "1-1-Q03", "1-2-Q01", "1-3-Q01", "1-3-Q02", "1-4-Q01"}
    for sid, entry in state["slots"].items():
        if sid in keep:
            continue
        entry["status"] = entry["attempts"][0]["status"] = "FAILED"
        entry.pop("question", None)
        path = parent / entry["attempts"][0]["directory"] / "result.json"
        result = read_json(path)
        result["status"] = "FAILED"
        result["failure"] = {"code": "REVISION_LIMIT_EXCEEDED"}
        result["validationHistory"][-1]["contentResult"] = {
            "decision": "REVISE",
            "issues": [
                {
                    "code": "AMBIGUOUS_CONDITIONS",
                    "field": "question",
                    "message": "조건 부족",
                    "suggestion": "조건을 명시하세요.",
                }
            ],
            "feedback": "조건 수정",
        }
        write_json(path, result)
    write_json(parent / "state.json", state)
    before = (parent / "state.json").read_bytes()
    target = parent.parent / "recovery-8000"

    def args(*extra):
        return parser().parse_args(
            [
                "--demo",
                "--parent-run",
                str(parent),
                "--run-dir",
                str(target),
                "--config",
                str(config),
                "--data-dir",
                str(data),
                *extra,
            ]
        )

    return parent, target, args, before


@pytest.mark.asyncio
async def test_trial_changes_generator_cap_only_and_imports_prior_successes(recovery):
    parent, target, args, before = recovery
    observed = []

    def factory(slot):
        service = demo_service(slot)
        for role, client in (
            ("generator", service.dependencies.generator),
            ("blind", service.dependencies.blind_solver),
            ("content", service.dependencies.content_validator),
        ):
            original = client.complete_json

            async def capture(
                *, system_prompt, user_payload, role=role, client=client, method=original
            ):
                observed.append((role, client.max_output_tokens, copy.deepcopy(user_payload)))
                return await method(system_prompt=system_prompt, user_payload=user_payload)

            client.complete_json = capture
        return service

    summary = await run(args(), service_factory=factory)
    assert summary["trialPassed"] is True
    assert summary["acceptedCount"] == 8 and summary["newlyApprovedCount"] == 1
    assert [item[:2] for item in observed] == [
        ("generator", 8000),
        ("blind", 4000),
        ("content", 4000),
    ]
    assert "revision" not in observed[0][2]
    assert (parent / "state.json").read_bytes() == before
    assert len(read_json(target / "state.json")["calls"]) == 3


@pytest.mark.asyncio
async def test_remaining_runs_only_failed_parent_slots_and_passes_feedback_to_generator(recovery):
    parent, target, args, before = recovery
    await run(args())
    observed = []

    def factory(slot):
        observed.append(slot.slotId)
        return demo_service(slot)

    summary = await run(args("--phase", "remaining", "--resume"), service_factory=factory)
    assert summary["acceptedCount"] == 17 and summary["newlyApprovedCount"] == 10
    assert len(observed) == 9
    state = read_json(target / "state.json")
    assert not set(observed) & set(state["importedApprovedSlotIds"])
    assert (parent / "state.json").read_bytes() == before
    path = target / state["slots"]["1-2-Q02"]["attempts"][-1]["directory"] / "calls"
    generator = read_json(next(path.glob("*-generator-input.json")))["userPayload"]
    blind = read_json(next(path.glob("*-blind-input.json")))["userPayload"]
    assert generator["revision"]["issues"][0]["code"] == "AMBIGUOUS_CONDITIONS"
    assert set(blind) == {"question", "choices", "referenceMaterials"}
    count = len(state["calls"])
    again = await run(args("--phase", "remaining", "--resume"), service_factory=factory)
    assert again["workflowCallCount"] == count


@pytest.mark.asyncio
async def test_other_slots_are_blocked_until_trial_passes(recovery):
    _, _, args, _ = recovery
    with pytest.raises(ValueError, match="trial must pass"):
        await run(args("--phase", "remaining"))


@pytest.mark.asyncio
async def test_approved_parent_slot_cannot_be_selected_for_regeneration(recovery):
    _, _, args, _ = recovery
    await run(args())
    with pytest.raises(ValueError, match="Only failed parent slots"):
        await run(args("--phase", "remaining", "--resume", "--slot", "1-1-Q01"))


@pytest.mark.asyncio
async def test_feedback_wrapper_retains_input_and_exposes_usage_records():
    class Client:
        records = []

        async def complete_json(self, **kwargs):
            return kwargs["user_payload"]

    payload = {"generationInput": {"questionCount": 1}}
    wrapper = FeedbackClient(Client(), {"issues": [{"code": "OTHER_CONTENT_ISSUE"}]})
    result = await wrapper.complete_json(system_prompt="rules", user_payload=payload)
    assert "revision" in result and "revision" not in payload
    assert wrapper.records == []


def test_invalid_flat_response_is_retried_with_schema_feedback_without_rewriting(tmp_path):
    directory = tmp_path / "attempt-01"
    raw = {"question": "원래 생성된 문항", "choices": []}
    write_json(directory / "calls/001-generator-output.json", raw)
    write_json(
        directory / "result.json",
        {
            "validationHistory": [],
            "failure": {"code": "MODEL_INVALID_RESPONSE"},
        },
    )
    feedback = last_feedback(tmp_path, {"attempts": [{"directory": "attempt-01"}]})
    assert feedback["candidate"] == raw
    assert feedback["feedbackSource"] == "CODE_RESPONSE_SCHEMA"
    assert feedback["issues"][0]["code"] == "INVALID_RESPONSE_ENVELOPE"
    assert feedback["contentResult"] is None
    assert read_json(directory / "calls/001-generator-output.json") == raw


def test_code_rejection_is_reported_separately_from_content_feedback(tmp_path):
    directory = tmp_path / "attempt-01"
    raw = {"question": "비계산 범위에 숫자가 들어간 문항", "choices": []}
    write_json(directory / "calls/001-generator-output.json", {"questions": [raw]})
    write_json(
        directory / "result.json",
        {
            "validationHistory": [
                {
                    "codeChecks": {"issues": [{"code": "CALCULATION_CHECK_NOT_SUPPORTED"}]},
                    "contentResult": None,
                }
            ],
            "failure": {"code": "CALCULATION_CHECK_INCOMPLETE"},
        },
    )
    feedback = last_feedback(tmp_path, {"attempts": [{"directory": "attempt-01"}]})
    assert feedback["candidate"] == raw
    assert feedback["feedbackSource"] == "CODE_CHECKS"
    assert feedback["issues"][0]["code"] == "CALCULATION_CHECK_NOT_SUPPORTED"
