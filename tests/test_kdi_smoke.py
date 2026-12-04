import hashlib
import json

import pytest

from scripts.run_kdi_smoke import load_explicit_env, prepare_request


def source_record():
    return {
        "id": "kdi_dic_2051",
        "term": "인플레이션",
        "definition": "상품들의 가격수준이 전반적으로 그리고 지속적으로 상승하는 현상.",
        "retrieved_at": "2026-10-24T13:37:40+00:00",
    }


def test_dataset_request_preserves_source_and_snapshot_identity(tmp_path):
    path = tmp_path / "kdi_terms.json"
    source = source_record()
    path.write_text(json.dumps([source], ensure_ascii=False), encoding="utf-8")
    request, provenance = prepare_request(path)
    assert request.questionCount == 1
    assert request.sourceDocuments[0].text == source["definition"]
    assert request.allowedSourceIds == [source["id"]]
    assert request.conceptCode.startswith("EXPERIMENT_")
    assert all(item.code.startswith("EXP_") for item in request.misconceptionDefinitions)
    assert provenance["datasetSha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert "sha256:" in request.sourceDocuments[0].documentVersion
    assert source["retrieved_at"] not in request.sourceDocuments[0].documentVersion


@pytest.mark.parametrize("rows", [[], [source_record(), source_record()]])
def test_absent_or_ambiguous_source_is_rejected_before_model_calls(tmp_path, rows):
    path = tmp_path / "kdi_terms.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    with pytest.raises(ValueError, match="missing or ambiguous"):
        prepare_request(path)


def test_env_file_is_read_as_allowlisted_data_and_not_modified(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    contents = '# test\nLLM_API_KEY="test-only-key"\nQG_MODEL=anthropic/test # note\nOTHER=x\n'
    path.write_text(contents, encoding="utf-8")
    monkeypatch.delenv("OTHER", raising=False)
    monkeypatch.setenv("LLM_API_KEY", "old")
    monkeypatch.setenv("QG_MODEL", "old")
    load_explicit_env(path)
    import os

    assert os.environ["LLM_API_KEY"] == "test-only-key"
    assert os.environ["QG_MODEL"] == "anthropic/test"
    assert "OTHER" not in os.environ
    assert path.read_text(encoding="utf-8") == contents
