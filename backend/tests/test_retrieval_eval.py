"""The search quality check: runs on every pull request, with keyword search only (no paid calls)."""

import json

import pytest

from app.chunking import chunk_text
from app.embeddings import DIMENSIONS
from evals.retrieval import DATA, Outcome, evaluate, score

FILINGS = json.loads((DATA / "filings.json").read_text(encoding="utf-8"))
QUESTIONS = json.loads((DATA / "questions.json").read_text(encoding="utf-8"))


def test_every_answer_exists_in_the_filings():
    sections = {(f["company"], f["accession"], c.section) for f in FILINGS for c in chunk_text(f["text"])}
    for question in QUESTIONS:
        for answer in question["answers"]:
            assert any(
                company == question["company"]
                and accession == answer["accession"]
                and (section.startswith(answer["section"]) if answer["section"] else section == "")
                for company, accession, section in sections
            ), question["question"]


def test_scores():
    result = score([Outcome("a", "x", 1), Outcome("b", "x", 4), Outcome("c", "x", None), Outcome("d", "x", 1)])
    assert (result.recall_at_1, result.recall_at_5, result.mrr) == (0.5, 0.75, pytest.approx(0.5625))


def test_all_methods_are_compared_when_vectors_are_available(conn):
    class Constant:
        model = "constant"

        def embed(self, texts):
            return [[1.0] * DIMENSIONS for _ in texts]

    outcomes = evaluate(conn, Constant())
    assert set(outcomes) == {"keyword", "vector", "hybrid"}
    asked = [question["question"] for question in QUESTIONS]
    assert all([outcome.question for outcome in results] == asked for results in outcomes.values())
    assert conn.execute("select count(*) as n from companies").fetchone()["n"] == 0


def test_keyword_search_quality_does_not_drop(conn):
    outcomes = evaluate(conn, None)["keyword"]
    same_words = score([outcome for outcome in outcomes if outcome.kind == "same words"])
    assert same_words.recall_at_5 >= 0.9 and same_words.mrr >= 0.9
