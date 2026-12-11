"""Incremental hybrid index of a code repo over local Qdrant.

Only the file list given to `sync` is read. Qdrant keeps `{"metadata": {path,
start, end, sha256}}` per chunk and no text; reranking text comes back through a
caller-supplied `read_lines` callback. Not thread-safe: callers serialise per repo.
"""

import hashlib
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .chunking import CHUNKER_VERSION, chunk_file, embedding_text, looks_binary
from .hybrid import hybrid_rank

logger = logging.getLogger(__name__)

EMBED_BATCH = 64
ONNX_ID = "BAAI/bge-small-en-v1.5"
ONNX_DIM = 384
# Cohere has no default embedding model in Mini-RAG; this 384-dim one is the default here.
COHERE_MODEL = "embed-multilingual-light-v3.0"
COHERE_DIM = 384


@dataclass
class SyncStats:
    indexed_files: int = 0
    removed_files: int = 0
    unchanged_files: int = 0
    chunks: int = 0
    skipped_binary: int = 0
    seconds: float = 0.0


@dataclass
class SearchHit:
    path: str
    start: int
    end: int
    score: float


class RepoIndex:
    def __init__(
        self,
        index_dir: Path,
        embed: Callable[[list], list],
        dim: int,
        embedder_id: str,
        sparse_encoder=None,
        reranker=None,
        vectordb=None,
        embed_query: Optional[Callable[[str], list]] = None,
    ):
        self.index_dir = Path(index_dir)
        self.index_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.embed = embed
        self.embed_query = embed_query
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
    def default(cls, index_dir: Path, embedder: str = "onnx", rerank: bool = True) -> "RepoIndex":
        if embedder == "onnx":
            from mini_rag.stores.llm.providers.OnnxProvider import _load_embedder

            e = _load_embedder()
            embed = lambda texts: [v.tolist() for v in e.embed(texts)]  # noqa: E731
            dim, embedder_id = ONNX_DIM, ONNX_ID
        elif embedder == "cohere":
            key = os.environ.get("COHERE_API_KEY")
            if not key:
                raise ValueError("embedder 'cohere' needs the COHERE_API_KEY environment variable")
            from mini_rag.stores.llm.LLMEnums import DocumentTypeEnum
            from mini_rag.stores.llm.providers.CohereProvider import CoHereProvider

            model = os.environ.get("COHERE_EMBEDDING_MODEL", COHERE_MODEL)
            dim = int(os.environ.get("COHERE_EMBEDDING_SIZE", COHERE_DIM))
            # Chunks reach ~1,520 chars with the path prefix; the provider default is 1,000.
            provider = CoHereProvider(api_key=key, default_input_max_characters=2000)
            provider.set_embedding_model(model, dim)

            def embed(texts):
                vectors = [
                    provider.embed_text(t, document_type=DocumentTypeEnum.DOCUMENT.value)
                    for t in texts
                ]
                if any(v is None for v in vectors):
                    raise RuntimeError("Cohere embedding failed")
                return vectors

            def embed_query(text):
                v = provider.embed_text(text, document_type=DocumentTypeEnum.QUERY.value)
                if v is None:
                    raise RuntimeError("Cohere embedding failed")
                return v

            embedder_id = f"cohere/{model}"
        else:
            raise ValueError(f"unknown embedder {embedder!r}; use 'onnx' or 'cohere'")

        reranker = None
        if rerank:
            from mini_rag.stores.reranker.providers.OnnxRerankerProvider import (
                OnnxRerankerProvider,
            )

            reranker = OnnxRerankerProvider.from_pretrained()
        return cls(
            index_dir, embed, dim, embedder_id, reranker=reranker,
            embed_query=embed_query if embedder == "cohere" else None,
        )

    # -- naming / manifest -------------------------------------------------

    def collection_for(self, repo_root: Path) -> str:
        digest = hashlib.sha256(str(Path(repo_root).resolve()).encode()).hexdigest()
        return "repo_" + digest[:12]

    def _manifest_path(self, collection: str) -> Path:
        return self.index_dir / "manifests" / f"{collection}.json"

    def _version(self) -> dict:
        return {"embedder": self.embedder_id, "dim": self.dim, "chunker": CHUNKER_VERSION}

    def _load_manifest(self, collection: str) -> dict:
        path = self._manifest_path(collection)
        try:
            data = json.loads(path.read_text())
            files = data["files"]
            if data["version"] == self._version() and isinstance(files, dict):
                return files
        except (OSError, ValueError, KeyError, TypeError):
            pass
        # Missing, corrupt or built by another embedder/chunker: start over.
        self.vectordb.delete_collection(collection)
        path.unlink(missing_ok=True)
        return {}

    def _save_manifest(self, collection: str, files: dict) -> None:
        path = self._manifest_path(collection)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"version": self._version(), "files": files}))
        os.replace(tmp, path)

    # -- sync --------------------------------------------------------------

    def sync(self, repo_root: Path, files: list) -> SyncStats:
        started = time.monotonic()
        repo_root = Path(repo_root)
        collection = self.collection_for(repo_root)
        stats = SyncStats()
        manifest = self._load_manifest(collection)
        if manifest and not self.vectordb.is_collection_existed(collection):
            manifest = {}
        self.vectordb.create_collection(collection, self.dim)
        # An empty collection has nothing to clear. A crashed first sync leaves points
        # but no manifest, so decide by the point count, not by the manifest.
        fresh = self.vectordb.count_points(collection) == 0

        wanted = list(dict.fromkeys(files))
        wanted_set = set(wanted)
        gone = [p for p in manifest if p not in wanted_set]
        self.vectordb.delete_by_payload(collection, "metadata.path", gone)
        for p in gone:
            del manifest[p]
        stats.removed_files = len(gone)

        pending: list = []  # (CodeChunk, sha256)
        staged: dict = {}  # manifest entries of files whose chunks are in `pending`
        to_clear: list = []  # paths whose old points go before the next insert

        def flush():
            if not pending and not to_clear:
                return
            # One delete per flush; it runs before the inserts that replace those points.
            self.vectordb.delete_by_payload(collection, "metadata.path", to_clear)
            for i in range(0, len(pending), EMBED_BATCH):
                part = pending[i : i + EMBED_BATCH]
                texts = [embedding_text(c) for c, _ in part]
                vectors = self.embed(texts)
                ok = self.vectordb.insert_many(
                    collection,
                    texts=texts,
                    vectors=vectors,
                    metadata=[
                        {"path": c.path, "start": c.start, "end": c.end, "sha256": sha}
                        for c, sha in part
                    ],
                    record_ids=[
                        str(uuid.uuid5(
                            uuid.NAMESPACE_URL,
                            f"{collection}/{c.path}/{c.start}/{c.end}/{sha}",
                        ))
                        for c, sha in part
                    ],
                    sparse_vectors=self.sparse.encode_docs(texts),
                    store_text=False,
                )
                if ok is False:
                    raise RuntimeError("inserting chunks into the vector store failed")
            pending.clear()
            to_clear.clear()
            manifest.update(staged)
            staged.clear()
            # Checkpoint: a killed sync resumes from here instead of from zero.
            self._save_manifest(collection, manifest)

        def clear(path):
            if not fresh:
                to_clear.append(path)

        for path in wanted:
            try:
                st = (repo_root / path).stat()
            except OSError:
                if path in manifest:
                    clear(path)
                    del manifest[path]
                    stats.removed_files += 1
                continue
            old = manifest.get(path)
            if old and old[0] == st.st_size and old[1] == st.st_mtime_ns:
                stats.unchanged_files += 1
                continue
            try:
                data = (repo_root / path).read_bytes()
            except OSError as exc:
                logger.warning("cannot read %s: %s", path, type(exc).__name__)
                continue
            if looks_binary(data):
                stats.skipped_binary += 1
                if old:
                    clear(path)
                    del manifest[path]
                continue
            sha = hashlib.sha256(data).hexdigest()
            if old and old[2] == sha:
                manifest[path] = [st.st_size, st.st_mtime_ns, sha]
                stats.unchanged_files += 1
                continue
            chunks = chunk_file(path, data.decode("utf-8", errors="replace"))
            # Clear even without a manifest entry: a crashed sync can leave points behind.
            clear(path)
            pending.extend((c, sha) for c in chunks)
            staged[path] = [st.st_size, st.st_mtime_ns, sha]
            stats.indexed_files += 1
            stats.chunks += len(chunks)
            if len(pending) >= EMBED_BATCH:
                flush()
        flush()

        self._save_manifest(collection, manifest)
        stats.seconds = time.monotonic() - started
        return stats

    # -- search ------------------------------------------------------------

    def search(
        self,
        repo_root: Path,
        query: str,
        k: int = 10,
        read_lines: Optional[Callable[[str, int, int], Optional[str]]] = None,
    ) -> list:
        collection = self.collection_for(repo_root)
        if not self.vectordb.is_collection_existed(collection):
            return []
        vector = self.embed_query(query) if self.embed_query else self.embed([query])[0]
        sparse = self.sparse.encode_query(query)

        def text_of(doc) -> str:
            m = doc.metadata or {}
            return read_lines(m["path"], m["start"], m["end"]) or ""

        use_rerank = self.reranker is not None and read_lines is not None
        docs = hybrid_rank(
            self.vectordb,
            collection,
            vector,
            sparse,
            limit=k,
            query=query if use_rerank else None,
            reranker=self.reranker if use_rerank else None,
            text_of=text_of,
        )
        return [
            SearchHit(d.metadata["path"], d.metadata["start"], d.metadata["end"], d.score)
            for d in docs
            if d.metadata
        ]

    def delete(self, repo_root: Path) -> None:
        collection = self.collection_for(repo_root)
        self.vectordb.delete_collection(collection)
        self._manifest_path(collection).unlink(missing_ok=True)
