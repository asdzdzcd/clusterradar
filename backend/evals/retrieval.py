"""Measure filing search: `python -m evals.retrieval` (needs DATABASE_URL, a database with the schema applied).

Runs the questions in data/questions.json against the filings in data/filings.json. The filings
are fictional and short, so the scores compare search methods; they do not predict results on
real filings. Everything is loaded in one transaction and rolled back, so nothing is kept.

Vector and hybrid search need an embedding model: add `--local` for a free one that runs on this
computer (see local_model.py), or set EMBEDDING_MODEL_ID to use Bedrock, which bills per use.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import psycopg

from app.config import get_settings
from app.corpus import store_text
from app.db import connect
from app.embeddings import Embedder, get_embedder, passage_text, vector_literal
from app.retrieval import Method, Passage, search_filings

DATA = Path(__file__).parent / "data"
DEPTH = 5


@dataclass(frozen=True)
class Outcome:
    question: str
    kind: str
    rank: int | None  # position of the first right passage in the top DEPTH


@dataclass(frozen=True)
class Score:
    questions: int
    recall_at_1: float
    recall_at_5: float
    mrr: float  # mean of 1/rank, counting a miss as 0


def load_filings(connection: psycopg.Connection, filings: list[dict]) -> dict[str, str]:
    """Store the filings. Returns company name -> id."""
    companies: dict[str, str] = {}
    for filing in filings:
        name = filing["company"]
        if name not in companies:
            row = connection.execute(
                "insert into companies (cik, name, source) values (%s, %s, 'demo') returning id::text",
                (f"eval-{len(companies) + 1}", name),
            ).fetchone()
            companies[name] = row["id"]
        store_text(
            connection,
            company_id=companies[name],
            accession_number=filing["accession"],
            form_type=filing["form"],
            filed_at=date.fromisoformat(filing["filed"]),
            source_url="",
            text=filing["text"],
        )
    return companies


def embed_filings(connection: psycopg.Connection, company_ids: Iterable[str], embedder: Embedder) -> None:
    rows = connection.execute(
        "select id, section, content from chunks where company_id = any(%s::uuid[])", (list(company_ids),)
    ).fetchall()
    vectors = embedder.embed([passage_text(row["section"], row["content"]) for row in rows])
    for row, vector in zip(rows, vectors, strict=True):
        connection.execute(
            "update chunks set embedding = %s::vector, embedding_model = %s where id = %s",
            (vector_literal(vector), embedder.model, row["id"]),
        )


def is_answer(passage: Passage, answers: list[dict]) -> bool:
    return any(
        passage.accession_number == answer["accession"]
        and (passage.section.startswith(answer["section"]) if answer["section"] else not passage.section)
        for answer in answers
    )


def ask(
    connection: psycopg.Connection, companies: dict[str, str], question: dict, embedder: Embedder | None, method: Method
) -> Outcome:
    result = search_filings(
        connection, companies[question["company"]], question["question"], embedder, limit=DEPTH, method=method
    )
    if result.method != method:
        raise RuntimeError(f"Asked for {method} search but got {result.method}; the scores would be mislabelled")
    ranks = (rank for rank, passage in enumerate(result.passages, 1) if is_answer(passage, question["answers"]))
    return Outcome(question["question"], question["kind"], next(ranks, None))


def score(outcomes: list[Outcome]) -> Score:
    total = len(outcomes)
    ranks = [outcome.rank for outcome in outcomes if outcome.rank is not None]
    return Score(total, ranks.count(1) / total, len(ranks) / total, sum(1 / rank for rank in ranks) / total)


def evaluate(connection: psycopg.Connection, embedder: Embedder | None) -> dict[Method, list[Outcome]]:
    """Outcomes per search method. Leaves the database as it was."""
    filings = json.loads((DATA / "filings.json").read_text(encoding="utf-8"))
    questions = json.loads((DATA / "questions.json").read_text(encoding="utf-8"))
    methods: tuple[Method, ...] = ("keyword", "vector", "hybrid") if embedder else ("keyword",)
    with connection.transaction(force_rollback=True):
        companies = load_filings(connection, filings)
        if embedder:
            embed_filings(connection, companies.values(), embedder)
        return {method: [ask(connection, companies, q, embedder, method) for q in questions] for method in methods}


def report(outcomes: dict[Method, list[Outcome]]) -> str:
    lines = ["| Method | Questions | n | recall@1 | recall@5 | MRR |", "|---|---|---|---|---|---|"]
    for method, results in outcomes.items():
        for kind in ("all", *sorted({outcome.kind for outcome in results})):
            s = score([outcome for outcome in results if kind in ("all", outcome.kind)])
            lines.append(
                f"| {method} | {kind} | {s.questions} | {s.recall_at_1:.0%} | {s.recall_at_5:.0%} | {s.mrr:.2f} |"
            )
    for method, results in outcomes.items():
        misses = [outcome.question for outcome in results if outcome.rank is None]
        lines += ["", f"Missed by {method}: {len(misses)}", *(f"- {question}" for question in misses)]
    return "\n".join(lines)


def _choose_embedder(local: bool) -> Embedder | None:
    if not local:
        return get_embedder(get_settings())
    from .local_model import LocalEmbedder

    return LocalEmbedder()


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure filing search")
    parser.add_argument("--local", action="store_true", help="use a free embedding model on this computer")
    embedder = _choose_embedder(parser.parse_args().local)
    with connect() as connection:
        outcomes = evaluate(connection, embedder)
    print(f"Embedding model: {embedder.model if embedder else 'none'}\n\n{report(outcomes)}")


if __name__ == "__main__":
    main()
