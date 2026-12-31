"""Ingestion pipeline: EDGAR daily index -> Form 4 parsing -> PostgreSQL -> detection -> alerts."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta

import psycopg

from . import alerts
from .corpus import record_filing_error, store_notes
from .db import INGEST_LOCK_ID
from .detection import DetectedCluster, Purchase, detect_clusters
from .edgar import (
    EdgarClient,
    EdgarError,
    EdgarUnavailable,
    IndexEntry,
    ParsedFiling,
    daily_index_url,
    fetch_filing,
    parse_daily_index,
)
from .settings_store import get_settings_row, rule_settings

log = logging.getLogger(__name__)

MAX_PARSE_ATTEMPTS = 3


# --------------------------------------------------------------------------- persistence


def persist_filing(connection: psycopg.Connection, filing: ParsedFiling, source: str = "edgar") -> tuple[str, int]:
    """Store one filing and its transactions. Returns (company_id, transactions inserted).

    Idempotent: a filing already stored (same accession number) is skipped.
    A Form 4/A restates the original filing, so the owner's earlier rows for the
    same issuer and period are marked superseded and stop counting.
    """
    company = connection.execute(
        """
        insert into companies (cik, ticker, name, source) values (%s, %s, %s, %s)
        on conflict (cik) do update set
            ticker = case when excluded.ticker <> '' then excluded.ticker else companies.ticker end,
            name = excluded.name,
            updated_at = now()
        returning id
        """,
        (filing.issuer_cik, filing.issuer_ticker, filing.issuer_name, source),
    ).fetchone()
    insider = connection.execute(
        """
        insert into insiders (cik, name) values (%s, %s)
        on conflict (cik) do update set name = excluded.name
        returning id
        """,
        (filing.owner.cik, filing.owner.name),
    ).fetchone()
    company_id, insider_id = company["id"], insider["id"]

    stored = connection.execute(
        """
        insert into filings (accession_number, company_id, insider_id, form_type, filed_at,
                             period_of_report, source_url, source)
        values (%s, %s, %s, %s, %s, %s, %s, %s)
        on conflict (accession_number) do nothing
        returning id
        """,
        (
            filing.accession_number,
            company_id,
            insider_id,
            filing.form_type,
            filing.filed_at,
            filing.period_of_report,
            filing.source_url,
            source,
        ),
    ).fetchone()
    if stored is None:
        return str(company_id), 0
    filing_id = stored["id"]

    owner = filing.owner
    with connection.cursor() as cursor:
        cursor.executemany(
            """
            insert into transactions (
                filing_id, row_index, company_id, insider_id, accession_number, transaction_date,
                security_title, transaction_code, acquired_disposed, shares, price, value,
                shares_owned_after, direct_ownership, is_derivative, is_director, is_officer,
                is_ten_percent_owner, officer_title, planned_trade, source)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (
                    filing_id,
                    row.row_index,
                    company_id,
                    insider_id,
                    filing.accession_number,
                    row.transaction_date,
                    row.security_title,
                    row.transaction_code,
                    row.acquired_disposed,
                    row.shares,
                    row.price,
                    row.value,
                    row.shares_owned_after,
                    row.direct_ownership,
                    row.is_derivative,
                    owner.is_director,
                    owner.is_officer,
                    owner.is_ten_percent_owner,
                    owner.officer_title,
                    filing.planned_trade,
                    source,
                )
                for row in filing.transactions
            ],
        )

    if filing.form_type == "4/A" and filing.period_of_report is not None:
        connection.execute(
            """
            update transactions t set superseded = true
            from filings f
            where t.filing_id = f.id
              and f.id <> %(filing_id)s
              and f.company_id = %(company_id)s
              and f.insider_id = %(insider_id)s
              and f.period_of_report = %(period)s
              and f.filed_at <= %(filed_at)s
            """,
            {
                "filing_id": filing_id,
                "company_id": company_id,
                "insider_id": insider_id,
                "period": filing.period_of_report,
                "filed_at": filing.filed_at,
            },
        )
    try:
        store_notes(connection, company_id, filing)  # runs in a savepoint, so a failure undoes only the notes
    except (psycopg.DataError, psycopg.IntegrityError, psycopg.errors.ProgramLimitExceeded):
        log.warning("Notes of %s were not stored", filing.accession_number, exc_info=True)
    return str(company_id), len(filing.transactions)


# --------------------------------------------------------------------------- detection


def _load_purchases(
    connection: psycopg.Connection, cutoff: date, company_ids: list[str] | None
) -> tuple[list[Purchase], dict[str, str]]:
    rows = connection.execute(
        """
        select t.id::text, t.company_id::text, t.insider_id::text, i.name as insider_name,
               t.transaction_date, t.transaction_code, t.acquired_disposed, t.shares, t.price,
               t.value, t.is_derivative, t.is_director, t.is_officer, t.officer_title,
               t.planned_trade, t.superseded, t.source
        from transactions t
        join insiders i on i.id = t.insider_id
        where t.transaction_code = 'P' and t.acquired_disposed = 'A' and not t.is_derivative
          and not t.superseded and t.transaction_date >= %(cutoff)s
          and (%(all)s or t.company_id = any(%(ids)s::uuid[]))
        """,
        {"cutoff": cutoff, "all": company_ids is None, "ids": company_ids or []},
    ).fetchall()
    purchases = [
        Purchase(
            id=row["id"],
            company_id=row["company_id"],
            insider_id=row["insider_id"],
            insider_name=row["insider_name"],
            transaction_date=row["transaction_date"],
            transaction_code=row["transaction_code"],
            acquired_disposed=row["acquired_disposed"],
            shares=float(row["shares"]),
            price=float(row["price"]) if row["price"] is not None else None,
            value=float(row["value"]) if row["value"] is not None else None,
            is_derivative=row["is_derivative"],
            is_director=row["is_director"],
            is_officer=row["is_officer"],
            officer_title=row["officer_title"],
            planned_trade=row["planned_trade"],
            superseded=row["superseded"],
        )
        for row in rows
    ]
    return purchases, {row["id"]: row["source"] for row in rows}


def _create_alert(connection: psycopg.Connection, cluster_id: str, cluster: DetectedCluster, is_demo: bool) -> None:
    company = connection.execute("select ticker, name from companies where id = %s", (cluster.company_id,)).fetchone()
    subject = alerts.cluster_subject(company["ticker"], company["name"], cluster.insider_count, cluster.total_value)
    body = alerts.cluster_body(
        ticker=company["ticker"],
        company_name=company["name"],
        insider_count=cluster.insider_count,
        transaction_count=cluster.transaction_count,
        total_value=cluster.total_value,
        window_start=cluster.window_start.isoformat(),
        window_end=cluster.window_end.isoformat(),
    )
    connection.execute(
        """insert into alerts (cluster_id, channel, status, destination, subject, body, sent_at)
           values (%s, 'in-app', 'delivered', 'Dashboard', %s, %s, now())""",
        (cluster_id, subject, body),
    )
    # Demo clusters stay in the dashboard: never email an alert about made-up companies.
    if is_demo or not alerts.sns_configured():
        return
    delivery = alerts.publish(subject, body)
    connection.execute(
        """insert into alerts (cluster_id, channel, status, destination, subject, body, error, sent_at)
           values (%s, 'sns', %s, %s, %s, %s, %s, case when %s = 'sent' then now() end)""",
        (cluster_id, delivery.status, delivery.destination, subject, body, delivery.error, delivery.status),
    )


def run_detection(
    connection: psycopg.Connection, company_ids: list[str] | None = None, *, create_alerts: bool = True
) -> dict[str, int]:
    """Re-evaluate the rule and reconcile stored clusters.

    - A detected episode matching a stored cluster (same window key, or overlapping
      an active/dismissed one) updates it; otherwise it is new and alerts.
    - Dismissed clusters stay dismissed and never re-alert.
    - Active clusters that no longer meet the rule (e.g. after tightening it) expire.
    """
    rules = rule_settings(connection)
    alerts_enabled = get_settings_row(connection)["alerts_enabled"]
    cutoff = date.today() - timedelta(days=rules.lookback_days)
    purchases, sources = _load_purchases(connection, cutoff, company_ids)
    detected = detect_clusters(purchases, rules)

    if company_ids is None:
        scope = [row["id"] for row in connection.execute("select id::text from companies").fetchall()]
    else:
        scope = company_ids
    existing = connection.execute("select * from clusters where company_id = any(%s::uuid[])", (scope,)).fetchall()
    matched: set[str] = set()
    new_clusters = 0

    for cluster in detected:
        exact = next((row for row in existing if row["cluster_key"] == cluster.cluster_key), None)
        overlapping = next(
            (
                row
                for row in existing
                if str(row["company_id"]) == cluster.company_id
                and row["status"] in ("active", "dismissed")
                and str(row["id"]) not in matched
                and row["window_start"] <= cluster.window_end
                and cluster.window_start <= row["window_end"]
            ),
            None,
        )
        previous = exact or overlapping
        is_demo = any(sources.get(transaction_id) == "demo" for transaction_id in cluster.transaction_ids)
        should_alert = (
            create_alerts
            and alerts_enabled
            and (
                previous is None
                or previous["status"] == "expired"
                or (previous["status"] == "active" and cluster.insider_count > previous["insider_count"])
            )
        )
        values = {
            "company_id": cluster.company_id,
            "cluster_key": cluster.cluster_key,
            "window_start": cluster.window_start,
            "window_end": cluster.window_end,
            "insider_count": cluster.insider_count,
            "transaction_count": cluster.transaction_count,
            "total_value": cluster.total_value,
            "total_shares": cluster.total_shares,
            "score": cluster.score,
            "rule_version": cluster.rule_version,
            "is_demo": is_demo,
            "alert": should_alert,
        }
        if previous is not None:
            matched.add(str(previous["id"]))
            values["id"] = previous["id"]
            values["status"] = "dismissed" if previous["status"] == "dismissed" else "active"
            connection.execute(
                """
                update clusters set cluster_key = %(cluster_key)s, window_start = %(window_start)s,
                    window_end = %(window_end)s, insider_count = %(insider_count)s,
                    transaction_count = %(transaction_count)s, total_value = %(total_value)s,
                    total_shares = %(total_shares)s, score = %(score)s, status = %(status)s,
                    rule_version = %(rule_version)s, is_demo = %(is_demo)s, last_evaluated_at = now(),
                    alerted_at = case when %(alert)s then now() else alerted_at end
                where id = %(id)s
                """,
                values,
            )
            cluster_id = str(previous["id"])
        else:
            cluster_id = str(
                connection.execute(
                    """
                    insert into clusters (company_id, cluster_key, window_start, window_end, insider_count,
                        transaction_count, total_value, total_shares, score, rule_version, is_demo, alerted_at)
                    values (%(company_id)s, %(cluster_key)s, %(window_start)s, %(window_end)s,
                        %(insider_count)s, %(transaction_count)s, %(total_value)s, %(total_shares)s,
                        %(score)s, %(rule_version)s, %(is_demo)s, case when %(alert)s then now() end)
                    returning id
                    """,
                    values,
                ).fetchone()["id"]
            )
            new_clusters += 1

        connection.execute("delete from cluster_insiders where cluster_id = %s", (cluster_id,))
        connection.execute("delete from cluster_transactions where cluster_id = %s", (cluster_id,))
        with connection.cursor() as cursor:
            cursor.executemany(
                """insert into cluster_insiders (cluster_id, insider_id, name, officer_title, is_director,
                       is_officer, transaction_count, total_value)
                   values (%s, %s, %s, %s, %s, %s, %s, %s)""",
                [
                    (
                        cluster_id,
                        member.insider_id,
                        member.name,
                        member.officer_title,
                        member.is_director,
                        member.is_officer,
                        member.transaction_count,
                        round(member.total_value, 2),
                    )
                    for member in cluster.members
                ],
            )
            cursor.executemany(
                "insert into cluster_transactions (cluster_id, transaction_id) values (%s, %s)",
                [(cluster_id, transaction_id) for transaction_id in cluster.transaction_ids],
            )
        if should_alert:
            _create_alert(connection, cluster_id, cluster, is_demo)

    stale = [str(row["id"]) for row in existing if row["status"] == "active" and str(row["id"]) not in matched]
    if stale:
        connection.execute(
            "update clusters set status = 'expired', last_evaluated_at = now() where id = any(%s::uuid[])",
            (stale,),
        )
    return {"clustersDetected": len(detected), "newClusters": new_clusters}


# --------------------------------------------------------------------------- runs


@dataclass
class RunResult:
    run_id: str
    status: str = "running"
    days_scanned: int = 0
    filings_seen: int = 0
    filings_ingested: int = 0
    transactions_inserted: int = 0
    clusters_detected: int = 0
    errors: list[str] = field(default_factory=list)


def create_run(connection: psycopg.Connection, trigger: str) -> str:
    return str(
        connection.execute(
            "insert into ingestion_runs (trigger, status) values (%s, 'queued') returning id", (trigger,)
        ).fetchone()["id"]
    )


def _pending_entries(connection: psycopg.Connection, entries: list[IndexEntry]) -> list[IndexEntry]:
    accessions = [entry.accession_number for entry in entries]
    done = {
        row["accession_number"]
        for row in connection.execute(
            """
            select accession_number from filings where accession_number = any(%(a)s)
            union
            select accession_number from filing_errors where accession_number = any(%(a)s) and attempts >= %(max)s
            """,
            {"a": accessions, "max": MAX_PARSE_ATTEMPTS},
        ).fetchall()
    }
    return [entry for entry in entries if entry.accession_number not in done]


def ingest(
    connection: psycopg.Connection,
    client: EdgarClient,
    run_id: str,
    *,
    max_filings: int,
    backfill_days: int,
    today: date | None = None,
) -> RunResult:
    """Scan EDGAR daily indexes from `backfill_days` ago to today, resuming unfinished days.

    `connection` must be in autocommit mode: each filing commits on its own, so a
    timeout or crash keeps everything processed so far and the next run resumes.
    """
    today = today or date.today()
    result = RunResult(run_id=run_id)
    locked = connection.execute("select pg_try_advisory_lock(%s) as ok", (INGEST_LOCK_ID,)).fetchone()["ok"]
    if not locked:
        result.status = "skipped"
        result.errors.append("Another ingestion run is in progress")
        _finish_run(connection, result)
        return result

    try:
        connection.execute("update ingestion_runs set status = 'running' where id = %s", (run_id,))
        finished = {
            row["day"]
            for row in connection.execute(
                "select day from index_days where day >= %s and status in ('complete', 'no_index')",
                (today - timedelta(days=backfill_days),),
            ).fetchall()
        }
        budget = max_filings
        touched_companies: set[str] = set()

        for offset in range(backfill_days, -1, -1):
            day = today - timedelta(days=offset)
            if day in finished or budget <= 0:
                continue
            if day.weekday() >= 5:  # EDGAR publishes no daily index on weekends
                _mark_day(connection, day, "no_index", 0)
                continue
            try:
                text = client.get_text(daily_index_url(day))
            except EdgarError as exc:  # stop here, but still detect clusters in what was stored
                result.errors.append(f"Index for {day}: {exc}")
                break
            if text is None:
                # Today's and yesterday's index may not be published yet; an older weekday
                # without one is a federal holiday.
                if offset > 1:
                    _mark_day(connection, day, "no_index", 0)
                continue

            result.days_scanned += 1
            entries = parse_daily_index(text)
            pending = _pending_entries(connection, entries)
            result.filings_seen += len(pending)
            batch, budget = pending[:budget], budget - min(budget, len(pending))

            outage = False
            for entry in batch:
                try:
                    filing = fetch_filing(client, entry)
                    with connection.transaction():
                        company_id, inserted = persist_filing(connection, filing)
                    result.filings_ingested += 1
                    result.transactions_inserted += inserted
                    if any(row.transaction_code == "P" for row in filing.transactions) or filing.form_type == "4/A":
                        touched_companies.add(company_id)
                except EdgarUnavailable as exc:  # already retried; the next run resumes this day
                    result.errors.append(f"{entry.accession_number}: {exc}")
                    outage = True
                    break
                except (EdgarError, psycopg.DataError, psycopg.IntegrityError, ValueError) as exc:
                    result.errors.append(f"{entry.accession_number}: {exc}")
                    record_filing_error(connection, entry.accession_number, exc)

            complete = len(batch) == len(pending) and not outage
            _mark_day(connection, day, "complete" if complete else "partial", len(entries))
            if outage:
                break

        if touched_companies:
            with connection.transaction():
                detection = run_detection(connection, sorted(touched_companies))
            result.clusters_detected = detection["clustersDetected"]

        if not result.errors:
            result.status = "success"
        else:
            result.status = "partial" if result.filings_ingested else "failed"
    except Exception as exc:
        log.exception("Ingestion run %s failed", run_id)
        result.status = "failed"
        result.errors.append(str(exc)[:1000])
    finally:
        _finish_run(connection, result)
        connection.execute("select pg_advisory_unlock(%s)", (INGEST_LOCK_ID,))
    return result


def _mark_day(connection: psycopg.Connection, day: date, status: str, total: int) -> None:
    connection.execute(
        """
        insert into index_days (day, status, filings_total) values (%s, %s, %s)
        on conflict (day) do update set status = excluded.status,
            filings_total = excluded.filings_total, updated_at = now()
        """,
        (day, status, total),
    )


def _finish_run(connection: psycopg.Connection, result: RunResult) -> None:
    connection.execute(
        """
        update ingestion_runs set status = %s, finished_at = now(), days_scanned = %s,
            filings_seen = %s, filings_ingested = %s, transactions_inserted = %s,
            clusters_detected = %s, error_message = %s
        where id = %s
        """,
        (
            result.status,
            result.days_scanned,
            result.filings_seen,
            result.filings_ingested,
            result.transactions_inserted,
            result.clusters_detected,
            "\n".join(result.errors[:5]) or None,
            result.run_id,
        ),
    )
