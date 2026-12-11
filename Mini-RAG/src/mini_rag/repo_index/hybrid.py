"""Hybrid ranking shared by the RAG controller and the repo index.

Dense + BM25 lists fused with reciprocal rank fusion, then an optional
cross-encoder rerank of the head. Kept free of settings so it imports
without a Mini-RAG .env.
"""

from typing import TYPE_CHECKING, Callable, List, Optional

if TYPE_CHECKING:
    from mini_rag.models.db_schemas.data_chunk import RetrievedDocument


def rrf_fuse(rankings: List[list], k: int = 60) -> List[tuple]:
    """Reciprocal rank fusion; ties keep the order in which ids were first seen."""
    scores: dict = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda kv: -kv[1])


def hybrid_rank(
    vectordb,
    collection_name: str,
    vector: list,
    sparse_vector,
    limit: int,
    pool: int = 30,
    query: Optional[str] = None,
    reranker=None,
    text_of: Callable[["RetrievedDocument"], str] = lambda d: d.text,
) -> List["RetrievedDocument"]:
    """Fused dense + BM25 results, top `pool` reranked when `reranker` and `query` are given.

    `score` is the reranker logit for reranked documents, else the RRF score.
    """
    lists = vectordb.search_lists(
        collection_name=collection_name,
        vector=vector,
        sparse_vector=sparse_vector,
        limit=max(pool, limit),
    )
    docs = {d.id: d for ranked in lists for d in ranked}
    results = [
        docs[i].model_copy(update={"score": score})
        for i, score in rrf_fuse([[d.id for d in ranked] for ranked in lists])
    ]

    if reranker is not None and query is not None and results:
        head = results[:pool]
        scores = reranker.score(query, [text_of(d) for d in head])
        head = [
            d.model_copy(update={"score": s})
            for d, s in sorted(zip(head, scores), key=lambda ds: -ds[1])
        ]
        results = head + results[pool:]

    return results[:limit]
