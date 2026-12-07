"""Strict local pilot configuration and ID-based source resolution."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, StrictInt, model_validator

from schemas.question_generation import (
    BankSnapshot,
    ContractModel,
    GenerationConstraints,
    GenerationRequest,
    MisconceptionDefinition,
    SourceDocument,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = PROJECT_ROOT.parent / "data_set" / "전처리만 한 데이터"
DEFAULT_CONFIG = PROJECT_ROOT / "configs/topics/01-economic-foundations.json"


def read_json(path: Path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON object key")
            result[key] = value
        return result

    return json.loads(
        path.read_text(encoding="utf-8-sig"),
        object_pairs_hook=unique,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Non-finite JSON number")),
    )


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")
    ).hexdigest()


class PilotConcept(ContractModel):
    code: str = Field(pattern=r"^EXP_[A-Z0-9_]+$")
    version: Annotated[StrictInt, Field(ge=1)]
    name: str = Field(min_length=1)
    sourceIds: list[str] = Field(min_length=1, max_length=10)
    objectives: list[str] = Field(min_length=1)
    misconceptions: list[MisconceptionDefinition] = Field(min_length=3)

    @model_validator(mode="after")
    def unique_values(self):
        for values in (
            self.sourceIds,
            self.objectives,
            [item.code for item in self.misconceptions],
        ):
            if any(not value.strip() for value in values) or len(set(values)) != len(values):
                raise ValueError("Concept lists must contain unique nonblank values")
        return self


class ConceptRegistry(ContractModel):
    scope: Literal["EXPERIMENT_ONLY"]
    concepts: list[PilotConcept] = Field(min_length=1)


class QuestionSlot(ContractModel):
    slotId: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    conceptCode: str
    supportingConceptCodes: list[str] = Field(default_factory=list)
    objective: str = Field(min_length=1)
    questionCategory: Literal["CONCEPT", "COMPARISON", "SCENARIO", "APPLICATION"]
    difficulty: Literal["EASY", "MEDIUM", "HARD"]
    correctChoiceNo: Annotated[StrictInt, Field(ge=1, le=4)]
    guidance: str = Field(min_length=1, max_length=2000)


class StageBlueprint(ContractModel):
    schemaVersion: Literal["stage-plan-1", "stage-plan-2"]
    stageCode: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    title: str = Field(min_length=1)
    stageType: Literal["NORMAL", "BOSS"]
    slots: list[QuestionSlot] = Field(min_length=1)

    @model_validator(mode="after")
    def count(self):
        boss_count = 7 if self.schemaVersion == "stage-plan-2" else 5
        expected = boss_count if self.stageType == "BOSS" else 3
        if len(self.slots) != expected:
            raise ValueError(
                f"{self.schemaVersion}: NORMAL needs 3 slots and BOSS needs {boss_count}"
            )
        return self


class TopicBlueprint(ContractModel):
    schemaVersion: Literal["topic-plan-1"]
    scope: Literal["EXPERIMENT_ONLY"]
    topicCode: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    title: str = Field(min_length=1)
    conceptRegistry: str
    supplementalSources: str
    bankSeed: str
    stageFiles: list[str] = Field(min_length=5, max_length=5)
    maxExtraAttempts: Annotated[StrictInt, Field(ge=0, le=20)] = 3


class SupplementSource(ContractModel):
    sourceId: str = Field(pattern=r"^EXP_SRC_[A-Z0-9_]+$")
    title: str
    text: str = Field(min_length=30, max_length=5000)
    originUrl: str = Field(pattern=r"^https://")
    publisher: str
    sourceSection: str
    checkedOn: str
    textKind: Literal["KOREAN_EDITORIAL_SUMMARY", "LEREN_ORIGINAL_MATERIAL"]
    reviewStatus: Literal["ASSISTANT_CURATED_NOT_HUMAN_REVIEWED"]
    experimentUse: Literal[True]
    productionApproved: Literal[False]


class SupplementalPack(ContractModel):
    scope: Literal["EXPERIMENT_ONLY"]
    documents: list[SupplementSource]


@dataclass
class PreparedTopic:
    topic: TopicBlueprint
    stages: list[StageBlueprint]
    concepts: dict[str, PilotConcept]
    sources: dict[str, SourceDocument]
    provenance: dict
    seed_bank: BankSnapshot
    fingerprint: str

    def request(self, stage: StageBlueprint, slot: QuestionSlot, bank: BankSnapshot):
        primary = self.concepts[slot.conceptCode]
        codes = [slot.conceptCode, *slot.supportingConceptCodes]
        source_ids = list(dict.fromkeys(s for code in codes for s in self.concepts[code].sourceIds))
        return GenerationRequest(
            conceptCode=primary.code,
            conceptVersion=primary.version,
            topic=self.topic.title,
            difficulty=slot.difficulty,
            questionCount=1,
            learningObjectives=[slot.objective],
            allowedSourceIds=source_ids,
            sourceDocuments=[self.sources[s] for s in source_ids],
            misconceptionDefinitions=primary.misconceptions,
            bankSnapshot=bank,
            generationConstraints=GenerationConstraints(
                questionCategory=slot.questionCategory,
                correctChoiceNo=slot.correctChoiceNo,
                guidance=(
                    f"구간: {stage.stageCode} {stage.title} ({stage.stageType}). "
                    f"주개념: {primary.name}. "
                    + slot.guidance
                    + " 숫자·금액・시간 길이·수식 없는 정성 문항으로 출제한다. "
                    "상황에 등장하는 다른 개념은 배경이며 주개념의 학습목표를 평가한다."
                ),
            ),
        )


def prepare_topic(config: Path, data_dir: Path) -> PreparedTopic:
    config = config.resolve()
    topic = TopicBlueprint.model_validate(read_json(config))
    base = config.parent
    registry = ConceptRegistry.model_validate(read_json(base / topic.conceptRegistry))
    concepts = {c.code: c for c in registry.concepts}
    if len(concepts) != len(registry.concepts):
        raise ValueError("Duplicate concept code")
    stages = [StageBlueprint.model_validate(read_json(base / name)) for name in topic.stageFiles]
    if len({s.stageCode for s in stages}) != 5:
        raise ValueError("Stage codes must be unique")
    if [s.stageType for s in stages] != ["NORMAL"] * 4 + ["BOSS"]:
        raise ValueError("Topic needs four normal stages followed by one boss")
    slots = [slot for stage in stages for slot in stage.slots]
    if len({slot.slotId for slot in slots}) != len(slots):
        raise ValueError("Slot IDs must be unique")
    for slot in slots:
        codes = [slot.conceptCode, *slot.supportingConceptCodes]
        if len(set(codes)) != len(codes) or any(code not in concepts for code in codes):
            raise ValueError("Missing or repeated concept reference")
        if slot.objective not in concepts[slot.conceptCode].objectives:
            raise ValueError("Slot objective is outside the concept registry")

    pack = SupplementalPack.model_validate(read_json(base / topic.supplementalSources))
    selected = {s for code in concepts for s in concepts[code].sourceIds}
    sources, origins, dataset_hashes = {}, {}, {}
    all_ids = set()
    for dataset, prefix, filename in (
        ("kdi", "kdi_", "kdi_terms.json"), ("bok", "bok", "bok_terms_2026.json"),
    ):
        if not any(source_id.startswith(prefix) for source_id in selected):
            continue
        path = data_dir / filename
        checksum = hashlib.sha256(path.read_bytes()).hexdigest()
        dataset_hashes[dataset] = checksum
        rows = read_json(path)
        if not isinstance(rows, list):
            raise ValueError("Dataset must be a list")
        for row in rows:
            sid = row["id"]
            if sid in all_ids:
                raise ValueError("Dataset source IDs must be unique")
            all_ids.add(sid)
            if sid not in selected:
                continue
            sources[sid] = SourceDocument(
                sourceId=sid,
                documentId=sid,
                documentVersion="dataset-sha256:" + checksum,
                text=row["definition"],
                approved=True,
            )
            origins[sid] = {
                "kind": "DATASET_ORIGINAL",
                "dataset": dataset,
                "record": row,
                "experimentUse": True,
                "productionApproval": "NOT_ASSERTED_BY_THIS_RUNNER",
            }
    for source in pack.documents:
        sid = source.sourceId
        if sid in all_ids:
            raise ValueError("Supplement source ID collision")
        all_ids.add(sid)
        if sid in selected:
            text_hash = hashlib.sha256(source.text.encode("utf-8")).hexdigest()
            sources[sid] = SourceDocument(
                sourceId=sid,
                documentId=sid,
                documentVersion="editorial-sha256:" + text_hash,
                text=source.text,
                approved=True,
            )
            origins[sid] = source.model_dump(mode="json")
    if not selected <= sources.keys():
        raise ValueError("Missing source IDs: " + ", ".join(sorted(selected - sources.keys())))
    seed_data = read_json(base / topic.bankSeed)
    seed = BankSnapshot.model_validate(seed_data["bankSnapshot"])
    if not seed.complete:
        raise ValueError("The isolated experiment seed must be complete")
    provenance = {
        "scope": "ISOLATED_EXPERIMENT_NOT_PRODUCTION_BANK",
        "datasetHashes": dataset_hashes,
        "sources": origins,
        "supplementPolicy": "Editorial Korean summaries, not publisher original text; "
        "experiment-only, not human-reviewed or approved for production.",
    }
    identity = {
        "topic": topic.model_dump(mode="json"),
        "stages": [s.model_dump(mode="json") for s in stages],
        "concepts": registry.model_dump(mode="json"),
        "provenance": provenance,
        "seedBank": seed.model_dump(mode="json"),
    }
    prepared = PreparedTopic(topic, stages, concepts, sources, provenance, seed, digest(identity))
    # Preflight every slot before creating any paid job.
    for stage in stages:
        for slot in stage.slots:
            prepared.request(stage, slot, seed)
    return prepared
