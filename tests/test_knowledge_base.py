from pathlib import Path

import pytest

from incidentlens.rag.store import chunk_document, load_documents

KB = Path(__file__).resolve().parents[1] / "knowledge_base"
DOCS = load_documents(KB)


def test_knowledge_base_present():
    ids = {d["meta"]["id"] for d in DOCS}
    assert {f"RB-{i:03d}" for i in range(1, 13)} <= ids and {f"REF-{i:03d}" for i in range(1, 7)} <= ids


@pytest.mark.parametrize("doc", DOCS, ids=lambda d: d["meta"].get("id", d["path"]))
def test_front_matter(doc):
    m = doc["meta"]
    for key in ("id", "title", "doc_type", "components", "failure_modes", "last_reviewed"):
        assert m.get(key) not in (None, ""), f"{doc['path']} missing {key}"
    if m["doc_type"] == "runbook":
        actionable = ("## Remediation", "## Mitigation", "## Procedure", "## Decision tree", "## Step 1")
        assert any(h in doc["body"] for h in actionable), f"{m['id']} has no actionable section"


def test_chunking_respects_size_and_keeps_titles():
    for d in DOCS:
        for c in chunk_document(d, 900, 150):
            assert c.text.startswith(d["meta"]["title"])
            assert len(c.text) <= 900 + len(d["meta"]["title"]) + len(c.section) + 10
            md = c.metadata()
            assert md["doc_id"] == d["meta"]["id"] and isinstance(md["components"], str)


def test_chunk_ids_unique():
    ids = [c.id for d in DOCS for c in chunk_document(d, 900, 150)]
    assert len(ids) == len(set(ids))
