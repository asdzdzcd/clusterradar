"""Read models for the dashboard. Rows are returned in the camelCase shape the React app uses."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg

from .settings_store import get_settings_row, to_api

CLUSTER_COLUMNS = """
    c.id::text as id, c.company_id::text as "companyId", co.ticker, co.name as "companyName", co.cik,
    c.window_start as "windowStart", c.window_end as "windowEnd", c.insider_count as "insiderCount",
    c.transaction_count as "transactionCount", c.total_value as "totalValue",
    c.total_shares as "totalShares", c.score, c.status, c.rule_version as "ruleVersion",
    c.is_demo as "isDemo", c.first_detected_at as "firstDetectedAt",
    c.last_evaluated_at as "lastEvaluatedAt", c.alerted_at as "alertedAt"
"""

TRANSACTION_COLUMNS = """
    t.id::text as id, t.company_id::text as "companyId", co.ticker, co.name as "companyName",
    t.insider_id::text as "insiderId", i.name as "insiderName", t.officer_title as "officerTitle",
    t.transaction_date as "transactionDate", t.transaction_code as "transactionCode",
    t.acquired_disposed as "acquiredDisposed", t.security_title as "securityTitle", t.shares,
    t.price, t.value, t.shares_owned_after as "sharesOwnedAfter", t.is_director as "isDirector",
    t.is_officer as "isOfficer", t.is_derivative as "isDerivative", t.planned_trade as "plannedTrade",
    t.superseded, t.accession_number as "accessionNumber", nullif(f.source_url, '') as "sourceUrl"
"""


def to_json(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: to_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [to_json(item) for item in value]
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def _members(connection: psycopg.Connection, cluster_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    rows = connection.execute(
        """
        select cluster_id::text as "clusterId", insider_id::text as id, insider_id::text as "insiderId",
               name, officer_title as "officerTitle", is_director as "isDirector",
               is_officer as "isOfficer", transaction_count as "transactionCount",
               total_value as "totalValue"
        from cluster_insiders where cluster_id = any(%s::uuid[])
        order by total_value desc
        """,
        (cluster_ids,),
    ).fetchall()
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row.pop("clusterId"), []).append(row)
    return grouped


def dashboard(connection: psycopg.Connection, days: int = 90) -> dict[str, Any]:
    today = date.today()
    purchase_filter = """transaction_code = 'P' and acquired_disposed = 'A' and not is_derivative
                         and not superseded and transaction_date >= %(since30)s"""
    params = {"since": today - timedelta(days=days), "since30": today - timedelta(days=30)}

    stats = connection.execute(
        f"""
        select
          (select count(*) from clusters where status = 'active' and window_end >= %(since)s) as "activeClusters",
          (select count(*) from companies) as "trackedCompanies",
          (select count(distinct insider_id) from transactions where {purchase_filter}) as "insidersBuying30d",
          (select coalesce(sum(value), 0) from transactions where {purchase_filter}) as "purchaseVolume30d",
          (select count(*) from transactions where {purchase_filter}) as "purchaseCount30d",
          (select count(*) from filings) as "filingsProcessed",
          (select count(*) from clusters where status = 'active'
             and first_detected_at >= now() - interval '7 days') as "newClusters7d"
        """,
        params,
    ).fetchone()

    clusters = connection.execute(
        f"""select {CLUSTER_COLUMNS} from clusters c join companies co on co.id = c.company_id
            where c.window_end >= %(since)s and c.status <> 'expired'
            order by c.window_end desc, c.score desc limit 50""",
        params,
    ).fetchall()
    members = _members(connection, [row["id"] for row in clusters])
    for row in clusters:
        row["members"] = members.get(row["id"], [])

    # Recent open-market buys are the interesting rows; the full market produces
    # thousands of awards and sales a day.
    transactions = connection.execute(
        f"""select {TRANSACTION_COLUMNS} from transactions t
            join companies co on co.id = t.company_id join insiders i on i.id = t.insider_id
            join filings f on f.id = t.filing_id
            where t.transaction_code = 'P' and t.acquired_disposed = 'A' and not t.is_derivative
            order by t.transaction_date desc, t.created_at desc limit 20"""
    ).fetchall()

    filings = connection.execute(
        """
        select f.id::text as id, f.accession_number as "accessionNumber", co.ticker,
               co.name as "companyName", f.form_type as "formType", f.filed_at as "filedAt",
               f.period_of_report as "periodOfReport", nullif(f.source_url, '') as "sourceUrl",
               f.source, (select count(*) from transactions t where t.filing_id = f.id) as "transactionCount"
        from filings f join companies co on co.id = f.company_id
        order by f.filed_at desc, f.created_at desc limit 10
        """
    ).fetchall()

    runs = connection.execute(
        """
        select id::text as id, trigger, status, started_at as "startedAt", finished_at as "finishedAt",
               days_scanned as "daysScanned", filings_seen as "filingsSeen",
               filings_ingested as "filingsIngested", transactions_inserted as "transactionsInserted",
               clusters_detected as "clustersDetected", error_message as "errorMessage"
        from ingestion_runs order by started_at desc limit 6
        """
    ).fetchall()

    alerts = connection.execute(
        """
        select id::text as id, cluster_id::text as "clusterId", channel, status, destination, subject,
               body, error, created_at as "createdAt", sent_at as "sentAt"
        from alerts order by created_at desc limit 8
        """
    ).fetchall()

    sources = connection.execute(
        """select exists (select 1 from filings where source = 'demo') as demo,
                  exists (select 1 from filings where source = 'edgar') as live"""
    ).fetchone()

    return to_json(
        {
            "stats": stats,
            "clusters": clusters,
            "recentTransactions": transactions,
            "recentFilings": filings,
            "runs": runs,
            "alerts": alerts,
            "settings": to_api(get_settings_row(connection)),
            "hasDemoData": sources["demo"],
            "hasLiveData": sources["live"],
        }
    )


def cluster_detail(connection: psycopg.Connection, cluster_id: str) -> dict[str, Any] | None:
    cluster = connection.execute(
        f"""select {CLUSTER_COLUMNS} from clusters c join companies co on co.id = c.company_id
            where c.id = %s""",
        (cluster_id,),
    ).fetchone()
    if cluster is None:
        return None
    cluster["members"] = _members(connection, [cluster_id]).get(cluster_id, [])
    cluster["transactions"] = connection.execute(
        f"""select {TRANSACTION_COLUMNS} from cluster_transactions ct
            join transactions t on t.id = ct.transaction_id
            join companies co on co.id = t.company_id join insiders i on i.id = t.insider_id
            join filings f on f.id = t.filing_id
            where ct.cluster_id = %s order by t.transaction_date""",
        (cluster_id,),
    ).fetchall()
    return to_json(cluster)
