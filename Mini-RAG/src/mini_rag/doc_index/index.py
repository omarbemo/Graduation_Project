"""Hybrid search over guidance pages, one Qdrant collection per tag.

Passages are stored as the page's own text; the title and heading path are only
added for the models. Not thread-safe: callers serialise per index folder.
"""

import hashlib
import json
import os
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from mini_rag.repo_index.hybrid import hybrid_rank
from mini_rag.repo_index.index import EMBED_BATCH, ONNX_DIM, ONNX_ID

from .markdown import SPLITTER_VERSION, chunk_markdown

# Every collection this index makes starts with this, so a rebuild can find them all.
COLLECTION_PREFIX = "doc_"


@dataclass(frozen=True)
class Doc:
    id: str
    title: str
    url: str
    updated: str
    tags: tuple[str, ...]
    text: str


@dataclass(frozen=True)
class Passage:
    id: str
    doc_id: str
    title: str
    url: str
    updated: str
    heading: str
    text: str
    score: float


class DocIndex:
    def __init__(
        self,
        index_dir: Path,
        embed: Callable[[list], list],
        dim: int,
        embedder_id: str,
        sparse_encoder=None,
        reranker=None,
        vectordb=None,
    ):
        self.index_dir = Path(index_dir)
        self.index_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.embed = embed
        self.dim = dim
        self.embedder_id = embedder_id
        self.reranker = reranker
        if sparse_encoder is None:
            from mini_rag.stores.sparse.providers import Bm25Provider

            sparse_encoder = Bm25Provider()
        self.sparse = sparse_encoder
        if vectordb is None:
            from mini_rag.stores.vectordb.providers import QdrantDBProvider

            vectordb = QdrantDBProvider(str(self.index_dir / "qdrant"), "cosine")
            vectordb.connect()
        self.vectordb = vectordb

    @classmethod
    def default(cls, index_dir: Path, rerank: bool = True) -> "DocIndex":
        """The same local models as `RepoIndex.default`."""
        from mini_rag.stores.llm.providers.OnnxProvider import _load_embedder

        embedder = _load_embedder()
        reranker = None
        if rerank:
            from mini_rag.stores.reranker.providers.OnnxRerankerProvider import (
                OnnxRerankerProvider,
            )

            reranker = OnnxRerankerProvider.from_pretrained()
        return cls(
            index_dir,
            lambda texts: [v.tolist() for v in embedder.embed(texts)],
            ONNX_DIM,
            ONNX_ID,
            reranker=reranker,
        )

    # -- build -------------------------------------------------------------

    def build(self, docs: list[Doc]) -> int:
        """Store the passages of `docs`; 0 when the index already holds exactly these."""
        _check_unique_ids(docs)
        fingerprint = self._fingerprint(docs)
        if self._is_built(docs, fingerprint):
            return 0
        # Forget the old build before touching it, so a stopped build starts again.
        self._fingerprint_path.unlink(missing_ok=True)
        self._delete_collections()

        tags_of = {d.id: d.tags for d in docs}
        passages = [p for d in docs if d.tags for p in _passages(d)]
        texts = [_model_text(p.title, p.heading, p.text) for p in passages]
        vectors = []
        for i in range(0, len(texts), EMBED_BATCH):
            vectors += self.embed(texts[i : i + EMBED_BATCH])
        sparse = self.sparse.encode_docs(texts)

        for tag in {tag for d in docs for tag in d.tags}:
            rows = [i for i, p in enumerate(passages) if tag in tags_of[p.doc_id]]
            self._store(
                _collection(tag),
                [passages[i] for i in rows],
                [vectors[i] for i in rows],
                [sparse[i] for i in rows],
            )

        self._save_fingerprint(fingerprint)
        return len(passages)

    def _store(self, collection: str, passages: list, vectors: list, sparse: list) -> None:
        self.vectordb.create_collection(collection, self.dim)
        if not passages:
            return
        metadata = [asdict(p) for p in passages]
        for m in metadata:
            del m["text"], m["score"]
        ok = self.vectordb.insert_many(
            collection,
            texts=[p.text for p in passages],
            vectors=vectors,
            metadata=metadata,
            record_ids=[str(uuid.uuid5(uuid.NAMESPACE_URL, p.id)) for p in passages],
            sparse_vectors=sparse,
        )
        if ok is False:
            raise RuntimeError("inserting passages into the vector store failed")

    def _delete_collections(self) -> None:
        for collection in self.vectordb.list_all_collections().collections:
            if collection.name.startswith(COLLECTION_PREFIX):
                self.vectordb.delete_collection(collection.name)

    # -- fingerprint -------------------------------------------------------

    @property
    def _fingerprint_path(self) -> Path:
        return self.index_dir / "fingerprint"

    def _fingerprint(self, docs: list[Doc]) -> str:
        data = {
            "docs": [asdict(d) for d in sorted(docs, key=lambda d: d.id)],
            "embedder": self.embedder_id,
            "dim": self.dim,
            "splitter": SPLITTER_VERSION,
        }
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def _is_built(self, docs: list[Doc], fingerprint: str) -> bool:
        try:
            saved = self._fingerprint_path.read_text()
        except OSError:
            return False
        # The collections are checked too, in case the Qdrant folder was removed.
        return saved == fingerprint and all(
            self.vectordb.is_collection_existed(_collection(tag))
            for d in docs
            for tag in d.tags
        )

    def _save_fingerprint(self, fingerprint: str) -> None:
        tmp = self._fingerprint_path.with_name("fingerprint.tmp")
        tmp.write_text(fingerprint)
        os.replace(tmp, self._fingerprint_path)

    # -- search ------------------------------------------------------------

    def search(self, query: str, tag: str, k: int = 8, pool: int = 15) -> list[Passage]:
        collection = _collection(tag)
        # No fingerprint means nothing was built, or a build stopped half way.
        if not (self._fingerprint_path.exists() and self.vectordb.is_collection_existed(collection)):
            return []
        docs = hybrid_rank(
            self.vectordb,
            collection,
            self.embed([query])[0],
            self.sparse.encode_query(query),
            limit=k,
            pool=pool,
            query=query,
            reranker=self.reranker,
            text_of=lambda d: _model_text(d.metadata["title"], d.metadata["heading"], d.text),
        )
        return [
            Passage(
                id=d.metadata["id"],
                doc_id=d.metadata["doc_id"],
                title=d.metadata["title"],
                url=d.metadata["url"],
                updated=d.metadata["updated"],
                heading=d.metadata["heading"],
                text=d.text,
                score=d.score,
            )
            for d in docs
        ]


def _check_unique_ids(docs: list[Doc]) -> None:
    seen = set()
    for d in docs:
        if d.id in seen:
            raise ValueError(f"two documents have the ID {d.id!r}")
        seen.add(d.id)


def _passages(doc: Doc) -> list[Passage]:
    return [
        Passage(
            f"{doc.id}#{n}", doc.id, doc.title, doc.url, doc.updated, chunk.heading, chunk.text, 0.0
        )
        for n, chunk in enumerate(chunk_markdown(doc.text), start=1)
    ]


def _model_text(title: str, heading: str, text: str) -> str:
    """What the models read: the passage with the page and section it is from."""
    where = f"{title} > {heading}" if heading else title
    return f"{where}\n{text}"


def _collection(tag: str) -> str:
    return COLLECTION_PREFIX + hashlib.sha256(tag.encode()).hexdigest()[:12]
