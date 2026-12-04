from __future__ import annotations

from typing import Any

from schemas.question_generation import Question, SourceDocument


def build_blind_input(
    question: Question | dict[str, Any], documents: list[SourceDocument | dict[str, Any]]
) -> dict[str, Any]:
    """Construct an allowlisted object; never copy the generator conversation."""
    candidate = question.model_dump(mode="json") if isinstance(question, Question) else question
    evidence = [
        doc.model_dump(mode="json") if isinstance(doc, SourceDocument) else doc for doc in documents
    ]
    return {
        "question": candidate["question"],
        "choices": [
            {"choiceNo": choice["choiceNo"], "text": choice["text"]}
            for choice in candidate["choices"]
        ],
        "referenceMaterials": [
            {"sourceId": doc["sourceId"], "text": doc["text"]} for doc in evidence
        ],
    }
