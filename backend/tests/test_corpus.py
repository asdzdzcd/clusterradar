"""Database-backed tests for storing, embedding and syncing filing text."""

import json
from datetime import date, timedelta

import httpx
import pytest

from app import corpus, edgar
from app.edgar import EdgarClient, parse_ownership_xml
from app.ingestion import INGEST_LOCK_ID, persist_filing, run_detection

from .conftest import form4_xml, submission, transaction_row
from .test_documents import EIGHT_K, submissions
from .test_pipeline import count, day, store_cluster

EIGHT_K_ACCESSION = "0001111111-26-000008"


class FakeEmbedder:
    model = "fake"

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.texts: list[str] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        if self.fail:
            raise RuntimeError("embedding service is down")
        self.texts += texts
        return [[1.0] + [0.0] * (corpus.DIMENSIONS - 1) for _ in texts]


@pytest.fixture
def sec(monkeypatch):
    """A fake SEC with one 8-K for the test company. `sec.requests` lists the paths asked for."""
    monkeypatch.setattr(edgar.time, "sleep", lambda seconds: None)
    requests: list[str] = []
    files = {
        "/submissions/CIK0001111111.json": submissions([(EIGHT_K_ACCESSION, "8-K", day(4), "main.htm")]),
        f"/Archives/edgar/data/1111111/{EIGHT_K_ACCESSION.replace('-', '')}/{EIGHT_K_ACCESSION}.txt": EIGHT_K,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        body = files.get(request.url.path)
        return httpx.Response(200, text=body) if body is not None else httpx.Response(404)

    client = EdgarClient("Test/1.0 (test@example.com)", transport=httpx.MockTransport(handler))
    client.requests, client.files = requests, files
    return client


def cluster(conn) -> str:
    company_id = store_cluster(conn)
    run_detection(conn, [company_id])
    return company_id


def noted_filing(accession: str = "0001111111-26-000001", code: str = "P"):
    xml = form4_xml(period=day(2), rows=transaction_row(day=day(2), code=code)).replace(
        "</ownershipDocument>",
        '<footnotes><footnote id="F1">Bought for a family trust.</footnote></footnotes></ownershipDocument>',
    )
    return parse_ownership_xml(
        xml, accession_number=accession, form_type="4", filed_at=date.today(), source_url=f"https://x/{accession}"
    )


def test_purchase_footnotes_are_stored_once(conn):
    for _ in range(2):
        persist_filing(conn, noted_filing())
    row = conn.execute(
        "select d.form_type, c.content from chunks c join documents d on d.id = c.document_id"
    ).fetchall()
    assert [(r["form_type"], r["content"]) for r in row] == [("4", "F1: Bought for a family trust.")]


def test_footnotes_of_other_transactions_are_not_stored(conn):
    persist_filing(conn, noted_filing(code="S"))
    assert count(conn, "select count(*) as n from documents") == 0


def test_sync_stores_searchable_embedded_text_and_a_second_run_adds_nothing(conn, sec):
    cluster(conn)
    embedder = FakeEmbedder()
    first = corpus.sync(conn, sec, embedder)
    assert (first.status, first.documents, first.errors) == ("success", 1, [])
    assert first.chunks == first.embedded == count(conn, "select count(*) as n from chunks") > 0
    found = conn.execute(
        "select content from chunks where search @@ websearch_to_tsquery('english', 'revenues quarterly')"
    )
    assert "Revenue fell 12%" in found.fetchone()["content"]
    assert any(text.startswith("Item 2.02") for text in embedder.texts)  # the section gives the vector context

    requests = len(sec.requests)
    second = corpus.sync(conn, sec, embedder)
    assert (second.documents, second.embedded) == (0, 0)
    assert len(sec.requests) == requests  # checked today already, so SEC is not asked again


def test_new_filings_are_picked_up_at_the_next_daily_check(conn, sec):
    cluster(conn)
    corpus.sync(conn, sec, None)
    accession = "0001111111-26-000009"
    sec.files["/submissions/CIK0001111111.json"] = submissions(
        [(accession, "8-K", day(1), "main.htm"), (EIGHT_K_ACCESSION, "8-K", day(4), "main.htm")]
    )
    sec.files[f"/Archives/edgar/data/1111111/{accession.replace('-', '')}/{accession}.txt"] = EIGHT_K
    conn.execute("update companies set documents_checked_at = now() - interval '2 days'")
    assert corpus.sync(conn, sec, None).documents == 1
    assert count(conn, "select count(*) as n from documents") == 2


def test_document_limit_leaves_the_company_open_for_the_next_run(conn, sec):
    cluster(conn)
    assert corpus.sync(conn, sec, None, max_documents=0).documents == 0
    assert corpus.sync(conn, sec, None).documents == 1


def test_expired_and_demo_clusters_are_not_fetched(conn, sec):
    from app import demo

    cluster(conn)
    conn.execute("update clusters set status = 'expired'")
    demo.seed(conn)
    corpus.sync(conn, sec, None)
    assert sec.requests == []


def test_text_is_kept_when_embedding_fails_and_embedded_later(conn, sec):
    cluster(conn)
    failed = corpus.sync(conn, sec, FakeEmbedder(fail=True))
    assert failed.status == "partial" and failed.chunks > 0 and failed.embedded == 0
    assert "embedding service is down" in failed.errors[0]
    assert corpus.sync(conn, sec, FakeEmbedder()).embedded == failed.chunks


def test_a_broken_document_is_retried_three_times_then_left(conn, sec):
    cluster(conn)
    path = next(path for path in sec.files if path.endswith(".txt"))
    del sec.files[path]
    for _ in range(5):
        conn.execute("update companies set documents_checked_at = null")
        corpus.sync(conn, sec, None)
    assert sec.requests.count(path) == 3
    assert count(conn, "select attempts as n from filing_errors") == 3


def test_changing_the_model_embeds_everything_again(conn, sec):
    cluster(conn)
    corpus.sync(conn, sec, FakeEmbedder())
    other = FakeEmbedder()
    other.model = "other"
    assert corpus.sync(conn, sec, other).embedded == count(conn, "select count(*) as n from chunks")


def test_sync_stops_starting_work_when_time_is_up(conn, sec):
    cluster(conn)
    result = corpus.sync(conn, sec, FakeEmbedder(), max_seconds=0)
    assert (result.documents, result.embedded, sec.requests) == (0, 0, [])


def test_sync_never_runs_beside_ingestion(conn, sec, db_url):
    from app.db import connect

    cluster(conn)
    with connect(db_url, autocommit=True) as other:
        other.execute("select pg_advisory_lock(%s)", (INGEST_LOCK_ID,))
        assert corpus.sync(conn, sec, None).status == "skipped"
        other.execute("select pg_advisory_unlock(%s)", (INGEST_LOCK_ID,))
    assert sec.requests == []


def test_backfill_adds_footnotes_to_cluster_filings_stored_before(conn, sec):
    cluster(conn)
    url = "https://www.sec.gov/Archives/edgar/data/1111111/000111111126000001/0001111111-26-000001"
    conn.execute(
        "update filings set accession_number = '0001111111-26-000001', source_url = %s where accession_number = 'A-0'",
        (f"{url}-index.htm",),
    )
    noted = form4_xml(owner_cik="0000000011", period=day(3)).replace(
        "</ownershipDocument>", "<remarks>Bought through a trust.</remarks></ownershipDocument>"
    )
    sec.files[url.removeprefix("https://www.sec.gov") + ".txt"] = submission(noted)
    result = corpus.backfill_notes(conn, sec)
    assert (result.documents, count(conn, "select count(*) as n from transactions")) == (1, 3)
    assert "through a trust" in conn.execute("select content from chunks").fetchone()["content"]
    assert corpus.backfill_notes(conn, sec).documents == 0


def test_document_dates_cover_the_cluster_window(conn):
    cluster(conn)
    row = conn.execute("select window_start, window_end from clusters").fetchone()
    [(start, end)] = corpus.document_ranges(conn, conn.execute("select id from companies").fetchone()["id"])
    assert start == row["window_start"] - timedelta(days=180) and end == row["window_end"] + timedelta(days=30)


def many_filings(sec, total: int) -> list[str]:
    """Replace the fake filing list with `total` 8-Ks. Returns their paths, not yet served."""
    accessions = [f"0001111111-26-{n:06d}" for n in range(100, 100 + total)]
    sec.files.clear()
    sec.files["/submissions/CIK0001111111.json"] = submissions([(a, "8-K", day(4), "main.htm") for a in accessions])
    return [f"/Archives/edgar/data/1111111/{a.replace('-', '')}/{a}.txt" for a in accessions]


def test_an_sec_outage_stops_the_run_and_loses_nothing(conn, sec, monkeypatch):
    cluster(conn)
    paths = many_filings(sec, 10)
    get_text, asked = sec.get_text, []

    def outage(url: str):
        if "/Archives/" not in url:
            return get_text(url)
        asked.append(url)
        raise edgar.EdgarUnavailable("SEC returned 503")

    monkeypatch.setattr(sec, "get_text", outage)
    for _ in range(4):
        assert corpus.sync(conn, sec, None).status == "partial"
    assert len(asked) == 4 * corpus.MAX_UNAVAILABLE
    assert count(conn, "select count(*) as n from filing_errors") == 0

    monkeypatch.setattr(sec, "get_text", get_text)
    sec.files.update(dict.fromkeys(paths, EIGHT_K))
    assert corpus.sync(conn, sec, None).documents == 10


def test_failed_documents_count_toward_the_limit(conn, sec):
    cluster(conn)
    many_filings(sec, 10)
    corpus.sync(conn, sec, None, max_documents=4)
    assert count(conn, "select count(*) as n from filing_errors") == 4


def test_an_unexpected_error_in_one_document_does_not_stop_the_others(conn, sec, monkeypatch):
    cluster(conn)
    paths = many_filings(sec, 3)
    sec.files.update(dict.fromkeys(paths, EIGHT_K))
    fetch_text = corpus.fetch_text

    def flaky(client, ref):
        if ref.accession_number.endswith("100"):
            raise RuntimeError("parser bug")
        return fetch_text(client, ref)

    monkeypatch.setattr(corpus, "fetch_text", flaky)
    result = corpus.sync(conn, sec, None)
    assert result.documents == 2 and "parser bug" in result.errors[0]


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (httpx.Response(503), edgar.EdgarUnavailable),
        (httpx.Response(403, text="Undeclared automated tool"), edgar.EdgarUnavailable),
        (httpx.ConnectError("down"), edgar.EdgarUnavailable),
        (httpx.DecodingError("bad gzip"), edgar.EdgarError),
    ],
)
def test_client_separates_outages_from_bad_files(monkeypatch, reply, error):
    monkeypatch.setattr(edgar.time, "sleep", lambda seconds: None)

    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(reply, Exception):
            raise reply
        return reply

    client = EdgarClient("Test/1.0 (test@example.com)", transport=httpx.MockTransport(handler))
    with pytest.raises(edgar.EdgarError) as caught:
        client.get_text("https://www.sec.gov/x")
    assert type(caught.value) is error


def test_older_filing_lists_are_read_when_the_window_needs_them(conn, sec):
    cluster(conn)
    accession = "0001111111-25-000001"
    main = json.loads(submissions([(EIGHT_K_ACCESSION, "8-K", day(4), "main.htm")]))
    older = json.loads(submissions([(accession, "8-K/A", day(100), "old.htm")]))["filings"]["recent"]
    main["filings"]["files"] = [
        {"name": "CIK0001111111-submissions-001.json", "filingFrom": day(150), "filingTo": day(90)},
        {"name": "CIK0001111111-submissions-002.json", "filingFrom": day(900), "filingTo": day(800)},
    ]
    sec.files["/submissions/CIK0001111111.json"] = json.dumps(main)
    sec.files["/submissions/CIK0001111111-submissions-001.json"] = json.dumps(older)
    sec.files[f"/Archives/edgar/data/1111111/{accession.replace('-', '')}/{accession}.txt"] = EIGHT_K
    result = corpus.sync(conn, sec, None)
    assert (result.status, result.documents) == ("success", 2)
    assert not any("002.json" in path for path in sec.requests)


def test_a_new_cluster_is_fetched_without_waiting_for_the_daily_check(conn, sec):
    cluster(conn)
    corpus.sync(conn, sec, None)
    before = len(sec.requests)
    conn.execute("update clusters set first_detected_at = now() + interval '1 second'")
    corpus.sync(conn, sec, None)
    assert len(sec.requests) == before + 1


def test_one_bad_passage_does_not_block_the_other_vectors(conn, sec):
    cluster(conn)

    class Picky(FakeEmbedder):
        def embed(self, texts):
            if any("Revenue fell" in text for text in texts):
                raise RuntimeError("bad passage")
            return super().embed(texts)

    result = corpus.sync(conn, sec, Picky())
    total = count(conn, "select count(*) as n from chunks")
    assert result.embedded == total - 1 and "bad passage" in result.errors[0]


def test_backfill_stops_when_sec_is_unavailable(conn, sec, monkeypatch):
    cluster(conn)
    conn.execute("update filings set source_url = 'https://www.sec.gov/' || accession_number || '-index.htm'")
    asked = []

    def outage(url: str):
        asked.append(url)
        raise edgar.EdgarUnavailable("SEC returned 503")

    monkeypatch.setattr(sec, "get_text", outage)
    assert corpus.backfill_notes(conn, sec).status == "partial"
    assert len(asked) == 1


def test_a_notes_failure_keeps_the_form_4(conn, monkeypatch):
    def broken(*args, **kwargs):
        with conn.transaction():
            conn.execute("select 'x'::integer")

    monkeypatch.setattr("app.ingestion.store_notes", broken)
    with conn.transaction():
        persist_filing(conn, noted_filing())
    assert count(conn, "select count(*) as n from transactions") == 1


def test_amendments_can_be_stored_after_an_upgrade(conn):
    from app.db import apply_schema

    conn.execute("alter table documents drop constraint documents_form_type_check")
    conn.execute("alter table documents add constraint documents_form_type_check check (form_type in ('8-K'))")
    apply_schema(conn)
    company_id = store_cluster(conn)
    added = corpus.store_text(
        conn,
        company_id=company_id,
        accession_number="x",
        form_type="8-K/A",
        filed_at=date.today(),
        source_url="",
        text="Corrected.",
    )
    assert added == 1


def test_bad_passages_at_the_front_do_not_block_the_others(conn):
    company_id = store_cluster(conn)
    for n in range(8):
        corpus.store_text(
            conn,
            company_id=company_id,
            accession_number=f"d{n}",
            form_type="8-K",
            filed_at=date.today(),
            source_url="",
            text="bad" if n < 5 else "good",
        )

    class Picky(FakeEmbedder):
        def embed(self, texts):
            if "bad" in texts:
                raise RuntimeError("rejected")
            return super().embed(texts)

    result = corpus.SyncResult()
    corpus._embed_pending(conn, Picky(), result, deadline=corpus.time.monotonic() + 30)
    assert result.embedded == 3 and len(result.errors) == 5


def test_a_company_that_keeps_failing_goes_to_the_back_of_the_queue(conn, sec):
    first = store_cluster(conn)
    second = store_cluster(conn, issuer="0002222222", prefix="B")
    run_detection(conn, [first, second])
    many_filings(sec, 3)  # listed for the first company, but none can be fetched
    corpus.sync(conn, sec, None, max_documents=1)
    tried = conn.execute("select count(*) as n from companies where documents_tried_at is not null").fetchone()["n"]
    assert tried == 2
    sec.requests.clear()
    conn.execute("update companies set documents_tried_at = now() - interval '1 day' where id = %s", (second,))
    corpus.sync(conn, sec, None, max_documents=0)
    assert sec.requests[0] == "/submissions/CIK0002222222.json"
