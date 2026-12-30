"""Database-backed tests for persistence, detection reconciliation, demo data and ingestion."""

from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from app import demo, edgar
from app.edgar import EdgarClient, parse_ownership_xml
from app.ingestion import create_run, ingest, persist_filing, run_detection

from .conftest import form4_xml, index_text, submission, transaction_row

TODAY = date.today()


def day(offset: int) -> str:
    return (TODAY - timedelta(days=offset)).isoformat()


def filing(
    accession: str,
    owner: str,
    traded: str,
    *,
    form: str = "4",
    price: str = "50",
    issuer: str = "0001111111",
    code: str = "P",
):
    xml = form4_xml(
        issuer_cik=issuer,
        owner_cik=owner,
        owner_name=f"Owner {owner[-2:]}",
        period=traded,
        rows=transaction_row(day=traded, price=f"<value>{price}</value>", shares="1000", code=code),
    )
    return parse_ownership_xml(xml, accession_number=accession, form_type=form, filed_at=TODAY, source_url="u")


def count(conn, sql: str, params=()) -> int:
    return conn.execute(sql, params).fetchone()["n"]


def store_cluster(conn, issuer: str = "0001111111", prefix: str = "A") -> str:
    company_ids = set()
    for n, owner in enumerate(("0000000011", "0000000012", "0000000013")):
        company_id, _ = persist_filing(conn, filing(f"{prefix}-{n}", owner, day(3 - n), issuer=issuer))
        company_ids.add(company_id)
    return company_ids.pop()


def test_persisting_the_same_filing_twice_is_idempotent(conn):
    first = persist_filing(conn, filing("A-1", "0000000011", day(2)))
    second = persist_filing(conn, filing("A-1", "0000000011", day(2)))
    assert first[1] == 1 and second[1] == 0
    assert count(conn, "select count(*) as n from transactions") == 1


def test_amendment_replaces_the_original_instead_of_double_counting(conn):
    company_id = store_cluster(conn)
    run_detection(conn, [company_id])
    before = conn.execute("select total_value from clusters").fetchone()["total_value"]

    # Owner 11 files a Form 4/A correcting the price from 50 to 55.
    persist_filing(conn, filing("A-0-amend", "0000000011", day(3), form="4/A", price="55"))
    run_detection(conn, [company_id])
    cluster = conn.execute("select total_value, transaction_count from clusters").fetchone()
    assert float(before) == 150_000
    assert float(cluster["total_value"]) == 155_000  # 55k + 50k + 50k, not 205k
    assert cluster["transaction_count"] == 3
    assert count(conn, "select count(*) as n from transactions where superseded") == 1


def test_new_cluster_alerts_once_and_rerun_does_not_repeat(conn):
    company_id = store_cluster(conn)
    assert run_detection(conn, [company_id])["newClusters"] == 1
    assert run_detection(conn, [company_id])["newClusters"] == 0
    assert count(conn, "select count(*) as n from alerts where channel = 'in-app'") == 1


def test_dismissed_cluster_stays_dismissed_and_silent_when_it_grows(conn):
    company_id = store_cluster(conn)
    run_detection(conn, [company_id])
    conn.execute("update clusters set status = 'dismissed'")
    persist_filing(conn, filing("A-9", "0000000014", day(0)))
    run_detection(conn, [company_id])
    row = conn.execute("select status, insider_count from clusters").fetchone()
    assert (row["status"], row["insider_count"]) == ("dismissed", 4)
    assert count(conn, "select count(*) as n from clusters") == 1
    assert count(conn, "select count(*) as n from alerts") == 1


def test_tightening_the_rule_expires_clusters_that_no_longer_qualify(conn):
    company_id = store_cluster(conn)
    run_detection(conn, [company_id])
    conn.execute("update radar_settings set min_insiders = 4")
    run_detection(conn, create_alerts=False)
    assert conn.execute("select status from clusters").fetchone()["status"] == "expired"


def test_clearing_demo_data_keeps_live_clusters_and_alerts(conn):
    live_company = store_cluster(conn)
    run_detection(conn, [live_company])
    demo.seed(conn)
    assert count(conn, "select count(*) as n from clusters where is_demo") == 3  # DEMOD has only 2 insiders
    demo.clear(conn)
    assert count(conn, "select count(*) as n from clusters") == 1
    assert count(conn, "select count(*) as n from alerts") == 1
    assert count(conn, "select count(*) as n from companies where source = 'demo'") == 0


def test_demo_uses_fictional_companies_only(conn):
    demo.seed(conn)
    rows = conn.execute("select cik, name from companies").fetchall()
    assert all(row["cik"].startswith("99") and row["name"].endswith("(demo)") for row in rows)


# --------------------------------------------------------------------------- ingestion run


def fake_sec(filings: dict[str, str], index_days: dict[str, str]):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        for day_key, text in index_days.items():
            if path.endswith(f"form.{day_key}.idx"):
                return httpx.Response(200, text=text)
        for accession, body in filings.items():
            if path.endswith(f"{accession}.txt"):
                return httpx.Response(200, text=body)
        # sec.gov answers a missing Archives file with an S3-style 403, not a 404.
        return httpx.Response(403, text="<Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>")

    return EdgarClient("Test/1.0 (test@example.com)", transport=httpx.MockTransport(handler))


def test_ingest_scans_the_daily_index_detects_and_resumes(conn, monkeypatch):
    monkeypatch.setattr(edgar.time, "sleep", lambda seconds: None)
    owners = ("0000000021", "0000000022", "0000000023")
    accessions = [f"000999999{n}-26-00000{n}" for n in range(1, 4)]
    filings = {
        accession: submission(
            form4_xml(
                owner_cik=owner,
                period=day(5 - n),
                rows=transaction_row(day=day(5 - n), price="<value>40</value>", shares="1000"),
            )
        )
        for n, (accession, owner) in enumerate(zip(accessions, owners, strict=True))
    }
    filings["0009999994-26-000004"] = "<SEC-DOCUMENT>broken</SEC-DOCUMENT>"
    index = index_text([("4", "Acme", "1111111", accession) for accession in [*accessions, "0009999994-26-000004"]])
    # Run "today" on the latest weekday: EDGAR publishes no index on weekends.
    run_day = TODAY - timedelta(days=max(0, TODAY.weekday() - 4))
    client = fake_sec(filings, {run_day.strftime("%Y%m%d"): index})

    # Budget of 2 filings: the day stays partial and the next run picks up the rest.
    first = ingest(conn, client, create_run(conn, "manual"), max_filings=2, backfill_days=3, today=run_day)
    assert (first.status, first.filings_ingested) == ("success", 2)
    assert conn.execute("select status from index_days where day = %s", (run_day,)).fetchone()["status"] == "partial"

    second = ingest(conn, client, create_run(conn, "manual"), max_filings=10, backfill_days=3, today=run_day)
    assert (second.status, second.filings_ingested, second.clusters_detected) == ("partial", 1, 1)
    assert "No ownershipDocument" in second.errors[0]
    assert count(conn, "select count(*) as n from clusters where status = 'active'") == 1
    assert count(conn, "select count(*) as n from filing_errors") == 1
    # Older days had no index (S3 403) and weekends are never fetched: both are recorded so
    # they are not asked for again. Yesterday's index may still appear, so a weekday stays open.
    expected = sum(1 for offset in range(1, 4) if offset > 1 or (run_day - timedelta(days=offset)).weekday() >= 5)
    assert count(conn, "select count(*) as n from index_days where status = 'no_index'") == expected


def test_only_one_ingestion_runs_at_a_time(conn, db_url):
    from app.db import connect

    with connect(db_url, autocommit=True) as other:
        other.execute("select pg_advisory_lock(4201337)")
        result = ingest(conn, fake_sec({}, {}), create_run(conn, "manual"), max_filings=5, backfill_days=1)
        other.execute("select pg_advisory_unlock(4201337)")
    assert result.status == "skipped"


# --------------------------------------------------------------------------- API


@pytest.fixture
def api(db_url, monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "disabled")
    from app.config import get_settings

    get_settings.cache_clear()
    from app.main import app

    return TestClient(app)


def test_dashboard_and_cluster_detail_shapes(api, conn):
    demo.seed(conn)
    data = api.get("/api/dashboard").json()
    assert data["hasDemoData"] and not data["hasLiveData"]
    assert data["stats"]["activeClusters"] == 3
    cluster = data["clusters"][0]
    assert {"ticker", "companyName", "windowStart", "members", "score", "isDemo"} <= cluster.keys()
    detail = api.get(f"/api/clusters/{cluster['id']}").json()
    assert len(detail["transactions"]) == detail["transactionCount"]
    assert detail["transactions"][0]["sourceUrl"] is None  # demo rows link nowhere


def test_settings_are_validated_and_rerun_detection(api, conn):
    demo.seed(conn)
    assert api.put("/api/settings", json={"minInsiders": 1}).status_code == 422
    assert api.put("/api/settings", json={"alertEmail": "not-an-email"}).status_code == 422
    assert api.put("/api/settings", json={"unknown": 1}).status_code == 422
    response = api.put("/api/settings", json={"minInsiders": 4})
    assert response.status_code == 200
    assert response.json()["detection"]["clustersDetected"] == 1  # only DEMOA has 4 insiders


def test_unknown_cluster_is_404(api):
    assert api.get("/api/clusters/not-a-uuid").status_code == 404
    assert api.get("/api/clusters/00000000-0000-4000-8000-000000000000").status_code == 404


def test_an_sec_outage_does_not_use_up_a_form_4s_attempts(conn, monkeypatch):
    monkeypatch.setattr(edgar.time, "sleep", lambda seconds: None)
    accessions = [f"0009999991-26-00000{n}" for n in range(1, 6)]
    run_day = TODAY - timedelta(days=max(0, TODAY.weekday() - 4))
    index = index_text([("4", "Acme", "1111111", accession) for accession in accessions])
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(f"form.{run_day:%Y%m%d}.idx"):
            return httpx.Response(200, text=index)
        if request.url.path.endswith(".idx"):
            return httpx.Response(404)
        asked.append(request.url.path)
        return httpx.Response(503)

    client = EdgarClient("Test/1.0 (test@example.com)", transport=httpx.MockTransport(handler))
    result = ingest(conn, client, create_run(conn, "manual"), max_filings=10, backfill_days=2, today=run_day)
    assert result.status == "failed" and len(set(asked)) == 1
    assert count(conn, "select count(*) as n from filing_errors") == 0
    assert conn.execute("select status from index_days where day = %s", (run_day,)).fetchone()["status"] == "partial"


def test_an_outage_on_a_later_index_still_detects_stored_clusters(conn, monkeypatch):
    monkeypatch.setattr(edgar.time, "sleep", lambda seconds: None)
    run_day = date(2026, 1, 8)  # a Thursday
    traded = "2026-01-06"
    owners = {f"000999999{n}-26-00000{n}": f"000000002{n}" for n in range(1, 4)}
    index = index_text([("4", "Acme", "1111111", accession) for accession in owners])

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("form.20260107.idx"):
            return httpx.Response(200, text=index)
        if path.endswith("form.20260108.idx"):
            return httpx.Response(503)
        for accession, owner in owners.items():
            if path.endswith(f"{accession}.txt"):
                rows = transaction_row(day=traded, price="<value>40</value>", shares="1000")
                return httpx.Response(200, text=submission(form4_xml(owner_cik=owner, period=traded, rows=rows)))
        return httpx.Response(404)

    client = EdgarClient("Test/1.0 (test@example.com)", transport=httpx.MockTransport(handler))
    monkeypatch.setattr("app.ingestion.run_detection", lambda c, ids: {"clustersDetected": len(ids)})
    result = ingest(conn, client, create_run(conn, "manual"), max_filings=10, backfill_days=1, today=run_day)
    assert (result.status, result.filings_ingested, result.clusters_detected) == ("partial", 3, 1)
    assert conn.execute("select count(*) as n from index_days where day = %s", (run_day,)).fetchone()["n"] == 0
