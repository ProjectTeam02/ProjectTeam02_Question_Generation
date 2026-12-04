"""Offline preparation: a traceable local correction and explicit source/stage maps.

This script never loads .env, imports model clients, or calls an external API.
Stage numbers are the agreed nine learning domains, not database stage UUIDs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from copy import deepcopy
from decimal import Decimal
from pathlib import Path, PureWindowsPath

DATE = "2026-11-25"
OLD_FORMULA = "A(1+n)^n"
NEW_FORMULA = "A(1+r)^n"
SOURCE_ID = "kdi_dic_1220"

# One source may support multiple goals; only the selected goal's sources are sent to the LLM.
GOAL_SOURCES = [
    [["bok2026-0161", "kdi_dic_733"], ["kdi_dic_2816"], ["kdi_dic_2817"], ["kdi_dic_2904"]],
    [
        ["kdi_dic_2051", "bok2026-0209"],
        ["bok2026-0347", "bok2026-0322"],
        ["bok2026-0405"],
        ["bok2026-0298", "bok2026-0353"],
    ],
    [
        ["bok2026-0044", "bok2026-0264"],
        ["bok2026-0234"],
        ["bok2026-0154"],
        ["bok2026-0044", "bok2026-0264"],
    ],
    [["kdi_dic_847", "bok2026-0179"], ["bok2026-0179"]],
    [["bok2026-0045", "bok2026-0627"], ["bok2026-0698", "bok2026-0226"], ["bok2026-0698"]],
    [["bok2026-0206", "kdi_dic_926"], ["bok2026-0206"]],
    [["bok2026-0435"], ["kdi_dic_866", "bok2026-0725"], ["bok2026-0725", "bok2026-0060"]],
    [
        ["bok2026-0599", "bok2026-0632", "bok2026-0019"],
        ["bok2026-0639", "bok2026-0624"],
        ["bok2026-0639", "bok2026-0624"],
        ["bok2026-0022"],
    ],
    [
        ["bok2026-0392"],
        ["bok2026-0276", "bok2026-0392"],
        ["bok2026-0607"],
        ["bok2026-0476", "bok2026-0477"],
    ],
]

SUPPORTING_LINKS = {
    "bok2026-0179": [3],
    "bok2026-0698": [3],
    "bok2026-0435": [9],
    "bok2026-0725": [9],
    "bok2026-0060": [9],
    "bok2026-0392": [7],
    "bok2026-0607": [7],
    "bok2026-0477": [8],
}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_rows(path: Path) -> list[dict]:
    rows = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(rows, list):
        raise ValueError("Dataset must be a list")
    return rows


def correct_formula(dataset: Path, backup_directory: Path, log_path: Path) -> dict:
    original_bytes = dataset.read_bytes()
    original_rows = json.loads(original_bytes.decode("utf-8-sig"))
    matches = [row for row in original_rows if row.get("id") == SOURCE_ID]
    if len(matches) != 1:
        raise ValueError("Compound source is missing or ambiguous")
    original = matches[0]
    if OLD_FORMULA not in original["definition"]:
        if NEW_FORMULA in original["definition"] and log_path.exists():
            log = json.loads(log_path.read_text(encoding="utf-8"))
            if (
                original != log["correctedRecord"]
                or sha(original_bytes) != log["afterDatasetSha256"]
            ):
                raise ValueError("Dataset changed after the recorded correction; review required")
            return log
        raise ValueError("Expected original formula was not found; no automatic edit performed")
    if original_bytes.count(OLD_FORMULA.encode()) != 1:
        raise ValueError("Formula occurrence is ambiguous; review required")
    # Keep whitespace, all other records and metadata byte-for-byte unchanged.
    corrected_bytes = original_bytes.replace(OLD_FORMULA.encode(), NEW_FORMULA.encode(), 1)
    corrected_rows = json.loads(corrected_bytes.decode("utf-8-sig"))
    changed = [
        before["id"]
        for before, after in zip(original_rows, corrected_rows, strict=True)
        if before != after
    ]
    if changed != [SOURCE_ID]:
        raise AssertionError("More than the intended source changed")
    corrected = next(row for row in corrected_rows if row["id"] == SOURCE_ID)
    if {key: value for key, value in original.items() if key != "definition"} != {
        key: value for key, value in corrected.items() if key != "definition"
    }:
        raise AssertionError("Source identity or original provenance changed")
    examples = []
    for principal, rate, periods, expected in [
        (100, "0.10", 1, "110"),
        (100, "0.10", 2, "121"),
        (1000000, "0.05", 2, "1102500"),
    ]:
        amount = Decimal(principal) * (Decimal(1) + Decimal(rate)) ** periods
        assert amount == Decimal(expected)
        examples.append(
            {
                "principal": principal,
                "ratePerPeriod": rate,
                "periods": periods,
                "futureValue": str(amount),
                "pass": True,
            }
        )
    backup = backup_directory / dataset.name
    backup.parent.mkdir(parents=True, exist_ok=True)
    if backup.exists() and backup.read_bytes() != original_bytes:
        raise ValueError("An incompatible backup already exists; no edit performed")
    if not backup.exists():
        backup.write_bytes(original_bytes)
    log = {
        "status": "LOCAL_EDITORIAL_CORRECTION",
        "asOf": DATE,
        "sourceId": SOURCE_ID,
        "dataset": str(dataset),
        "backup": str(backup),
        "changedFields": ["definition"],
        "beforeFormula": OLD_FORMULA,
        "afterFormula": NEW_FORMULA,
        "beforeDatasetSha256": sha(original_bytes),
        "afterDatasetSha256": sha(corrected_bytes),
        "originalRecord": deepcopy(original),
        "correctedRecord": corrected,
        "reason": "The definition names rate r and periods n; the base incorrectly used n as rate.",
        "formulaMeaning": "A*(1+r)^n with r as the rate per compounding period and n as periods.",
        "officialPublisherTextChanged": False,
        "originalPublisherPageReverified": False,
        "verification": {"changedRecordCount": 1, "examples": examples},
        "reference": "https://www.consumerfinance.gov/ask-cfpb/how-does-compound-interest-work-en-1683/",
        "pilotPolicy": "Correction recorded; non-numeric pilot retains selected sources.",
    }
    # Save provenance before changing the active data, then verify the resulting bytes.
    write_json(log_path, log)
    dataset.write_bytes(corrected_bytes)
    assert sha(dataset.read_bytes()) == log["afterDatasetSha256"]
    return log


def build_classification(
    datasets: dict[str, Path], plan: dict, correction: dict
) -> tuple[dict, dict]:
    lookup = {}
    identities = []
    for dataset_key, path in datasets.items():
        rows = load_rows(path)
        identities.append(
            {
                "datasetKey": dataset_key,
                "path": str(path),
                "sha256": sha(path.read_bytes()),
                "entries": len(rows),
            }
        )
        for row in rows:
            key = row["id"]
            if key in lookup:
                raise ValueError("Source IDs must be unique across both datasets")
            lookup[key] = (dataset_key, row)
    goals = []
    stage_sources = {}
    links: dict[str, set[int]] = {}
    for stage, topic_sources in zip(plan["stages"], GOAL_SOURCES, strict=True):
        stage_no = stage["stageNo"]
        if len(topic_sources) != stage["generationAttempts"]:
            raise ValueError("Stage allocation does not match topic source map")
        stage_sources[stage_no] = {source["sourceId"] for source in stage["candidateSources"]}
        for index, (topic, ids) in enumerate(
            zip(stage["pilotTopics"], topic_sources, strict=True), 1
        ):
            if not set(ids).issubset(stage_sources[stage_no]):
                raise ValueError("Goal source is outside the reviewed stage pool")
            for key in ids:
                if key not in lookup:
                    raise ValueError("Mapped source does not exist")
                links.setdefault(key, set()).add(stage_no)
            goals.append(
                {
                    "slotId": f"S{stage_no:02}-Q{index:02}",
                    "stageNo": stage_no,
                    "stageName": stage["stageName"],
                    "topic": topic,
                    "sourceIds": ids,
                    "officialConceptId": None,
                    "officialConceptCode": None,
                    "status": "SOURCES_SELECTED_NEEDS_GOAL_AND_MISCONCEPTION_DEFINITIONS",
                    "purpose": "One primary concept; no stage field added to Question JSON 3.0.",
                }
            )
    # Also register stage-pool alternatives not selected for an individual slot.
    for stage_no, ids in stage_sources.items():
        for key in ids:
            if key not in lookup:
                raise ValueError("Stage-pool source does not exist")
            links.setdefault(key, set()).add(stage_no)
    links[SOURCE_ID] = {4}
    records = []
    for key, (dataset_key, row) in lookup.items():
        pilot = sorted(links.get(key, set()))
        supporting = sorted(set(SUPPORTING_LINKS.get(key, [])) - set(pilot))
        entry = {
            "sourceId": key,
            "datasetKey": dataset_key,
            "term": row["term"],
            "definitionSha256": sha(row["definition"].encode("utf-8")),
            "pilotStageNos": pilot,
            "supportingStageNos": supporting,
            "status": "CURATED_PILOT_CANDIDATE" if pilot else "UNREVIEWED_NOT_SCHEDULED",
            "pilotUsage": "QUALITATIVE_ONLY" if pilot else "NOT_SCHEDULED",
        }
        if key == SOURCE_ID:
            entry.update(
                status="LOCALLY_CORRECTED_NOT_SELECTED_FOR_FIRST_PILOT",
                pilotUsage="NOT_SCHEDULED",
                correctionLog="kdi-compound-correction-2026-11-25.json",
            )
        records.append(entry)
    classification = {
        "schemaVersion": "material-map-1",
        "asOf": DATE,
        "stageReferenceType": "NINE_LEARNING_DOMAIN_ORDER_NOT_DATABASE_STAGE_UUID",
        "datasets": identities,
        "classificationMethod": (
            "Explicit pilot ID map; not automatic keywords or a completed corpus review."
        ),
        "statusMeaning": "Unreviewed is neither irrelevant nor automatically approved.",
        "rules": [
            "One source can support multiple stages; do not force a single stage.",
            "Choose stage/concept before generation; the model cannot override them.",
            "Keep stage/slot in the manifest, not extra Question JSON 3.0 fields.",
            "Node assigns DB stages after review; response concept/version must match the request.",
            "Pass only the slot's allowed source IDs and definitions to the models.",
            "Classification is selection, not factual or publishing-rights approval.",
        ],
        "summary": {
            "registeredSources": len(records),
            "curatedSourceCountIncludingCorrected": sum(
                bool(row["pilotStageNos"]) for row in records
            ),
            "unreviewedSourceCount": sum(not row["pilotStageNos"] for row in records),
            "selectedPilotCandidateSources": sum(
                row["status"] == "CURATED_PILOT_CANDIDATE" for row in records
            ),
            "correctedButNotSelected": sum(
                row["status"] == "LOCALLY_CORRECTED_NOT_SELECTED_FOR_FIRST_PILOT"
                for row in records
            ),
            "slotsPrepared": len(goals),
        },
        "sources": records,
    }
    manifest = {
        "status": "PREPARATION_ONLY_NO_API_CALLS",
        "asOf": DATE,
        "questionSchemaVersion": "3.0",
        "datasets": identities,
        "classificationFile": "material-classification-2026-11-25.json",
        "correctionSourceId": correction["sourceId"],
        "allocation": [
            {
                "stageNo": s["stageNo"],
                "stageName": s["stageName"],
                "attempts": s["generationAttempts"],
            }
            for s in plan["stages"]
        ],
        "pilotPhases": {
            "first": [g["slotId"] for g in goals if g["slotId"].endswith("Q01")],
            "remaining": [g["slotId"] for g in goals if not g["slotId"].endswith("Q01")],
        },
        "remainingBeforePaidRun": [
            "Review exact learning objectives and defined misconception allowlists per slot.",
            "Use official backend concepts or an explicitly labelled experiment registry.",
            "Implement the generic request builder/runner and cumulative budget stop checks.",
            "Carry previous accepted questions into the experiment bank for duplicate checks.",
        ],
        "slots": goals,
    }
    return classification, manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument(
        "--data", type=Path, help="Dataset directory, relative to the working directory"
    )
    arguments = parser.parse_args()
    project = arguments.project.resolve()
    data = (arguments.data or project.parent / "data_set" / "전처리만 한 데이터").resolve()
    plan_path = project / f"plans/stage-pilot-{DATE}.json"
    plan_bytes = plan_path.read_bytes()
    plan = json.loads(plan_bytes.decode("utf-8-sig"))
    snapshot = project / f"plans/history/stage-pilot-{DATE}.before-material-prep.json"
    if not snapshot.exists():
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes(plan_bytes)
    correction_path = project / f"plans/kdi-compound-correction-{DATE}.json"
    correction = correct_formula(
        data / "kdi_terms.json",
        project.parent / f".migration-backup/kdi-compound-{DATE}",
        correction_path,
    )
    datasets = {"kdi": data / "kdi_terms.json", "bok": data / "bok_terms_2026.json"}
    classification, manifest = build_classification(datasets, plan, correction)
    write_json(project / f"plans/material-classification-{DATE}.json", classification)
    write_json(project / f"plans/question-slot-manifest-{DATE}.json", manifest)
    paths_by_name = {path.name: path for path in datasets.values()}
    for dataset in plan["datasets"]:
        path = paths_by_name[PureWindowsPath(dataset["path"]).name]
        if path.is_relative_to(project):
            recorded_path = path.relative_to(project).as_posix()
        elif path.is_relative_to(project.parent):
            recorded_path = (Path("..") / path.relative_to(project.parent)).as_posix()
        else:
            recorded_path = str(path)
        dataset["path"] = recorded_path
        dataset["sha256"] = sha(path.read_bytes())
    for issue in plan["knownContentIssues"]:
        if issue["sourceId"] == SOURCE_ID:
            issue["policy"] = "LOCAL_FORMULA_CORRECTED_NOT_IN_FIRST_PILOT"
            issue["reason"] = (
                "Only A(1+n)^n -> A(1+r)^n corrected locally; backup and correction log retained."
            )
    plan["materialPreparation"] = {
        "asOf": DATE,
        "classificationFile": f"material-classification-{DATE}.json",
        "slotManifestFile": f"question-slot-manifest-{DATE}.json",
        "correctionLogFile": correction_path.name,
        "runtime": "Local Python 3.12 virtual environment reconnected after runtime update.",
    }
    plan["implementationPrerequisites"] = [
        item
        for item in plan["implementationPrerequisites"]
        if not item.startswith("The current local .venv")
    ]
    write_json(plan_path, plan)
    print(
        json.dumps(
            {
                "status": "PREPARED",
                **classification["summary"],
                "correction": correction_path.name,
                "newApiCalls": 0,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
