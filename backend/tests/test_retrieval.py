"""Database-backed tests for searching filing text."""

from datetime import date

import pytest

from app.corpus import store_text
from app.embeddings import DIMENSIONS, vector_literal
from app.retrieval import MAX_QUERY_CHARS, fuse, search_filings


class AxisEmbedder:
    """Puts text on one axis per topic, so texts on the same topic are identical vectors."""

    model = "axis"
    topics = (("debt", "borrowing"), ("factory", "plant"))

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(text.lower()) for text in texts]

    def _vector(self, text: str) -> list[float]:
        hits = [float(any(word in text for word in topic)) for topic in self.topics]
        return [*hits, 0.01, *[0.0] * (DIMENSIONS - len(hits) - 1)]


class BrokenEmbedder(AxisEmbedder):
    def embed(self, texts: list[str]) -> list[list[float]]:
        raise RuntimeError("down")


def add_company(conn, cik: str = "0009800001") -> str:
    row = conn.execute("insert into companies (cik, name) values (%s, 'Acme') returning id::text", (cik,)).fetchone()
    return row["id"]


def add(conn, company: str, accession: str, text: str, form: str = "10-Q", filed: date = date(2026, 5, 1)) -> None:
    store_text(
        conn,
        company_id=company,
        accession_number=accession,
        form_type=form,
        filed_at=filed,
        source_url=f"https://x/{accession}",
        text=text,
    )


def embed_all(conn, embedder) -> None:
    for row in conn.execute("select id, content from chunks").fetchall():
        vector = vector_literal(embedder.embed([row["content"]])[0])
        conn.execute(
            "update chunks set embedding = %s::vector, embedding_model = %s where id = %s",
            (vector, embedder.model, row["id"]),
        )


@pytest.fixture
def company(conn) -> str:
    company = add_company(conn)
    add(conn, company, "A-debt", "Item 1A. Risk Factors\nOur borrowing agreement limits dividends.")
    add(
        conn,
        company,
        "A-plant",
        "Item 2. Properties\nThe Ohio plant makes anvils.",
        form="10-K",
        filed=date(2026, 2, 1),
    )
    embed_all(conn, AxisEmbedder())
    return company


def found(result) -> list[str]:
    return [passage.accession_number for passage in result.passages]


def test_a_full_question_finds_passages_sharing_some_words(conn, company):
    result = search_filings(conn, company, "What does the plant in Ohio make?", method="keyword")
    assert (result.method, found(result)) == ("keyword", ["A-plant"])
    passage = result.passages[0]
    assert (passage.section, passage.form_type, passage.source_url) == (
        "Item 2. Properties",
        "10-K",
        "https://x/A-plant",
    )


def test_meaning_finds_what_keywords_miss(conn, company):
    assert found(search_filings(conn, company, "debt", method="keyword")) == []
    result = search_filings(conn, company, "debt", AxisEmbedder())
    assert result.method == "vector" and found(result)[0] == "A-debt"


def test_passages_without_a_vector_yet_are_still_found(conn, company):
    add(conn, company, "A-new", "Our debt was refinanced.", form="8-K")
    result = search_filings(conn, company, "refinanced", AxisEmbedder())
    assert result.method == "hybrid" and "A-new" in found(result)


def test_hybrid_merges_both_rankings(conn, company):
    result = search_filings(conn, company, "debt of the Ohio plant", AxisEmbedder(), method="hybrid")
    assert result.method == "hybrid" and set(found(result)) == {"A-debt", "A-plant"}


def test_other_companies_are_never_returned(conn, company):
    other = add_company(conn, "0009800002")
    add(conn, other, "B-debt", "Our borrowing agreement limits dividends.")
    embed_all(conn, AxisEmbedder())
    result = search_filings(conn, company, "borrowing agreement", AxisEmbedder(), limit=20)
    assert "B-debt" not in found(result) and "A-debt" in found(result)


def test_form_and_date_filters(conn, company):
    def search(**filters):
        return found(search_filings(conn, company, "borrowing plant", AxisEmbedder(), **filters))

    assert set(search()) == {"A-debt", "A-plant"}
    assert search(form_types=["10-K"]) == ["A-plant"]
    assert search(date_from=date(2026, 5, 1)) == ["A-debt"]
    assert search(date_to=date(2026, 2, 1)) == ["A-plant"]


def test_embedding_failure_falls_back_to_keywords(conn, company):
    result = search_filings(conn, company, "borrowing", BrokenEmbedder())
    assert (result.method, found(result)) == ("keyword", ["A-debt"])


def test_vectors_from_another_model_are_ignored(conn, company):
    conn.execute("update chunks set embedding_model = 'old'")
    assert search_filings(conn, company, "borrowing", AxisEmbedder()).method == "keyword"


@pytest.mark.parametrize("query", ["the of and", "!!! ???", "' | & ! :* <->", "a\x00b plant\\"])
def test_odd_queries_do_not_fail(conn, company, query):
    search_filings(conn, company, query, AxisEmbedder())


@pytest.mark.parametrize(
    ("query", "limit"), [("", 5), ("  \x00 ", 5), ("x" * (MAX_QUERY_CHARS + 1), 5), ("x", 0), ("x", 21)]
)
def test_bad_arguments_are_rejected(conn, company, query, limit):
    with pytest.raises(ValueError):
        search_filings(conn, company, query, limit=limit)


def test_fusion_prefers_passages_found_by_both_rankings():
    scores = fuse([["a", "b"], ["c", "b"]])
    assert max(scores, key=scores.get) == "b"
    assert scores["a"] == scores["c"]


def test_equal_matches_come_newest_first_then_in_reading_order(conn):
    company = add_company(conn)
    for accession, filed in (("old", date(2026, 1, 1)), ("new", date(2026, 6, 1)), ("mid", date(2026, 3, 1))):
        add(conn, company, accession, "Item 1. Business\nAnvils.\nItem 2. Properties\nAnvils.", filed=filed)
    result = search_filings(conn, company, "anvils", limit=20)
    assert found(result) == ["new", "new", "mid", "mid", "old", "old"]
    assert [passage.section for passage in result.passages[:2]] == ["Item 1. Business", "Item 2. Properties"]


@pytest.mark.parametrize("wrong", [{"method": "semantic"}, {"form_types": "10-K"}])
def test_mistyped_options_are_rejected(conn, company, wrong):
    with pytest.raises(ValueError):
        search_filings(conn, company, "plant", **wrong)
