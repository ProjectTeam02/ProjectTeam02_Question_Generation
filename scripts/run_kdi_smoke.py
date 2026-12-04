"""Prepare or explicitly execute one live, non-calculation KDI smoke experiment.

Run from AI_generator with its virtual environment. No credentials are written
to the experiment artifacts, and this script does not change the .env file.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path

import httpx

from question_generation.config import service_from_environment
from question_generation.service import QuestionGenerationService
from question_generation.stage_config import DEFAULT_DATA_DIR
from question_generation.workflow.ports import WorkflowDependencies
from schemas.question_generation import GenerationRequest

ENV_NAMES = {
    "LLM_BASE_URL",
    "LLM_API_KEY",
    "QG_MODEL",
    "QV1_MODEL",
    "QV2_MODEL",
    "LLM_TIMEOUT_SECONDS",
    "LLM_MAX_RETRIES",
    "MAX_REVISIONS",
    "JOB_TIMEOUT_SECONDS",
}


def write_json(path: Path, value) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


def load_explicit_env(path: Path) -> None:
    """Load only known keys as data, without executing shell content."""
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        name, separator, value = text.partition("=")
        name = name.strip()
        if name not in ENV_NAMES:
            continue
        if not separator:
            raise ValueError(f"Invalid environment entry at line {number}")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        else:
            value = value.partition(" #")[0].rstrip()
        os.environ[name] = value


def prepare_request(dataset: Path) -> tuple[GenerationRequest, dict]:
    contents = dataset.read_bytes()
    data = json.loads(contents.decode("utf-8-sig"))
    if not isinstance(data, list):
        raise ValueError("KDI dataset must be a list")
    matches = [entry for entry in data if entry.get("id") == "kdi_dic_2051"]
    if len(matches) != 1 or not matches[0].get("definition", "").strip():
        raise ValueError("The selected inflation source is missing or ambiguous")
    source = matches[0]
    digest = hashlib.sha256(contents).hexdigest()
    request = GenerationRequest.model_validate(
        {
            "conceptCode": "EXPERIMENT_KDI_INFLATION",
            "conceptVersion": 1,
            "topic": "물가와 인플레이션",
            "difficulty": "EASY",
            "questionCount": 1,
            "learningObjectives": ["인플레이션을 전반적이고 지속적인 물가수준 상승으로 구분한다."],
            "allowedSourceIds": [source["id"]],
            "sourceDocuments": [
                {
                    "sourceId": source["id"],
                    "documentId": source["id"],
                    "documentVersion": "dataset-sha256:" + digest,
                    "text": source["definition"],
                    "approved": True,
                }
            ],
            "misconceptionDefinitions": [
                {
                    "code": "EXP_INFLATION_SINGLE_GOOD",
                    "description": (
                        "개별 상품의 가격 상승만으로 경제 전반의 인플레이션이라고 판단하는 혼동."
                    ),
                },
                {
                    "code": "EXP_INFLATION_TEMPORARY",
                    "description": "일시적인 가격 상승을 지속적인 전반적 물가수준 상승과 혼동.",
                },
                {
                    "code": "EXP_INFLATION_DEFLATION",
                    "description": "전반적인 물가수준의 하락을 상승인 인플레이션과 혼동.",
                },
            ],
            "bankSnapshot": {"complete": True, "questions": []},
            "calculationContext": {"kind": "NON_CALCULATION"},
        }
    )
    provenance = {
        "dataset": str(dataset.resolve()),
        "datasetSha256": digest,
        "datasetEntries": len(data),
        "sourceRecord": source,
        "scope": "Isolated one-question API experiment, not production question publication.",
        "conceptAndMisconceptions": (
            "Experiment-only labels and definitions, not official registry."
        ),
        "sourceApproval": (
            "Allowed for this user-requested experiment; not a new licensing approval."
        ),
        "documentVersionMeaning": "Dataset snapshot hash; retrieved_at is not publication version.",
        "bankScope": "An intentionally empty isolated experiment bank; no production bank queried.",
        "policy": {"questionCount": 1, "transportRetries": 0, "automaticRevisions": 0},
    }
    return request, provenance


class DiagnosticTransport(httpx.AsyncBaseTransport):
    def __init__(self, output: Path, secret: str):
        self.inner = httpx.AsyncHTTPTransport(retries=0)
        self.output = output
        self.secret = secret

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self.inner.handle_async_request(request)
        await response.aread()
        if response.status_code >= 400:
            detail = {"httpStatus": response.status_code}
            try:
                error = response.json().get("error", {})
                for name in ("code", "message"):
                    if name in error:
                        detail[name] = str(error[name]).replace(self.secret, "[REDACTED]")[:1000]
            except (ValueError, AttributeError, TypeError):
                pass
            write_json(self.output, detail)
        return response

    async def aclose(self):
        await self.inner.aclose()


class RecordingClient:
    def __init__(self, client, role: str, directory: Path):
        self.client = client
        self.role = role
        self.directory = directory

    @property
    def records(self):
        return self.client.records

    async def complete_json(self, *, system_prompt, user_payload):
        write_json(self.directory / f"{self.role}-input.json", user_payload)
        response = await self.client.complete_json(
            system_prompt=system_prompt, user_payload=user_payload
        )
        write_json(self.directory / f"{self.role}-output.json", response)
        return response


def write_summary(directory: Path, result: dict) -> None:
    metrics = result["metrics"]
    lines = [
        "KDI 인플레이션 실제 API 1문항 실험",
        f"결과: {result['status']}",
        f"모델 호출: {metrics['modelCalls']}회",
        f"전체 시간: {metrics['elapsedMs']}ms",
        f"전체 비용(USD): {metrics['totalCostUsd']}",
        "분류·오개념은 실험용이며 실제 문제은행에 저장하지 않았습니다.",
        "",
    ]
    if result["status"] == "SUCCESS":
        question = result["questions"][0]
        lines.append(question["question"])
        for choice in sorted(question["choices"], key=lambda item: item["choiceNo"]):
            lines.append(f"{choice['choiceNo']}. {choice['text']}")
        lines.extend(
            [
                "",
                f"정답: {question['correctChoiceNo']}번",
                f"해설: {question['explanation']}",
                f"핵심: {question['keyPoint']}",
            ]
        )
    else:
        lines.extend(
            [
                "실험은 검증된 문제를 반환하지 못했습니다.",
                json.dumps(result["failure"], ensure_ascii=False),
            ]
        )
    (directory / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


async def run(arguments) -> int:
    if arguments.output_dir.exists():
        raise ValueError("Choose a new output directory to preserve earlier experiment records")
    request, provenance = prepare_request(arguments.dataset)
    arguments.output_dir.mkdir(parents=True)
    write_json(arguments.output_dir / "request.json", request.model_dump(mode="json"))
    write_json(arguments.output_dir / "provenance.json", provenance)
    if not arguments.execute:
        print(json.dumps({"status": "PREPARED", "outputDirectory": str(arguments.output_dir)}))
        return 0
    load_explicit_env(arguments.env_file)
    os.environ["LLM_MAX_RETRIES"] = "0"
    os.environ["MAX_REVISIONS"] = "0"
    original = service_from_environment()
    wrapped = []
    for role, client in (
        ("generator", original.dependencies.generator),
        ("blind", original.dependencies.blind_solver),
        ("content", original.dependencies.content_validator),
    ):
        client.transport = DiagnosticTransport(
            arguments.output_dir / f"{role}-provider-error.json", os.environ["LLM_API_KEY"]
        )
        wrapped.append(RecordingClient(client, role, arguments.output_dir))
    service = QuestionGenerationService(
        WorkflowDependencies(
            original.dependencies.evidence, original.dependencies.question_bank, *wrapped
        ),
        original.policy,
    )
    result = await service.generate(request)
    result["executionMode"] = "LIVE"
    write_json(arguments.output_dir / "result.json", result)
    write_summary(arguments.output_dir, result)
    print(
        json.dumps(
            {
                "status": result["status"],
                "outputDirectory": str(arguments.output_dir),
                "modelCalls": result["metrics"]["modelCalls"],
                "costUsd": result["metrics"]["totalCostUsd"],
                "failure": result["failure"],
            },
            ensure_ascii=False,
        )
    )
    return 0 if result["status"] == "SUCCESS" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset", type=Path, default=DEFAULT_DATA_DIR / "kdi_terms.json"
    )
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--execute", action="store_true", help="Actually call the configured API")
    arguments = parser.parse_args()
    raise SystemExit(asyncio.run(run(arguments)))


if __name__ == "__main__":
    main()
