from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from pydantic import ValidationError

from question_generation.config import service_from_environment
from question_generation.demo import demo_service
from schemas.question_generation import GenerationRequest


async def run(arguments) -> int:
    request = GenerationRequest.model_validate_json(
        arguments.request.read_text(encoding="utf-8-sig")
    )
    if arguments.demo:
        if request.questionCount != 1:
            raise ValueError("The demo is a fixed one-question example")
        question_path = arguments.demo_question or arguments.request.with_name("question.json")
        service = demo_service(json.loads(question_path.read_text(encoding="utf-8-sig")))
    else:
        service = service_from_environment()
    result = await service.generate(request)
    result["executionMode"] = "DEMO" if arguments.demo else "LIVE"
    serialized = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
    if arguments.output:
        arguments.output.parent.mkdir(parents=True, exist_ok=True)
        arguments.output.write_text(serialized + "\n", encoding="utf-8")
    print(serialized)
    return 0 if result["status"] == "SUCCESS" else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Leren question generation (internal-1 contract)")
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--demo", action="store_true", help="Use fixed responses; no network calls")
    parser.add_argument("--demo-question", type=Path)
    arguments = parser.parse_args()
    try:
        code = asyncio.run(run(arguments))
    except (ValueError, ValidationError, OSError) as exc:
        # Configuration and file error messages are local; don't print invalid request contents.
        if isinstance(exc, ValidationError):
            message = "Request does not match the internal-1 schema"
        elif isinstance(exc, OSError):
            message = "Could not read or write the requested local file"
        else:
            message = str(exc)
        parser.exit(2, message + "\n")
    raise SystemExit(code)


if __name__ == "__main__":
    main()
