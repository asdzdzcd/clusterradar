"""Search one company's filing text by meaning, by keywords, or by both merged.

Meaning alone is the default because it ranked best in evals/retrieval.py.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal, get_args

import psycopg

from .embeddings import Embedder, vector_literal

log = logging.getLogger(__name__)

Method = Literal["keyword", "vector", "hybrid"]

MAX_QUERY_CHARS = 500
MAX_RESULTS = 20
CANDIDATES = 50  # taken from each ranking before merging
RRF_K = 60  # reciprocal rank fusion constant from the original paper (Cormack et al., 2009)


@dataclass(frozen=True)
class Passage:
    chunk_id: str
    document_id: str
    accession_number: str
    form_type: str
    filed_at: date
    source_url: str
    section: str
    content: str
    score: float


@dataclass(frozen=True)
class SearchResult:
    method: Method  # what actually ran: "keyword" when no vectors could be used
    passages: tuple[Passage, ...]


def fuse(rankings: Sequence[Sequence[str]]) -> dict[str, float]:
    """Reciprocal rank fusion: a passage scores 1 / (K + rank) in each ranking it appears in.

    Only positions are used, because keyword scores and vector distances are not comparable.
    """
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, chunk_id in enumerate(ranking, 1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1 / (RRF_K + rank)
    return scores


# Newest filing first, then reading order, so equal matches always come back in the same order.
TIE_BREAK = "d.filed_at desc, d.accession_number, k.chunk_index"

FILTERS = """
    k.company_id = %(company_id)s
    and (%(form_types)s::text[] is null or d.form_type = any(%(form_types)s::text[]))
    and (%(date_from)s::date is null or d.filed_at >= %(date_from)s::date)
    and (%(date_to)s::date is null or d.filed_at <= %(date_to)s::date)
"""


def _keyword_ranking(connection: psycopg.Connection, query: str, params: dict) -> list[str]:
    """Passages sharing any word with the query, best first.

    plainto_tsquery joins words with "and", so a full question would match almost nothing.
    Joining them with "or" lets the ranking decide instead.
    """
    rows = connection.execute(
        f"""
        with q as (select replace(plainto_tsquery('english', %(query)s)::text, ' & ', ' | ')::tsquery as query)
        select k.id::text as id
        from chunks k join documents d on d.id = k.document_id, q
        where {FILTERS} and k.search @@ q.query
        order by ts_rank(k.search, q.query) desc, {TIE_BREAK}
        limit {CANDIDATES}
        """,
        {**params, "query": query},
    ).fetchall()
    return [row["id"] for row in rows]


def _vector_ranking(connection: psycopg.Connection, vector: list[float], model: str, params: dict) -> list[str]:
    rows = connection.execute(
        f"""
        select k.id::text as id
        from chunks k join documents d on d.id = k.document_id
        where {FILTERS} and k.embedding is not null and k.embedding_model = %(model)s
        order by k.embedding <=> %(vector)s::vector, {TIE_BREAK}
        limit {CANDIDATES}
        """,
        {**params, "vector": vector_literal(vector), "model": model},
    ).fetchall()
    return [row["id"] for row in rows]


def _has_unembedded(connection: psycopg.Connection, model: str, params: dict) -> bool:
    row = connection.execute(
        f"""
        select exists (
            select 1 from chunks k join documents d on d.id = k.document_id
            where {FILTERS} and (k.embedding is null or k.embedding_model is distinct from %(model)s)
        ) as pending
        """,
        {**params, "model": model},
    ).fetchone()
    return row["pending"]


def _embed_query(embedder: Embedder | None, query: str) -> list[float] | None:
    """None when vectors are off or the embedding service fails: keyword search still works."""
    if embedder is None:
        return None
    try:
        return embedder.embed([query])[0]
    except Exception:
        log.warning("Could not embed the query, using keyword search only", exc_info=True)
        return None


def _load(connection: psycopg.Connection, scores: dict[str, float], limit: int) -> tuple[Passage, ...]:
    # sorted() is stable: equal scores keep the order they were ranked in, keywords first.
    best = sorted(scores, key=lambda chunk_id: -scores[chunk_id])[:limit]
    rows = connection.execute(
        """
        select k.id::text as chunk_id, d.id::text as document_id, d.accession_number, d.form_type,
               d.filed_at, d.source_url, k.section, k.content
        from chunks k join documents d on d.id = k.document_id
        where k.id = any(%s::uuid[])
        """,
        (best,),
    ).fetchall()
    by_id = {row["chunk_id"]: Passage(**row, score=scores[row["chunk_id"]]) for row in rows}
    return tuple(by_id[chunk_id] for chunk_id in best if chunk_id in by_id)


def search_filings(
    connection: psycopg.Connection,
    company_id: str,
    query: str,
    embedder: Embedder | None = None,
    *,
    form_types: Sequence[str] | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 5,
    method: Method = "vector",
) -> SearchResult:
    """The passages of one company's filings that best match `query`, best first.

    "vector" becomes "hybrid" while some passages still wait for their vector, because vector
    search cannot see those, and "keyword" when the query itself cannot be embedded.
    """
    query = " ".join(query.replace("\x00", " ").split())
    if not query or len(query) > MAX_QUERY_CHARS:
        raise ValueError(f"The query must have 1 to {MAX_QUERY_CHARS} characters")
    if not 1 <= limit <= MAX_RESULTS:
        raise ValueError(f"limit must be from 1 to {MAX_RESULTS}")
    if method not in get_args(Method):
        raise ValueError(f"Unknown search method: {method}")
    if isinstance(form_types, str):  # a string is a sequence too, of single letters
        raise ValueError("form_types must be a list of form types")
    params = {
        "company_id": company_id,
        "form_types": list(form_types) if form_types else None,
        "date_from": date_from,
        "date_to": date_to,
    }
    vector = None if method == "keyword" else _embed_query(embedder, query)
    by_vector = _vector_ranking(connection, vector, embedder.model, params) if vector and embedder else []
    if method == "vector" and by_vector and embedder and not _has_unembedded(connection, embedder.model, params):
        return SearchResult("vector", _load(connection, fuse([by_vector]), limit))
    by_keyword = _keyword_ranking(connection, query, params)
    used: Method = "hybrid" if by_vector else "keyword"
    return SearchResult(used, _load(connection, fuse([by_keyword, by_vector]), limit))
