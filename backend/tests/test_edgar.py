from datetime import date
from decimal import Decimal

import httpx
import pytest

from app import edgar
from app.edgar import (
    EdgarClient,
    EdgarError,
    daily_index_url,
    extract_ownership_xml,
    parse_daily_index,
    parse_ownership_xml,
)

from .conftest import form4_xml, index_text, submission, transaction_row

META = {"accession_number": "0001111111-26-000001", "form_type": "4", "filed_at": date(2026, 1, 7), "source_url": "u"}


def test_daily_index_url_uses_quarter_folder():
    assert daily_index_url(date(2026, 12, 4)).endswith("/daily-index/2026/QTR4/form.20261204.idx")
    assert "/QTR1/" in daily_index_url(date(2026, 3, 31))


def test_daily_index_keeps_form_4_and_dedupes_double_listing():
    text = index_text(
        [
            ("4", "Acme Industries Inc", "1111111", "0001111111-26-000001"),
            ("4/A", "Beta Corp", "3333333", "0003333333-26-000002"),
            ("10-K", "Gamma Inc", "4444444", "0004444444-26-000003"),
            ("SC 13D", "Delta Inc", "5555555", "0005555555-26-000004"),
        ]
    )
    entries = parse_daily_index(text)
    assert [(entry.form_type, entry.accession_number) for entry in entries] == [
        ("4", "0001111111-26-000001"),
        ("4/A", "0003333333-26-000002"),
    ]
    assert entries[0].filed_at == date(2026, 1, 7)
    assert entries[0].path == "edgar/data/1111111/0001111111-26-000001.txt"


def test_parses_issuer_owner_and_transaction_economics():
    filing = parse_ownership_xml(form4_xml(), **META)
    assert (filing.issuer_cik, filing.issuer_ticker) == ("0001111111", "ACME")
    assert filing.owner.name == "Jane Example" and filing.owner.is_officer
    assert filing.owner.officer_title == "Chief Financial Officer"
    assert filing.period_of_report == date(2026, 1, 6)
    [row] = filing.transactions
    assert row.transaction_code == "P" and row.acquired_disposed == "A"
    assert row.shares == Decimal("1200")  # thousands separator handled
    assert row.value == Decimal("150600.00")
    assert row.shares_owned_after == Decimal("9000")


def test_price_given_only_as_footnote_is_none_not_zero():
    xml = form4_xml(rows=transaction_row(price='<footnoteId id="F1"/>'))
    [row] = parse_ownership_xml(xml, **META).transactions
    assert row.price is None and row.value is None


def test_reads_10b5_1_checkbox_and_namespaced_documents():
    filing = parse_ownership_xml(form4_xml(planned="1", namespace="urn:example"), **META)
    assert filing.planned_trade is True
    assert len(filing.transactions) == 1


def test_placeholder_ticker_is_blank():
    assert parse_ownership_xml(form4_xml(ticker="NONE"), **META).issuer_ticker == ""


def test_missing_owner_cik_is_an_error_not_a_made_up_insider():
    with pytest.raises(EdgarError, match="reporting owner"):
        parse_ownership_xml(form4_xml(owner_cik=""), **META)


def test_rejects_entity_expansion_attacks():
    bomb = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><ownershipDocument>&a;</ownershipDocument>'
    with pytest.raises(EdgarError, match="unsafe"):  # defusedxml refuses entity declarations
        parse_ownership_xml(bomb, **META)


def test_extracts_ownership_xml_from_full_submission():
    assert extract_ownership_xml(submission(form4_xml())).startswith("<?xml")
    with pytest.raises(EdgarError):
        extract_ownership_xml("<SEC-DOCUMENT>no xml</SEC-DOCUMENT>")


def test_client_requires_contact_email_in_user_agent():
    with pytest.raises(EdgarError, match="SEC_USER_AGENT"):
        EdgarClient("ClusterRadar/2.0")


def test_client_retries_throttling_and_returns_none_for_404(monkeypatch):
    monkeypatch.setattr(edgar.time, "sleep", lambda seconds: None)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        assert "@" in request.headers["User-Agent"]
        if request.url.path.endswith("missing"):
            return httpx.Response(404)
        calls["n"] += 1
        return httpx.Response(429) if calls["n"] < 3 else httpx.Response(200, text="ok")

    client = EdgarClient("Test/1.0 (test@example.com)", transport=httpx.MockTransport(handler))
    assert client.get_text("https://www.sec.gov/ok") == "ok"
    assert calls["n"] == 3
    assert client.get_text("https://www.sec.gov/missing") is None


# What sec.gov really sends (checked live, Dec 2026): a missing Archives file is an S3
# AccessDenied 403, while a client without a declared User-Agent gets an HTML 403 page.
S3_MISSING = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>'
)
BLOCKED = "<html><head><title>SEC.gov | Your Request Originates from an Undeclared Automated Tool</title></head></html>"


def test_client_treats_s3_access_denied_as_missing_but_raises_when_blocked():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text=S3_MISSING if request.url.path.endswith("missing") else BLOCKED)

    client = EdgarClient("Test/1.0 (test@example.com)", transport=httpx.MockTransport(handler))
    assert client.get_text("https://www.sec.gov/missing") is None
    with pytest.raises(EdgarError, match="SEC_USER_AGENT"):
        client.get_text("https://www.sec.gov/blocked")
