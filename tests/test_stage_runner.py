from __future__ import annotations

import copy
import json
import os
import shutil
from collections import Counter
from dataclasses import replace

import httpx
import pytest

from question_generation.checks import validate_candidate
from question_generation.evidence import InlineEvidenceProvider, SnapshotQuestionBank
from question_generation.llm import JsonCompletionClient
from question_generation.pilot_runtime import RunLock, open_journal
from question_generation.service import QuestionGenerationService
from question_generation.stage_config import (
    DEFAULT_CONFIG,
    PROJECT_ROOT,
    prepare_topic,
    read_json,
)
from question_generation.stage_runner import OfflineClient, demo_service, parser, run
from question_generation.workflow.ports import WorkflowDependencies
from schemas.question_generation import GenerationRequest


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def pilot(tmp_path):
    root = tmp_path / "project"
    shutil.copytree(PROJECT_ROOT / "configs", root / "configs")
    (root / "plans").mkdir()
    shutil.copyfile(
        PROJECT_ROOT / "plans/experiment-bank-seed-2026-11-25.json",
        root / "plans/experiment-bank-seed-2026-11-25.json",
    )
    data = tmp_path / "data"
    data.mkdir()
    registry = read_json(root / "configs/concepts/economic-foundations.json")
    ids = {s for c in registry["concepts"] for s in c["sourceIds"] if not s.startswith("EXP_")}
    for prefix, filename in (("kdi_", "kdi_terms.json"), ("bok", "bok_terms_2026.json")):
        save(
            data / filename,
            [
                {
                    "id": sid,
                    "term": "테스트 개념",
                    "definition": "테스트에 사용하는 고정 원문입니다.",
                }
                for sid in sorted(ids)
                if sid.startswith(prefix)
            ],
        )
    config = root / "configs/topics/01-economic-foundations.json"
    directory = tmp_path / "run"

    def arguments(*extras):
        return parser().parse_args(
            [
                "--config",
                str(config),
                "--data-dir",
                str(data),
                "--run-dir",
                str(directory),
                *extras,
            ]
        )

    return config, data, directory, arguments


def test_config_defines_17_slots_with_balanced_targets(pilot):
    config, data, _, _ = pilot
    for filename in ("kdi_terms.json", "bok_terms_2026.json"):
        (data / filename).unlink()
    prepared = prepare_topic(config, data)
    assert prepared.provenance["datasetHashes"] == {}
    assert [len(s.slots) for s in prepared.stages] == [3, 3, 3, 3, 5]
    slots = [q for s in prepared.stages for q in s.slots]
    assert Counter(s.correctChoiceNo for s in slots) == {1: 5, 2: 4, 3: 4, 4: 4}
    assert len(prepared.concepts) == 7
    for stage in prepared.stages:
        for slot in stage.slots:
            request = prepared.request(stage, slot, prepared.seed_bank)
            assert request.questionCount == 1
            assert request.conceptCode.startswith("EXP_")
            assert set(request.allowedSourceIds) <= prepared.sources.keys()
            assert request.learningObjectives == [slot.objective]
    for origin in prepared.provenance["sources"].values():
        if origin.get("textKind"):
            assert origin["productionApproved"] is False
            assert origin["reviewStatus"] == "ASSISTANT_CURATED_NOT_HUMAN_REVIEWED"


@pytest.mark.asyncio
async def test_prepare_uses_no_api_or_env_file(pilot, monkeypatch):
    _, _, directory, arguments = pilot

    def forbidden(*_):
        raise AssertionError("Preparation must not connect to a model or read .env")

    monkeypatch.setattr("question_generation.stage_runner.load_env_file", forbidden)
    summary = await run(arguments(), service_factory=forbidden)
    assert summary["status"] == "PREPARED_NO_API_CALLS"
    assert len(list((directory / "prepared-requests").glob("*.json"))) == 17
    assert not (directory / "state.json").exists()
    assert "API 호출과 문제 생성은 아직" in (directory / "review.html").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_full_demo_exports_all_stages_and_blind_input_has_no_answer_leaks(pilot):
    _, _, directory, arguments = pilot
    summary = await run(arguments("--demo"))
    assert summary["acceptedCount"] == 17
    assert summary["providerCallCount"] == 0
    assert summary["workflowCallCount"] == 51
    assert summary["totalCostUsd"] == 0
    questions = read_json(directory / "questions.json")
    assert len({q["question"] for q in questions}) == 17
    assert all("stageCode" not in q and q["schemaVersion"] == "3.0" for q in questions)
    assert len(read_json(directory / "assignments.json")) == 17
    assert len(read_json(directory / "bank-snapshot.json")["bankSnapshot"]["questions"]) == 18
    for path in (directory / "attempts").rglob("*-blind-input.json"):
        payload = read_json(path)["userPayload"]
        assert set(payload) == {"question", "choices", "referenceMaterials"}
        assert all(set(c) == {"choiceNo", "text"} for c in payload["choices"])
    assert "실제 학습용 문제가 아닙니다" in (directory / "review.html").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_resume_preserves_successes_and_adds_only_remaining_calls(pilot):
    _, _, directory, arguments = pilot
    first = await run(arguments("--demo", "--limit", "2"))
    state = read_json(directory / "state.json")
    first_calls = copy.deepcopy(state["calls"])
    assert first["acceptedCount"] == 2
    assert first["workflowCallCount"] == 6
    summary = await run(arguments("--demo", "--resume"))
    state = read_json(directory / "state.json")
    assert summary["acceptedCount"] == 17 and summary["workflowCallCount"] == 51
    assert state["calls"][:6] == first_calls
    assert all(len(entry["attempts"]) == 1 for entry in state["slots"].values())


@pytest.mark.asyncio
async def test_stage_and_individual_slot_selection(pilot):
    _, _, directory, arguments = pilot
    summary = await run(arguments("--demo", "--stage", "1-2"))
    assert summary["acceptedCount"] == 3
    summary = await run(arguments("--demo", "--resume", "--slot", "1-5-Q02"))
    assert summary["acceptedCount"] == 4
    assert len(read_json(directory / "stages/1-5.json")["questions"]) == 1


def cost_factory(cost):
    def factory(slot):
        service = demo_service(slot)
        for client in (
            service.dependencies.generator,
            service.dependencies.blind_solver,
            service.dependencies.content_validator,
        ):
            original_method = client.complete_json

            async def complete(
                *, system_prompt, user_payload, client=client, method=original_method
            ):
                value = await method(system_prompt=system_prompt, user_payload=user_payload)
                client.records[-1] = replace(
                    client.records[-1], costUsd=cost, model="MOCK_PROVIDER"
                )
                return value

            client.complete_json = complete
        return service

    return factory


@pytest.mark.asyncio
async def test_budget_reservation_stops_before_next_paid_call(pilot):
    _, _, directory, arguments = pilot
    summary = await run(
        arguments("--execute", "--env-file", "not-present", "--max-cost-usd", "0.4"),
        service_factory=cost_factory(0.1),
    )
    assert summary["stopReason"] == "BUDGET_STOP"
    assert summary["acceptedCount"] == 1 and summary["providerCallCount"] == 3
    assert summary["totalCostUsd"] == 0.3
    assert read_json(directory / "state.json")["inFlight"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cost,reason", [(None, "UNKNOWN_CALL_COST"), (0.2, "CALL_RESERVATION_EXCEEDED")]
)
async def test_unknown_cost_or_over_reservation_stops_further_calls(pilot, cost, reason):
    _, _, _, arguments = pilot
    summary = await run(
        arguments("--execute", "--env-file", "not-present"), service_factory=cost_factory(cost)
    )
    assert summary["stopReason"] == reason
    assert summary["providerCallCount"] == 1 and summary["acceptedCount"] == 0
    assert summary["totalCostUsd"] == cost


@pytest.mark.asyncio
async def test_config_change_refuses_resume(pilot):
    config, data, _, arguments = pilot
    await run(arguments("--demo", "--limit", "1"))
    path = config.parent.parent / "stages/1-1.json"
    value = read_json(path)
    value["slots"][0]["guidance"] += " 변경된 지침."
    save(path, value)
    with pytest.raises(ValueError, match="configuration changed"):
        await run(arguments("--demo", "--resume"))
    assert prepare_topic(config, data).fingerprint


@pytest.mark.asyncio
async def test_dataset_change_refuses_resume(pilot):
    config, data, _, arguments = pilot
    registry_path = config.parent.parent / "concepts/economic-foundations.json"
    registry = read_json(registry_path)
    registry["concepts"][0]["sourceIds"] = ["kdi_dic_fixture"]
    save(registry_path, registry)
    save(data / "kdi_terms.json", [{
        "id": "kdi_dic_fixture", "term": "테스트 모형",
        "definition": "경제 모형은 조건을 정하고 중요한 관계를 단순하게 설명한다.",
    }])
    await run(arguments("--demo", "--limit", "1"))
    path = data / "kdi_terms.json"
    value = read_json(path)
    value[0]["definition"] += " 수정."
    save(path, value)
    with pytest.raises(ValueError, match="configuration changed"):
        await run(arguments("--demo", "--resume"))


@pytest.mark.asyncio
async def test_crash_after_result_save_recovers_without_a_new_call(pilot):
    _, _, directory, arguments = pilot
    await run(arguments("--demo", "--slot", "1-2-Q01"))
    state = read_json(directory / "state.json")
    entry = state["slots"]["1-2-Q01"]
    entry["status"] = entry["attempts"][-1]["status"] = "RUNNING"
    entry.pop("question")
    save(directory / "state.json", state)

    def forbidden(_):
        raise AssertionError("Completed result must not be regenerated")

    summary = await run(
        arguments("--demo", "--resume", "--slot", "1-2-Q01"), service_factory=forbidden
    )
    assert summary["acceptedCount"] == 1 and summary["workflowCallCount"] == 3


@pytest.mark.asyncio
async def test_unresolved_provider_call_cannot_be_resumed(pilot):
    _, _, directory, arguments = pilot
    await run(arguments("--demo", "--limit", "1"))
    state = read_json(directory / "state.json")
    state["inFlight"] = {"callId": 4, "role": "generator"}
    save(directory / "state.json", state)
    with pytest.raises(ValueError, match="Interrupted paid call"):
        await run(arguments("--demo", "--resume"))


def broken_factory(slot):
    service = demo_service(slot)
    client = service.dependencies.generator
    original = client.complete_json

    async def broken(**kwargs):
        result = await original(**kwargs)
        result["questions"][0]["correctChoiceNo"] = 0
        return result

    client.complete_json = broken
    return service


@pytest.mark.asyncio
async def test_invalid_candidate_not_exported_and_failed_jobs_need_explicit_retry(pilot):
    _, _, directory, arguments = pilot
    flags = ["--demo", "--slot", "1-2-Q01"]
    first = await run(arguments(*flags), service_factory=broken_factory)
    assert first["acceptedCount"] == 0 and first["workflowCallCount"] == 1
    resumed = await run(arguments(*flags, "--resume"))
    assert resumed["acceptedCount"] == 0 and resumed["workflowCallCount"] == 1
    retried = await run(arguments(*flags, "--resume", "--retry-failed"))
    assert retried["acceptedCount"] == 1 and retried["workflowCallCount"] == 4
    assert len(read_json(directory / "state.json")["slots"]["1-2-Q01"]["attempts"]) == 2


@pytest.mark.asyncio
async def test_duplicate_from_an_earlier_slot_is_rejected(pilot):
    _, _, _, arguments = pilot

    def factory(slot):
        service = demo_service(slot)
        client = service.dependencies.generator
        original = client.complete_json

        async def repeated(**kwargs):
            result = await original(**kwargs)
            result["questions"][0]["question"] = "동일한 본문으로 생성된 테스트 문제는 무엇인가요?"
            return result

        client.complete_json = repeated
        return service

    summary = await run(arguments("--demo", "--limit", "2"), service_factory=factory)
    assert summary["acceptedCount"] == 1
    assert summary["slotStatuses"]["1-1-Q02"] == "FAILED"


def test_lock_blocks_parallel_run_and_releases_after_normal_exit(tmp_path):
    with RunLock(tmp_path):
        with pytest.raises(ValueError, match="locked"):
            with RunLock(tmp_path):
                pass
    assert not (tmp_path / ".runner.lock").exists()


@pytest.mark.parametrize("field,value", [("correctChoiceNo", 1), ("questionCategory", "SCENARIO")])
def test_requested_category_and_answer_position_are_code_checked(
    raw_request, raw_question, field, value
):
    raw_request["generationConstraints"] = {
        "correctChoiceNo": 2,
        "questionCategory": "APPLICATION",
        "guidance": "시험 조건",
    }
    if field == "correctChoiceNo":
        for c in raw_question["choices"]:
            if c["choiceNo"] in {1, 2}:
                c["choiceNo"] = 3 - c["choiceNo"]
    raw_question[field] = value
    _, checks = validate_candidate(raw_question, GenerationRequest.model_validate(raw_request))
    assert checks.officialValues == "FAIL"
    assert any(i.code == "GENERATION_CONSTRAINT_MISMATCH" for i in checks.issues)


def test_missing_source_is_rejected_before_execution(pilot):
    config, data, _, _ = pilot
    pack_path = config.parent.parent / "evidence/economic-foundations-supplement.json"
    pack = read_json(pack_path)
    pack["documents"].pop()
    save(pack_path, pack)
    with pytest.raises(ValueError, match="Missing source IDs"):
        prepare_topic(config, data)


def test_incomplete_seed_bank_is_rejected(pilot):
    config, data, _, _ = pilot
    path = config.parent.parent.parent / "plans/experiment-bank-seed-2026-11-25.json"
    value = read_json(path)
    value["bankSnapshot"]["complete"] = False
    save(path, value)
    with pytest.raises(ValueError, match="must be complete"):
        prepare_topic(config, data)


def test_configuration_is_relative_to_its_file_and_defaults_to_actual_project():
    assert DEFAULT_CONFIG == PROJECT_ROOT / "configs/topics/01-economic-foundations.json"
    assert read_json(DEFAULT_CONFIG)["scope"] == "EXPERIMENT_ONLY"


def test_existing_journal_requires_explicit_resume(tmp_path):
    path = tmp_path / "state.json"
    open_journal(path, "identity", "DEMO", {}, resume=False)
    with pytest.raises(ValueError, match="--resume"):
        open_journal(path, "identity", "DEMO", {}, resume=False)


@pytest.mark.asyncio
async def test_unrelated_output_folder_is_not_overwritten(pilot):
    _, _, directory, arguments = pilot
    directory.mkdir()
    original = directory / "questions.json"
    original.write_text("personal data", encoding="utf-8")
    with pytest.raises(ValueError, match="not empty"):
        await run(arguments("--prepare"))
    assert original.read_text(encoding="utf-8") == "personal data"


@pytest.mark.asyncio
async def test_live_http_adapter_path_with_mock_transport_and_no_credential_artifacts(pilot):
    _, _, directory, arguments = pilot
    captured = []
    secret = "test-credential-must-never-be-saved"

    def factory(slot):
        clients = []
        for role in ("generator", "blind", "content"):
            offline = OfflineClient(role, slot.slotId)

            async def handler(request, offline=offline, role=role):
                assert request.headers["Authorization"] == "Bearer " + secret
                body = json.loads(request.content)
                captured.append((role, body))
                output = await offline.complete_json(
                    system_prompt=body["messages"][0]["content"],
                    user_payload=json.loads(body["messages"][1]["content"]),
                )
                return httpx.Response(
                    200,
                    json={
                        "choices": [
                            {"message": {"content": json.dumps(output)}, "finish_reason": "stop"}
                        ],
                        "usage": {"cost": 0.01, "prompt_tokens": 100, "completion_tokens": 100},
                    },
                )

            clients.append(
                JsonCompletionClient(
                    "https://mock.invalid/v1",
                    secret,
                    "mock/model",
                    role,
                    transport=httpx.MockTransport(handler),
                    max_retries=0,
                )
            )
        return QuestionGenerationService(
            WorkflowDependencies(InlineEvidenceProvider(), SnapshotQuestionBank(), *clients)
        )

    summary = await run(
        arguments("--execute", "--env-file", "not-present", "--limit", "1"), service_factory=factory
    )
    assert summary["acceptedCount"] == 1 and summary["totalCostUsd"] == 0.03
    assert len(captured) == 3
    assert all(body["max_tokens"] == 4000 for _, body in captured)
    assert all([m["role"] for m in body["messages"]] == ["system", "user"] for _, body in captured)
    for path in directory.rglob("*"):
        if path.is_file():
            assert secret not in path.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_provider_error_cost_is_counted_without_saving_error_body(pilot):
    _, _, directory, arguments = pilot
    secret = "provider-error-body-must-not-be-written"

    def factory(slot):
        service = demo_service(slot)
        failed_client = JsonCompletionClient(
            "https://mock.invalid/v1",
            "test-only",
            "mock/model",
            "generator",
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    500, json={"error": {"message": secret}, "usage": {"cost": 0.005}}
                )
            ),
            max_retries=0,
        )
        return QuestionGenerationService(
            WorkflowDependencies(
                service.dependencies.evidence,
                service.dependencies.question_bank,
                failed_client,
                service.dependencies.blind_solver,
                service.dependencies.content_validator,
            )
        )

    summary = await run(
        arguments("--execute", "--env-file", "not-present", "--limit", "1"), service_factory=factory
    )
    assert summary["acceptedCount"] == 0
    assert summary["totalCostUsd"] == 0.005 and summary["providerCallCount"] == 1
    assert (
        read_json(directory / "state.json")["calls"][0]["providerAttempts"][0]["httpStatus"] == 500
    )
    for path in directory.rglob("*"):
        if path.is_file():
            assert secret not in path.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_prompt_change_refuses_resume(pilot, monkeypatch):
    _, _, _, arguments = pilot
    await run(arguments("--demo", "--limit", "1"))
    monkeypatch.setattr("question_generation.stage_runner.generation_prompt", lambda: "new prompt")
    with pytest.raises(ValueError, match="model policy changed"):
        await run(arguments("--demo", "--resume"))


@pytest.mark.asyncio
async def test_extra_failed_attempts_are_globally_limited(pilot):
    _, _, directory, arguments = pilot
    flags = ["--demo", "--slot", "1-2-Q01"]
    await run(arguments(*flags), service_factory=broken_factory)
    for _ in range(5):
        await run(arguments(*flags, "--resume", "--retry-failed"), service_factory=broken_factory)
    state = read_json(directory / "state.json")
    assert len(state["slots"]["1-2-Q01"]["attempts"]) == 4
    assert len(state["calls"]) == 4


@pytest.mark.asyncio
async def test_saved_stage_candidate_revalidation_reuses_question_and_excludes_itself(pilot):
    _, _, directory, arguments = pilot
    flags = ["--demo", "--slot", "1-2-Q01"]
    await run(arguments(*flags))
    question = read_json(directory / "questions.json")[0]
    question["question"] += " 조건이 명시된 상황입니다."
    path = directory / "edited-candidate.json"
    save(path, question)
    summary = await run(arguments(*flags, "--resume", "--revalidate-candidate", str(path)))
    assert summary["acceptedCount"] == 1 and summary["workflowCallCount"] == 5
    state = read_json(directory / "state.json")
    assert state["slots"]["1-2-Q01"]["question"] == question
    assert state["slots"]["1-2-Q01"]["attempts"][-1]["operation"] == "VALIDATE_EXISTING"
    assert [c["role"] for c in state["calls"][-2:]] == ["blind", "content"]
    # Repeating the same request must not bill a second time.
    repeated = await run(arguments(*flags, "--resume", "--revalidate-candidate", str(path)))
    assert repeated["workflowCallCount"] == 5


@pytest.mark.asyncio
async def test_model_overrides_are_scoped_to_run_and_do_not_edit_env_file(pilot, monkeypatch):
    _, _, directory, arguments = pilot
    env_path = directory.parent / "private.env"
    original = (
        "LLM_API_KEY=test-secret\nQG_MODEL=original/generator\n"
        "QV1_MODEL=original/blind\nQV2_MODEL=original/content\n"
    )
    env_path.write_text(original, encoding="utf-8")
    for key in ("LLM_API_KEY", "QG_MODEL", "QV1_MODEL", "QV2_MODEL"):
        monkeypatch.setenv(key, "before-test")
    observed = []

    def factory(slot):
        observed.append([os.environ[name] for name in ("QG_MODEL", "QV1_MODEL", "QV2_MODEL")])
        return demo_service(slot)

    await run(
        arguments(
            "--execute",
            "--env-file",
            str(env_path),
            "--limit",
            "1",
            "--generator-model",
            "anthropic/claude-haiku-5.5",
            "--blind-model",
            "anthropic/claude-sonnet-5.5",
            "--content-model",
            "anthropic/claude-sonnet-5.5",
        ),
        service_factory=factory,
    )
    assert observed == [
        ["anthropic/claude-haiku-5.5", "anthropic/claude-sonnet-5.5", "anthropic/claude-sonnet-5.5"]
    ]
    assert env_path.read_text(encoding="utf-8") == original
    assert read_json(directory / "state.json")["policy"]["models"]["QG_MODEL"].endswith("haiku-5.5")
