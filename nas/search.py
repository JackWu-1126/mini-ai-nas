"""Text search: validate the query, embed it, take the top hits, flag weak matches."""

from __future__ import annotations

TOP_K = 20
MAX_QUERY_CHARS = 200


class QueryError(Exception):
    """The query is not acceptable; str(exc) is the message shown to the user."""


def clean_query(q) -> str:
    q = (q if isinstance(q, str) else "").strip()
    if q == "":
        raise QueryError("請輸入要找的內容")
    if len(q) > MAX_QUERY_CHARS:
        raise QueryError("搜尋文字不可超過 200 字")
    return q


def search(q, embedder, index, credits, threshold: float) -> dict:
    """embedder is None while the model is still loading. Never logs the query."""
    q = clean_query(q)
    if embedder is None:
        return {"state": "loading", "message": "模型載入中", "results": []}
    hits = index.query(embedder.embed_text(q), k=TOP_K)
    results = []
    for hit in hits:
        credit = credits.lookup(hit.sha256)
        results.append({
            "id": hit.id,
            "path": hit.path,
            "sha256": hit.sha256,
            "score": round(hit.score, 4),
            "author": credit["author"],
            "license": credit["license"],
        })
    low = bool(hits) and hits[0].score < threshold
    return {"state": "ok", "results": results, "low_match": low, "threshold": float(threshold)}
