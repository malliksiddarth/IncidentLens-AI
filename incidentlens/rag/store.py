"""RAG pipeline: ingestion, chunking, embeddings, ChromaDB storage and retrieval.

* Ingestion: Markdown runbooks/reference docs with YAML front matter.
* Chunking: one chunk per ``##`` section, long sections split into overlapping
  windows; each chunk is prefixed with the document title for context.
* Embeddings: Sentence Transformers (``all-MiniLM-L6-v2`` by default), computed
  locally and passed to Chroma explicitly.
* Storage: persistent ChromaDB collection with metadata (doc id, type,
  components, failure modes) for filtering.
* Retrieval: cosine similarity with optional component / doc-type filters and a
  graceful fallback to unfiltered search; every hit carries a citation.

CLI: ``python -m incidentlens.rag.store build`` / ``query "text"``
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

from incidentlens.config import get_settings

_FM = re.compile(r"^---\n(.*?)\n---\n(.*)$", re.S)


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


@dataclass
class Chunk:
    id: str
    doc_id: str
    title: str
    section: str
    text: str
    path: str
    doc_type: str
    components: list[str]
    failure_modes: list[str]

    def metadata(self) -> dict:
        md = {
            "doc_id": self.doc_id,
            "title": self.title,
            "section": self.section,
            "path": self.path,
            "doc_type": self.doc_type,
            "components": ",".join(self.components),
            "failure_modes": ",".join(self.failure_modes),
        }
        for c in self.components:
            md[f"comp_{_slug(c)}"] = True
        for f in self.failure_modes:
            md[f"fm_{_slug(f)}"] = True
        return md


@dataclass
class RetrievedChunk:
    chunk_id: str
    doc_id: str
    title: str
    section: str
    text: str
    path: str
    score: float
    doc_type: str
    components: str
    failure_modes: str
    filtered: bool

    @property
    def citation(self) -> str:
        return f"[{self.doc_id}] {self.title} § {self.section} ({self.path})"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["citation"] = self.citation
        return d


def load_documents(kb_dir: Path) -> list[dict]:
    docs = []
    for p in sorted(kb_dir.rglob("*.md")):
        raw = p.read_text(encoding="utf-8")
        m = _FM.match(raw)
        meta, body = (yaml.safe_load(m.group(1)), m.group(2)) if m else ({}, raw)
        docs.append({"path": str(p.relative_to(kb_dir.parent)), "meta": meta or {}, "body": body})
    return docs


def chunk_document(doc: dict, chunk_size: int, overlap: int) -> list[Chunk]:
    meta = doc["meta"]
    doc_id = meta.get("id") or Path(doc["path"]).stem
    title = meta.get("title") or doc_id
    sections: list[tuple[str, str]] = []
    current, buf = "Overview", []
    for line in doc["body"].splitlines():
        if line.startswith("## "):
            if "".join(buf).strip():
                sections.append((current, "\n".join(buf).strip()))
            current, buf = line[3:].strip(), []
        elif line.startswith("# "):
            continue
        else:
            buf.append(line)
    if "".join(buf).strip():
        sections.append((current, "\n".join(buf).strip()))

    chunks: list[Chunk] = []
    for section, text in sections:
        pieces = [text]
        if len(text) > chunk_size:
            pieces, start = [], 0
            while start < len(text):
                end = min(len(text), start + chunk_size)
                if end < len(text):  # prefer to cut at a line break
                    cut = text.rfind("\n", start + chunk_size // 2, end)
                    end = cut if cut > 0 else end
                pieces.append(text[start:end].strip())
                if end >= len(text):
                    break
                start = max(end - overlap, start + 1)
        for i, piece in enumerate(pieces):
            chunks.append(
                Chunk(
                    id=f"{doc_id}::{_slug(section)}::{i}",
                    doc_id=doc_id,
                    title=title,
                    section=section,
                    text=f"{title} — {section}\n{piece}",
                    path=doc["path"],
                    doc_type=meta.get("doc_type", "runbook"),
                    components=list(meta.get("components") or []),
                    failure_modes=list(meta.get("failure_modes") or []),
                )
            )
    return chunks


class RunbookRetriever:
    _model_cache: dict = {}

    def __init__(self, persist_dir: Path | None = None, collection: str | None = None) -> None:
        import chromadb

        self.s = get_settings()
        self.persist_dir = Path(persist_dir or self.s.chroma_dir)
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self.client = chromadb.PersistentClient(path=str(self.persist_dir))
        self.collection_name = collection or self.s.rag_collection
        self.collection = self.client.get_or_create_collection(self.collection_name, metadata={"hnsw:space": "cosine"})

    @property
    def model(self):
        name = self.s.embedding_model
        if name not in self._model_cache:
            from sentence_transformers import SentenceTransformer

            try:  # use the local cache without contacting the Hub when the model is already downloaded
                self._model_cache[name] = SentenceTransformer(name, device="cpu", local_files_only=True)
            except Exception:
                self._model_cache[name] = SentenceTransformer(name, device="cpu")
        return self._model_cache[name]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return self.model.encode(texts, normalize_embeddings=True, show_progress_bar=False).tolist()

    def build_index(self, kb_dir: Path | None = None, reset: bool = True) -> dict:
        kb_dir = Path(kb_dir or self.s.knowledge_base_dir)
        if reset:
            self.client.delete_collection(self.collection_name)
            self.collection = self.client.get_or_create_collection(self.collection_name, metadata={"hnsw:space": "cosine"})
        docs = load_documents(kb_dir)
        chunks = [c for d in docs for c in chunk_document(d, self.s.rag_chunk_size, self.s.rag_chunk_overlap)]
        self.collection.add(
            ids=[c.id for c in chunks],
            documents=[c.text for c in chunks],
            metadatas=[c.metadata() for c in chunks],
            embeddings=self.embed([c.text for c in chunks]),
        )
        return {"documents": len(docs), "chunks": len(chunks), "collection": self.collection_name}

    def count(self) -> int:
        return self.collection.count()

    def ensure_index(self) -> None:
        if self.count() == 0:
            self.build_index()

    def _query(self, query: str, n: int, where: dict | None) -> list[RetrievedChunk]:
        res = self.collection.query(
            query_embeddings=self.embed([query]),
            n_results=n,
            where=where,
            include=["documents", "metadatas", "distances"],
        )
        out = []
        for cid, doc, md, dist in zip(res["ids"][0], res["documents"][0], res["metadatas"][0], res["distances"][0]):
            out.append(
                RetrievedChunk(
                    chunk_id=cid,
                    doc_id=md["doc_id"],
                    title=md["title"],
                    section=md["section"],
                    text=doc,
                    path=md["path"],
                    score=round(1 - float(dist), 4),
                    doc_type=md.get("doc_type", ""),
                    components=md.get("components", ""),
                    failure_modes=md.get("failure_modes", ""),
                    filtered=where is not None,
                )
            )
        return out

    def search(
        self,
        query: str,
        k: int | None = None,
        components: list[str] | None = None,
        doc_type: str | None = None,
        max_per_doc: int = 2,
    ) -> list[RetrievedChunk]:
        """Semantic search with optional metadata filtering and per-document diversity."""
        self.ensure_index()
        k = k or self.s.rag_top_k
        clauses = []
        if components:
            comp = [{f"comp_{_slug(c)}": True} for c in components]
            clauses.append(comp[0] if len(comp) == 1 else {"$or": comp})
        if doc_type:
            clauses.append({"doc_type": doc_type})
        where = None if not clauses else (clauses[0] if len(clauses) == 1 else {"$and": clauses})
        hits = self._query(query, k * 3, where) if where else []
        if len(hits) < k:  # graceful fallback to unfiltered retrieval
            seen = {h.chunk_id for h in hits}
            hits += [h for h in self._query(query, k * 3, None) if h.chunk_id not in seen]
        per_doc: dict[str, int] = {}
        out = []
        for h in sorted(hits, key=lambda h: -h.score):
            if per_doc.get(h.doc_id, 0) >= max_per_doc:
                continue
            per_doc[h.doc_id] = per_doc.get(h.doc_id, 0) + 1
            out.append(h)
            if len(out) >= k:
                break
        return out


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    q = sub.add_parser("query")
    q.add_argument("text")
    q.add_argument("--k", type=int, default=4)
    q.add_argument("--component", action="append")
    a = ap.parse_args()
    r = RunbookRetriever()
    if a.cmd == "build":
        print(json.dumps(r.build_index(), indent=2))
    else:
        for h in r.search(a.text, a.k, a.component):
            print(f"{h.score:.3f}  {h.citation}")


if __name__ == "__main__":
    main()
