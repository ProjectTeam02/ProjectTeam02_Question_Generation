"""Durable experiment journal, per-call budget guard and sanitized call artifacts."""

from __future__ import annotations

import os
from dataclasses import asdict, is_dataclass
from decimal import Decimal
from pathlib import Path

from question_generation.llm import ModelCallError
from question_generation.stage_config import read_json


def write_json(path: Path, value) -> None:
    import json

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


class PilotStop(ModelCallError):
    pass


class RunLock:
    def __init__(self, directory: Path):
        self.path = directory / ".runner.lock"

    def __enter__(self):
        try:
            descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise ValueError(
                "Run directory is locked; do not run two generators together"
            ) from None
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(str(os.getpid()))
        return self

    def __exit__(self, *_):
        self.path.unlink()


class Journal:
    def __init__(self, path: Path, state: dict):
        self.path, self.state = path, state

    def save(self):
        write_json(self.path, self.state)

    def begin_call(self, role: str, slot_id: str, attempt: int) -> int:
        state = self.state
        if state["inFlight"] is not None:
            raise PilotStop("UNRESOLVED_CALL", "An earlier provider call needs reconciliation")
        if state["stopReason"]:
            raise PilotStop(state["stopReason"], "The pilot is stopped")
        used = Decimal(str(state["knownCostUsd"]))
        policy = state["policy"]
        reserve = Decimal(str(policy["callReserveUsd"]))
        if used + reserve > Decimal(str(policy["maxCostUsd"])):
            state["stopReason"] = "BUDGET_STOP"
            self.save()
            raise PilotStop("BUDGET_STOP", "Not enough reserved budget for another provider call")
        call_id = len(state["calls"]) + 1
        state["inFlight"] = {"callId": call_id, "role": role, "slotId": slot_id, "attempt": attempt}
        # Persist intent BEFORE any network I/O. A crash must never look like a free retry.
        self.save()
        return call_id

    def end_call(self, records: list[dict], error_code: str | None):
        state = self.state
        pending = state["inFlight"]
        if pending is None:
            raise ValueError("No reserved call to complete")
        known = len(records) == 1 and records[0].get("costUsd") is not None
        value = Decimal(str(records[0]["costUsd"])) if known else None
        if value is not None and (not value.is_finite() or value < 0):
            value, known = None, False
        entry = {
            **pending,
            "providerAttempts": records,
            "errorCode": error_code,
            "costUsd": float(value) if known else None,
        }
        state["calls"].append(entry)
        if known:
            total = Decimal(str(state["knownCostUsd"])) + value
            state["knownCostUsd"] = float(total)
            if value > Decimal(str(state["policy"]["callReserveUsd"])):
                state["stopReason"] = "CALL_RESERVATION_EXCEEDED"
            if total >= Decimal(str(state["policy"]["maxCostUsd"])):
                state["stopReason"] = "BUDGET_STOP"
        else:
            state["costComplete"] = False
            state["stopReason"] = "UNKNOWN_CALL_COST"
        state["inFlight"] = None
        self.save()


class RecordedClient:
    def __init__(self, client, journal: Journal, directory: Path, role, slot_id, attempt):
        self.client, self.journal, self.directory = client, journal, directory
        self.role, self.slot_id, self.attempt = role, slot_id, attempt

    @property
    def records(self):
        return self.client.records

    async def complete_json(self, *, system_prompt, user_payload):
        call_id = self.journal.begin_call(self.role, self.slot_id, self.attempt)
        stem = self.directory / "calls" / f"{call_id:03d}-{self.role}"
        offset = len(self.records)
        error_code = None
        try:
            write_json(
                stem.with_name(stem.name + "-input.json"),
                {"systemPrompt": system_prompt, "userPayload": user_payload},
            )
            response = await self.client.complete_json(
                system_prompt=system_prompt, user_payload=user_payload
            )
            write_json(stem.with_name(stem.name + "-output.json"), response)
            return response
        except BaseException as exc:
            # Never retain a provider error body, key, environment or exception repr.
            error_code = getattr(exc, "code", "CALL_INTERRUPTED")
            raise
        finally:
            records = [asdict(r) if is_dataclass(r) else dict(r) for r in self.records[offset:]]
            self.journal.end_call(records, error_code)


def load_env_file(path: Path):
    """Read only known keys as data. No interpolation and no evaluation."""
    names = {
        "LLM_BASE_URL",
        "LLM_API_KEY",
        "QG_MODEL",
        "QV1_MODEL",
        "QV2_MODEL",
        "LLM_TIMEOUT_SECONDS",
        "JOB_TIMEOUT_SECONDS",
    }
    if not path.exists():
        return  # Existing process environment is also supported.
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, separator, value = line.strip().partition("=")
        if not separator or name.strip() not in names:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        else:
            value = value.partition(" #")[0].rstrip()
        os.environ[name.strip()] = value


def open_journal(path: Path, identity: str, mode: str, policy: dict, *, resume: bool):
    if path.exists():
        if not resume:
            raise ValueError("An execution journal exists; use --resume or a new run directory")
        state = read_json(path)
        if state["identity"] != identity or state["executionMode"] != mode:
            raise ValueError("Configuration, sources, bank or model policy changed; use a new run")
        if state["inFlight"] is not None:
            raise ValueError("Interrupted paid call: review state.json and provider usage first")
    else:
        if resume:
            raise ValueError("No execution journal exists to resume")
        state = {
            "schemaVersion": "stage-run-1",
            "identity": identity,
            "executionMode": mode,
            "policy": policy,
            "slots": {},
            "calls": [],
            "inFlight": None,
            "knownCostUsd": 0.0,
            "costComplete": True,
            "stopReason": None,
        }
    journal = Journal(path, state)
    journal.save()
    return journal
