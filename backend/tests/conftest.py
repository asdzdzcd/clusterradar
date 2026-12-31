"""Shared fixtures. Database tests need TEST_DATABASE_URL and are skipped without it.

The test database is wiped before every test: never point it at real data.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import psycopg
import pytest

from app.config import get_settings
from app.db import apply_schema, connect

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")


def form4_xml(
    *,
    issuer_cik: str = "0001111111",
    ticker: str = "ACME",
    owner_cik: str = "0002222222",
    owner_name: str = "Jane Example",
    period: str = "2026-01-06",
    rows: str | None = None,
    planned: str = "0",
    namespace: str = "",
) -> str:
    rows = rows if rows is not None else transaction_row()
    xmlns = f' xmlns="{namespace}"' if namespace else ""
    return f"""<?xml version="1.0"?>
<ownershipDocument{xmlns}>
  <schemaVersion>X0508</schemaVersion>
  <documentType>4</documentType>
  <periodOfReport>{period}</periodOfReport>
  <aff10b5One>{planned}</aff10b5One>
  <issuer>
    <issuerCik>{issuer_cik}</issuerCik>
    <issuerName>Acme Industries Inc</issuerName>
    <issuerTradingSymbol>{ticker}</issuerTradingSymbol>
  </issuer>
  <reportingOwner>
    <reportingOwnerId><rptOwnerCik>{owner_cik}</rptOwnerCik><rptOwnerName>{owner_name}</rptOwnerName></reportingOwnerId>
    <reportingOwnerRelationship>
      <isDirector>0</isDirector><isOfficer>1</isOfficer><isTenPercentOwner>0</isTenPercentOwner>
      <officerTitle>Chief Financial Officer</officerTitle>
    </reportingOwnerRelationship>
  </reportingOwner>
  <nonDerivativeTable>{rows}</nonDerivativeTable>
</ownershipDocument>"""


def transaction_row(
    *,
    day: str = "2026-01-05",
    code: str = "P",
    shares: str = "1,200",
    price: str = "<value>125.50</value>",
    acquired: str = "A",
) -> str:
    return f"""
    <nonDerivativeTransaction>
      <securityTitle><value>Common Stock</value></securityTitle>
      <transactionDate><value>{day}</value></transactionDate>
      <transactionCoding><transactionFormType>4</transactionFormType><transactionCode>{code}</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>{shares}</value></transactionShares>
        <transactionPricePerShare>{price}</transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>{acquired}</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
      <postTransactionAmounts><sharesOwnedFollowingTransaction><value>9000</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
      <ownershipNature><directOrIndirectOwnership><value>D</value></directOrIndirectOwnership></ownershipNature>
    </nonDerivativeTransaction>"""


def submission(xml: str) -> str:
    return f"<SEC-DOCUMENT>\n<DOCUMENT>\n<TYPE>4\n<TEXT>\n<XML>\n{xml}\n</XML>\n</TEXT>\n</DOCUMENT>\n</SEC-DOCUMENT>"


def index_text(rows: list[tuple[str, str, str, str]]) -> str:
    """rows: (form type, company, cik, accession). Each filing is listed twice, as on EDGAR."""
    header = (
        "Description:           Daily Index of EDGAR Dissemination Feed by Form Type\n\n"
        "Form Type   Company Name                                                  CIK         Date Filed  File Name\n"
        + "-" * 140
        + "\n"
    )
    lines = []
    for form, company, cik, accession in rows:
        for name, listed_cik in ((company, cik), ("Some Owner", "2222222")):
            lines.append(f"{form:<17}{name:<62}{listed_cik:<12}20260107    edgar/data/{listed_cik}/{accession}.txt")
    return header + "\n".join(lines) + "\n"


@pytest.fixture(autouse=True)
def clean_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in (
        "AUTH_MODE",
        "ENVIRONMENT",
        "COGNITO_REGION",
        "COGNITO_USER_POOL_ID",
        "COGNITO_CLIENT_ID",
        "SNS_TOPIC_ARN",
        "AWS_REGION",
        "INGEST_FUNCTION_NAME",
        "DB_SECRET_ARN",
        "EMBEDDING_MODEL_ID",
        "EMBEDDING_REGION",
        "ASK_ENABLED",
        "ASK_FUNCTION_NAME",
        "ASK_MODEL",
        "ASK_EFFORT",
        "ASK_DAILY_LIMIT",
        "ANTHROPIC_SECRET_ARN",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL or "postgresql://unused")
    monkeypatch.setenv("DEMO_AUTOSEED", "false")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def db_url() -> str:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as connection:
        connection.execute("drop schema public cascade; create schema public;")
        apply_schema(connection)
    return TEST_DATABASE_URL


@pytest.fixture
def conn(db_url: str) -> Iterator[psycopg.Connection]:
    with connect(db_url, autocommit=True) as connection:
        yield connection
