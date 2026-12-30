"""The searchable text behind each cluster: Form 4 notes plus the company's 8-K, 10-Q and 10-K filings.

`sync` runs after every ingestion, under the same advisory lock and with the same EDGAR
client, because SEC's request limit covers everything we run, not each function separately.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, timedelta

import psycopg

from .chunking import chunk_text
from .db import INGEST_LOCK_ID
from .documents import DateRange, FilingRef, fetch_text, older_lists, parse_submissions, submissions_url
from .edgar import EdgarClient, EdgarError, EdgarUnavailable, ParsedFiling, extract_ownership_xml, parse_ownership_xml
from .embeddings import DIMENSIONS, Embedder, passage_text, vector_literal

__all__ = [
    "DIMENSIONS",
    "SyncResult",
    "backfill_notes",
    "document_ranges",
    "record_filing_error",
    "store_notes",
    "sync",
]

log = logging.getLogger(__name__)

DAYS_BEFORE_CLUSTER = 180
DAYS_AFTER_CLUSTER = 30
MAX_FETCH_ATTEMPTS = 3
PROBE_TEXT = "insider purchase"  # known-good text, to tell a bad passage from an outage
MAX_UNAVAILABLE = 3  # stop the run after this many failures on SEC's side
EMBED_BATCH = 32
RECHECK_HOURS = 20  # a company's filing list is read about once a day


@dataclass
class SyncResult:
    status: str = "success"
    documents: int = 0
    attempted: int = 0
    unavailable: int = 0
    chunks: int = 0
    embedded: int = 0
    errors: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- storing text


def store_text(
    connection: psycopg.Connection,
    *,
    company_id: str,
    accession_number: str,
    form_type: str,
    filed_at: date,
    source_url: str,
    text: str,
    default_section: str = "",
) -> int:
    """Store one document and its chunks together. Returns the chunks added: 0 if it is already stored."""
    chunks = chunk_text(text)
    if not chunks:
        return 0
    with connection.transaction():
        document = connection.execute(
            """
            insert into documents (company_id, accession_number, form_type, filed_at, source_url)
            values (%s, %s, %s, %s, %s)
            on conflict (accession_number) do nothing
            returning id
            """,
            (company_id, accession_number, form_type, filed_at, source_url),
        ).fetchone()
        if document is None:
            return 0
        with connection.cursor() as cursor:
            cursor.executemany(
                """insert into chunks (document_id, company_id, chunk_index, section, content)
                   values (%s, %s, %s, %s, %s)""",
                [(document["id"], company_id, c.index, c.section or default_section, c.content) for c in chunks],
            )
    return len(chunks)


def store_notes(connection: psycopg.Connection, company_id: str, filing: ParsedFiling) -> int:
    """Store a Form 4's footnotes and remarks, for purchases and amendments only."""
    is_purchase = any(row.transaction_code == "P" for row in filing.transactions)
    if not (is_purchase or filing.form_type == "4/A"):
        return 0
    remarks = [f"Remarks: {filing.remarks}"] if filing.remarks else []
    return store_text(
        connection,
        company_id=company_id,
        accession_number=filing.accession_number,
        form_type=filing.form_type,
        filed_at=filing.filed_at,
        source_url=filing.source_url,
        text="\n".join([*filing.footnotes, *remarks]),
        default_section=f"Form 4 notes, {filing.owner.name}",
    )


def record_filing_error(connection: psycopg.Connection, accession_number: str, error: Exception) -> None:
    connection.execute(
        """
        insert into filing_errors (accession_number, error) values (%s, %s)
        on conflict (accession_number) do update set error = excluded.error,
            attempts = filing_errors.attempts + 1, last_attempt_at = now()
        """,
        (accession_number, str(error)[:1000]),
    )


# --------------------------------------------------------------------------- choosing documents


def document_ranges(connection: psycopg.Connection, company_id: str) -> list[DateRange]:
    """The filing dates worth reading: around each active cluster of the company."""
    rows = connection.execute(
        "select window_start, window_end from clusters where company_id = %s and status = 'active' and not is_demo",
        (company_id,),
    ).fetchall()
    return [
        (
            row["window_start"] - timedelta(days=DAYS_BEFORE_CLUSTER),
            row["window_end"] + timedelta(days=DAYS_AFTER_CLUSTER),
        )
        for row in rows
    ]


def _companies_to_check(connection: psycopg.Connection) -> list[dict]:
    return connection.execute(
        """
        select id, cik from companies co
        where source = 'edgar'
          and exists (select 1 from clusters c
                      where c.company_id = co.id and c.status = 'active' and not c.is_demo
                        and (co.documents_checked_at is null
                             or co.documents_checked_at < now() - make_interval(hours => %s)
                             or co.documents_checked_at < c.first_detected_at))
        order by documents_tried_at nulls first
        """,
        (RECHECK_HOURS,),
    ).fetchall()


def _missing(connection: psycopg.Connection, refs: list[FilingRef]) -> list[FilingRef]:
    done = {
        row["accession_number"]
        for row in connection.execute(
            """
            select accession_number from documents where accession_number = any(%(a)s)
            union
            select accession_number from filing_errors where accession_number = any(%(a)s) and attempts >= %(max)s
            """,
            {"a": [ref.accession_number for ref in refs], "max": MAX_FETCH_ATTEMPTS},
        ).fetchall()
    }
    return [ref for ref in refs if ref.accession_number not in done]


# --------------------------------------------------------------------------- sync


@contextmanager
def _ingest_lock(connection: psycopg.Connection) -> Iterator[bool]:
    locked = connection.execute("select pg_try_advisory_lock(%s) as ok", (INGEST_LOCK_ID,)).fetchone()["ok"]
    try:
        yield locked
    finally:
        if locked:
            connection.execute("select pg_advisory_unlock(%s)", (INGEST_LOCK_ID,))


def _should_stop(result: SyncResult, deadline: float) -> bool:
    return result.unavailable >= MAX_UNAVAILABLE or time.monotonic() >= deadline


def _sync_company(
    connection: psycopg.Connection,
    client: EdgarClient,
    company: dict,
    result: SyncResult,
    max_documents: int,
    deadline: float,
) -> None:
    # A company that keeps failing goes to the back of the queue instead of blocking the others.
    connection.execute("update companies set documents_tried_at = now() where id = %s", (company["id"],))
    listing = client.get_text(submissions_url(company["cik"]))
    if listing is None:
        raise EdgarError(f"No filing list for CIK {company['cik']}")
    ranges = document_ranges(connection, company["id"])
    refs = parse_submissions(listing, company["cik"], ranges)
    for url in older_lists(listing, ranges):
        older = client.get_text(url)
        if older is None:
            raise EdgarError(f"Missing filing list {url}")
        refs += parse_submissions(older, company["cik"], ranges)
    complete = True
    for ref in _missing(connection, refs):
        if result.attempted >= max_documents or _should_stop(result, deadline):
            complete = False
            break
        result.attempted += 1
        try:
            result.chunks += store_text(
                connection,
                company_id=company["id"],
                accession_number=ref.accession_number,
                form_type=ref.form_type,
                filed_at=ref.filed_at,
                source_url=ref.source_url,
                text=fetch_text(client, ref),
            )
            result.documents += 1
        except EdgarUnavailable as exc:  # not the document's fault, so it keeps its attempts
            complete = False
            result.unavailable += 1
            result.errors.append(f"{ref.accession_number}: {exc}")
        except (psycopg.OperationalError, psycopg.InterfaceError):
            raise
        except Exception as exc:  # one bad document must not block every other company
            log.warning("Could not store %s", ref.accession_number, exc_info=True)
            complete = False
            result.errors.append(f"{ref.accession_number}: {exc}")
            record_filing_error(connection, ref.accession_number, exc)
    if complete:  # otherwise the next run carries on with this company
        connection.execute("update companies set documents_checked_at = now() where id = %s", (company["id"],))


def _embed_rows(
    embedder: Embedder, rows: list[dict], result: SyncResult, deadline: float
) -> list[tuple[dict, list[float]]]:
    """(row, vector) pairs. If the batch fails, try its rows one by one so a bad one does not block the rest."""
    texts = [passage_text(row["section"], row["content"]) for row in rows]
    try:
        return list(zip(rows, embedder.embed(texts), strict=True))
    except Exception:
        log.warning("Embedding a batch failed, trying its passages one by one", exc_info=True)
    embedder.embed([PROBE_TEXT])  # raises when the service is down, rather than one of the texts being bad
    done = []
    for row, text in zip(rows, texts, strict=True):
        if time.monotonic() >= deadline:
            break
        try:
            done.append((row, embedder.embed([text])[0]))
        except Exception as exc:
            result.errors.append(f"Embedding passage {row['id']}: {exc}")
    return done


def _embed_pending(connection: psycopg.Connection, embedder: Embedder, result: SyncResult, deadline: float) -> None:
    """Embed chunks that have no vector, or one from another model. Each batch commits on its own."""
    tried: list = []  # passages that failed in this run, so the loop moves past them
    while time.monotonic() < deadline:
        rows = connection.execute(
            """select id, section, content from chunks
               where (embedding is null or embedding_model is distinct from %s) and id <> all(%s::uuid[])
               limit %s""",
            (embedder.model, tried, EMBED_BATCH),
        ).fetchall()
        if not rows:
            return
        embedded = _embed_rows(embedder, rows, result, deadline)
        done = {row["id"] for row, _ in embedded}
        tried += [row["id"] for row in rows if row["id"] not in done]
        with connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "update chunks set embedding = %s::vector, embedding_model = %s where id = %s",
                [(vector_literal(vector), embedder.model, row["id"]) for row, vector in embedded],
            )
        result.embedded += len(embedded)


def sync(
    connection: psycopg.Connection,
    client: EdgarClient,
    embedder: Embedder | None,
    *,
    max_documents: int = 40,
    max_seconds: float = 300,
) -> SyncResult:
    """Fetch missing company filings for active clusters, then embed new text.

    `connection` must be in autocommit mode: each document commits on its own, so
    whatever is not finished in time is picked up by the next run.
    """
    deadline = time.monotonic() + max_seconds
    result = SyncResult()
    with _ingest_lock(connection) as locked:
        if not locked:
            result.status = "skipped"
            return result
        for company in _companies_to_check(connection):
            if _should_stop(result, deadline):
                break
            try:
                _sync_company(connection, client, company, result, max_documents, deadline)
            except EdgarError as exc:
                result.unavailable += isinstance(exc, EdgarUnavailable)
                result.errors.append(f"CIK {company['cik']}: {exc}")
        if embedder is not None:
            try:
                _embed_pending(connection, embedder, result, deadline)
            except psycopg.OperationalError:
                raise
            except Exception as exc:  # the text is stored and searchable; vectors are retried next run
                log.exception("Embedding failed")
                result.errors.append(f"Embedding: {exc}")
    if result.errors:
        result.status = "partial"
    return result


def backfill_notes(connection: psycopg.Connection, client: EdgarClient) -> SyncResult:
    """Fetch the notes of cluster filings that were stored before notes were kept. Run once."""
    result = SyncResult()
    with _ingest_lock(connection) as locked:
        if not locked:
            result.status = "skipped"
            return result
        rows = connection.execute(
            """
            select distinct f.accession_number, f.company_id, f.form_type, f.filed_at, f.source_url
            from cluster_transactions ct
            join transactions t on t.id = ct.transaction_id
            join filings f on f.id = t.filing_id
            where f.source = 'edgar' and f.source_url like '%%-index.htm'
              and not exists (select 1 from documents d where d.accession_number = f.accession_number)
            """
        ).fetchall()
        for row in rows:
            try:
                body = client.get_text(row["source_url"].removesuffix("-index.htm") + ".txt")
                if body is None:
                    raise EdgarError("Submission not found")
                filing = parse_ownership_xml(
                    extract_ownership_xml(body),
                    accession_number=row["accession_number"],
                    form_type=row["form_type"],
                    filed_at=row["filed_at"],
                    source_url=row["source_url"],
                )
                added = store_notes(connection, row["company_id"], filing)
                result.chunks += added
                result.documents += 1 if added else 0
            except EdgarUnavailable as exc:  # run the backfill again later
                result.errors.append(f"{row['accession_number']}: {exc}")
                break
            except EdgarError as exc:
                result.errors.append(f"{row['accession_number']}: {exc}")
    if result.errors:
        result.status = "partial"
    return result
