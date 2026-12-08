"""Synthetic demo dataset.

Every company, person and CIK here is fictional (CIKs start with 99, a range
EDGAR has not issued), so nothing can be mistaken for a real insider trade.
Clearing the demo deletes demo companies only; foreign keys cascade to their
filings, transactions, clusters and alerts, and live EDGAR data is untouched.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import psycopg

from .edgar import ParsedFiling, ParsedOwner, ParsedTransaction
from .ingestion import persist_filing, run_detection

COMPANIES = {
    "DEMOA": ("9900000001", "Harbor Lane Robotics (demo)"),
    "DEMOB": ("9900000002", "Copperfield Foods (demo)"),
    "DEMOC": ("9900000003", "Northgate Biotherapeutics (demo)"),
    "DEMOD": ("9900000004", "Ridgeway Freight (demo)"),
}

# (ticker, owner cik suffix, owner name, title, is_director, days ago, code, shares, price)
TRADES = [
    ("DEMOA", 1, "Dana Whitfield", "Chief Financial Officer", False, 6, "P", 12_000, "18.40"),
    ("DEMOA", 2, "Priya Raman", "Director", True, 4, "P", 5_000, "18.95"),
    ("DEMOA", 3, "Tomas Lindqvist", "SVP, Operations", False, 2, "P", 3_200, "19.10"),
    ("DEMOA", 4, "Grace Okafor", "Chief Executive Officer", False, 1, "P", 10_000, "19.30"),
    ("DEMOA", 2, "Priya Raman", "Director", True, 19, "S", 2_000, "17.20"),
    ("DEMOB", 5, "Ellen Marsh", "Chief Financial Officer", False, 12, "P", 4_500, "41.80"),
    ("DEMOB", 6, "Rafael Ortiz", "Director", True, 8, "P", 2_800, "42.60"),
    ("DEMOB", 7, "Hana Sato", "President", False, 3, "P", 2_100, "43.05"),
    ("DEMOC", 8, "Leo Brandt", "Chief Financial Officer", False, 3, "P", 9_000, "6.25"),
    ("DEMOC", 9, "Amara Diallo", "Director", True, 2, "P", 4_000, "6.40"),
    ("DEMOC", 10, "Wen Zhao", "General Counsel", False, 1, "P", 3_500, "6.55"),
    ("DEMOC", 8, "Leo Brandt", "Chief Financial Officer", False, 17, "M", 5_000, "0"),
    ("DEMOD", 11, "Owen Price", "Director", True, 5, "P", 900, "27.30"),
    ("DEMOD", 12, "Mila Novak", "VP, Engineering", False, 3, "P", 1_400, "27.90"),
]


def seed(connection: psycopg.Connection, today: date | None = None) -> dict[str, int]:
    today = today or date.today()
    company_ids: set[str] = set()
    for sequence, (ticker, owner_suffix, name, title, is_director, days_ago, code, shares, price) in enumerate(
        TRADES, 1
    ):
        cik, company_name = COMPANIES[ticker]
        traded = today - timedelta(days=days_ago)
        price_value = Decimal(price)
        share_count = Decimal(shares)
        filing = ParsedFiling(
            accession_number=f"DEMO-{ticker}-{sequence:04d}",
            form_type="4",
            filed_at=traded + timedelta(days=2),
            period_of_report=traded,
            issuer_cik=cik,
            issuer_name=company_name,
            issuer_ticker=ticker,
            owner=ParsedOwner(
                cik=f"99100000{owner_suffix:02d}",
                name=name,
                is_director=is_director,
                is_officer=not is_director,
                is_ten_percent_owner=False,
                officer_title=title,
            ),
            planned_trade=False,
            source_url="",  # no SEC document exists for a fictional filing
            transactions=[
                ParsedTransaction(
                    row_index=1,
                    transaction_date=traded,
                    security_title="Common Stock",
                    transaction_code=code,
                    acquired_disposed="D" if code == "S" else "A",
                    shares=share_count,
                    price=price_value if price_value > 0 else None,
                    value=(share_count * price_value).quantize(Decimal("0.01")) if price_value > 0 else None,
                    shares_owned_after=None,
                    direct_ownership=True,
                    is_derivative=False,
                )
            ],
        )
        company_id, _ = persist_filing(connection, filing, source="demo")
        company_ids.add(company_id)

    detection = run_detection(connection, sorted(company_ids))
    connection.execute("update radar_settings set demo_initialized = true where id = 'default'")
    return {"companies": len(company_ids), "filings": len(TRADES), "clusters": detection["clustersDetected"]}


def clear(connection: psycopg.Connection) -> None:
    connection.execute("delete from companies where source = 'demo'")
    connection.execute(
        "delete from insiders where cik like '991%' and not exists "
        "(select 1 from transactions t where t.insider_id = insiders.id)"
    )
    connection.execute("update radar_settings set demo_initialized = true where id = 'default'")


def ensure_seeded(connection: psycopg.Connection) -> None:
    """Seed the demo once, on a brand-new empty database."""
    row = connection.execute("select demo_initialized from radar_settings where id = 'default'").fetchone()
    if row is None or row["demo_initialized"]:
        return
    if connection.execute("select exists (select 1 from companies) as any").fetchone()["any"]:
        connection.execute("update radar_settings set demo_initialized = true where id = 'default'")
        return
    seed(connection)
