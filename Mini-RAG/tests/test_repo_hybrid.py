"""Shared hybrid ranking and text-free Qdrant payloads, on a real local Qdrant."""

import pytest

from mini_rag.repo_index import hybrid_rank, rrf_fuse
from mini_rag.stores.sparse.providers import Bm25Provider
from mini_rag.stores.vectordb.providers import QdrantDBProvider

COLL = "c"
TEXTS = ["alpha beta", "gamma delta", "alpha gamma", "epsilon zeta"]
VECS = [[1, 0, 0, 0], [0, 1, 0, 0], [0.7, 0.7, 0, 0], [0, 0, 0, 1]]


@pytest.fixture
def db(tmp_path):
    p = QdrantDBProvider(db_path=str(tmp_path), distance_method="cosine")
    p.connect()
    yield p
    p.client.close()


def fill(db, store_text=True):
    bm25 = Bm25Provider()
    db.create_collection(COLL, embedding_size=4)
    db.insert_many(
        COLL, texts=TEXTS, vectors=VECS,
        metadata=[{"path": f"f{i}.py"} for i in range(4)],
        record_ids=[f"00000000-0000-0000-0000-00000000000{i}" for i in range(4)],
        sparse_vectors=bm25.encode_docs(TEXTS), store_text=store_text,
    )
    return bm25


def test_rrf_fuse_orders_by_fused_score():
    assert [i for i, _ in rrf_fuse([["a", "b"], ["b", "a"], ["b"]])][0] == "b"


def test_hybrid_rank_returns_fused_order_without_reranker(db):
    bm25 = fill(db)
    out = hybrid_rank(db, COLL, [1, 0, 0, 0], bm25.encode_query("alpha"), limit=2)
    assert len(out) == 2
    assert out[0].metadata["path"] == "f0.py"
    assert out[0].score >= out[1].score


def test_hybrid_rank_reranks_with_text_of(db):
    bm25 = fill(db, store_text=False)
    seen = []

    class R:
        def score(self, query, texts):
            seen.append((query, list(texts)))
            return [float(t.endswith("f3.py")) for t in texts]

    def text_of(d):
        seen_docs.append(d)
        return "text of " + d.metadata["path"]

    seen_docs = []
    out = hybrid_rank(db, COLL, [1, 0, 0, 0], bm25.encode_query("alpha"), limit=3,
                      query="q", reranker=R(), text_of=text_of)
    assert seen_docs and seen[0][0] == "q"
    assert all(t.startswith("text of ") for t in seen[0][1])
    assert out[0].metadata["path"] == "f3.py"
    assert len(out) <= 3


def test_hybrid_rank_empty_collection(db):
    db.create_collection(COLL, embedding_size=4)
    assert hybrid_rank(db, COLL, [1, 0, 0, 0], None, limit=3) == []


def test_insert_many_without_text(db):
    fill(db, store_text=False)
    pts, _ = db.client.scroll(COLL, with_payload=True, limit=10)
    assert len(pts) == 4
    assert all(set(p.payload) == {"metadata"} for p in pts)


def test_delete_by_payload_removes_only_matching_paths(db):
    fill(db)
    db.delete_by_payload(COLL, "metadata.path", ["f0.py", "f2.py"])
    pts, _ = db.client.scroll(COLL, with_payload=True, limit=10)
    assert sorted(p.payload["metadata"]["path"] for p in pts) == ["f1.py", "f3.py"]
    db.delete_by_payload(COLL, "metadata.path", [])
    db.delete_by_payload("missing", "metadata.path", ["x"])
    assert len(db.client.scroll(COLL, limit=10)[0]) == 2


def test_to_document_tolerates_missing_text():
    class P:
        id = 1
        score = 0.5
        payload = {"metadata": {"path": "a"}}

    d = QdrantDBProvider._to_document(P())
    assert d.text == "" and d.metadata == {"path": "a"}
