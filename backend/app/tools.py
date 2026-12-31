"""Read-only tools that give the agent evidence about one cluster.

The cluster is fixed when the tools are created. Claude never chooses a company, so instructions
hidden in a filing cannot point the tools at anything else.

Every result is a list of `search_result` blocks, which Claude can cite. All arithmetic happens in SQL.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date
from typing import Any

import psycopg

from .dashboard import cluster_detail
from .embeddings import Embedder
from .retrieval import search_filings

SearchResult = dict[str, Any]

BLOCK_CHARS = 500  # Claude cites whole blocks, so small ones give short quotes
SECTION_CHARS = 20_000
MAX_HISTORY = 60
MAX_LISTED = 40
SEARCH_LIMIT = 6
DATABASE_SOURCE = "clusterradar:database"


class ToolInputError(ValueError):
    """The input cannot be used. The message is written for Claude, so that it can try again."""


class ClusterNotFound(Exception):
    pass


def _split(text: str) -> list[str]:
    """Join lines into blocks of about BLOCK_CHARS. A longer line is cut at sentence ends."""
    pieces: list[str] = []
    for line in filter(None, (line.strip() for line in text.splitlines())):
        while len(line) > BLOCK_CHARS:
            cut = line.rfind(". ", 0, BLOCK_CHARS) + 1 or line.rfind(" ", 0, BLOCK_CHARS)
            cut = cut if cut > 0 else BLOCK_CHARS
            pieces.append(line[:cut].strip())
            line = line[cut:].strip()
        if line:
            pieces.append(line)
    blocks: list[str] = []
    for piece in pieces:
        if blocks and len(blocks[-1]) + len(piece) < BLOCK_CHARS:
            blocks[-1] = f"{blocks[-1]}\n{piece}"
        else:
            blocks.append(piece)
    return blocks


def _result(source: str, title: str, blocks: Iterable[str]) -> SearchResult:
    return {
        "type": "search_result",
        "source": source,
        "title": title,
        "content": [{"type": "text", "text": block} for block in blocks],
        "citations": {"enabled": True},
    }


def _money(value: Any) -> str:
    return "not reported" if value is None else f"${value:,.2f}"


def _trade(row: dict[str, Any]) -> str:
    verb = "acquired" if row["acquiredDisposed"] == "A" else "disposed of"
    planned = " Marked as a Rule 10b5-1 planned trade." if row["plannedTrade"] else ""
    return (
        f"{row['transactionDate']}: {row['insiderName']} ({row['officerTitle'] or 'no title given'}) {verb} "
        f"{row['shares']:,.0f} shares of {row['securityTitle']} at {_money(row['price'])} a share, "
        f"total {_money(row['value'])}. Transaction code {row['transactionCode']}.{planned}"
    )


def _by_filing(rows: Sequence[dict[str, Any]]) -> list[SearchResult]:
    """One citable result per Form 4, with one block per transaction."""
    filings: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        filings.setdefault(row["accessionNumber"], []).append(row)
    return [
        _result(
            trades[0]["sourceUrl"] or f"clusterradar:filing/{accession}",
            f"Form 4, {trades[0]['insiderName']}, trades on {trades[0]['transactionDate']}",
            [_trade(trade) for trade in trades],
        )
        for accession, trades in filings.items()
    ]


class ClusterTools:
    def __init__(self, connection: psycopg.Connection, cluster_id: str, embedder: Embedder | None = None) -> None:
        with connection.transaction():  # one state of the data for all of its queries
            cluster = cluster_detail(connection, cluster_id)
        if cluster is None:
            raise ClusterNotFound
        self._connection = connection
        self._embedder = embedder
        self._cluster = cluster
        self._company_id: str = cluster["companyId"]

    def get_cluster(self) -> list[SearchResult]:
        """The cluster's facts, its Form 4 trades, and a list of the filing text that can be searched."""
        cluster = self._cluster
        members = "; ".join(
            f"{member['name']} ({member['officerTitle'] or ('Director' if member['isDirector'] else 'owner')}): "
            f"{member['transactionCount']} purchases, {_money(member['totalValue'])}"
            for member in cluster["members"]
        )
        facts = [
            f"Company: {cluster['companyName']}, ticker {cluster['ticker'] or 'unknown'}, CIK {cluster['cik']}.",
            f"{cluster['insiderCount']} insiders made {cluster['transactionCount']} open-market purchases from "
            f"{cluster['windowStart']} to {cluster['windowEnd']}: {cluster['totalShares']:,.0f} shares for "
            f"{_money(cluster['totalValue'])} in total.",
            f"Totals by insider: {members}.",
        ]
        return [
            _result(DATABASE_SOURCE, "Cluster summary, calculated by ClusterRadar", facts),
            *_by_filing(cluster["transactions"]),
            _result(DATABASE_SOURCE, "Filing text available to search", [self._available_text()]),
        ]

    def _available_text(self) -> str:
        rows = self._connection.execute(
            """select form_type, filed_at from documents where company_id = %s
               order by filed_at desc, accession_number limit %s""",
            (self._company_id, MAX_LISTED),
        ).fetchall()
        if not rows:
            return "No filing text is stored for this company. Only the trades above are available."
        listed = ", ".join(f"{row['form_type']} filed {row['filed_at']}" for row in rows)
        more = " Older filings are not listed." if len(rows) == MAX_LISTED else ""
        return f"Stored filings, newest first: {listed}.{more}"

    def get_insider_history(self, insider_name: str) -> list[SearchResult]:
        """Totals of all stored trades in this company by one member of the cluster, and the newest trades."""
        members = {member["name"].casefold(): member for member in self._cluster["members"]}
        member = members.get(insider_name.strip().casefold())
        if member is None:
            names = ", ".join(member["name"] for member in self._cluster["members"])
            raise ToolInputError(f"insider_name must be one of: {names}")
        with self._connection.transaction():  # the totals and the trades must agree
            totals, rows = self._trades(member["insiderId"])
        summary = [
            f"Code {row['code']} ({'acquired' if row['direction'] == 'A' else 'disposed'}): {row['trades']} trades, "
            f"{row['shares']:,.0f} shares, {_money(row['value'])}, from {row['first']} to {row['last']}."
            + (
                f" The dollar total leaves out {row['unpriced']} trades with no reported value."
                if row["unpriced"]
                else ""
            )
            for row in totals
        ]
        count = sum(row["trades"] for row in totals)
        if count > len(rows):
            summary.append(f"Only the newest {len(rows)} of these {count} trades are listed. The totals cover all.")
        scope = "This covers only the filings ClusterRadar has collected, not the insider's full history."
        title = f"Totals of all stored trades by {member['name']}, calculated by ClusterRadar"
        return [_result(DATABASE_SOURCE, title, [*summary, scope]), *_by_filing(rows)]

    def _trades(self, insider_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Totals of all of one insider's trades, and the newest MAX_HISTORY trades."""
        params = (self._company_id, insider_id)
        totals = self._connection.execute(
            """select transaction_code as code, acquired_disposed as direction, count(*) as trades,
                      sum(shares) as shares, sum(value) as value,
                      count(*) filter (where value is null) as unpriced, min(transaction_date) as first,
                      max(transaction_date) as last
               from transactions where company_id = %s and insider_id = %s and not superseded
               group by 1, 2 order by 1, 2""",
            params,
        ).fetchall()
        rows = self._connection.execute(
            """select t.transaction_date as "transactionDate", i.name as "insiderName",
                      t.officer_title as "officerTitle", t.acquired_disposed as "acquiredDisposed",
                      t.shares, t.security_title as "securityTitle", t.price, t.value,
                      t.transaction_code as "transactionCode", t.planned_trade as "plannedTrade",
                      t.accession_number as "accessionNumber", nullif(f.source_url, '') as "sourceUrl"
               from transactions t join insiders i on i.id = t.insider_id join filings f on f.id = t.filing_id
               where t.company_id = %s and t.insider_id = %s and not t.superseded
               order by t.transaction_date desc, t.accession_number, t.row_index limit %s""",
            (*params, MAX_HISTORY),
        ).fetchall()
        return totals, rows

    def search_filings(
        self,
        query: str,
        form_types: list[str] | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> list[SearchResult]:
        """The passages of this company's filings that best match the query."""
        try:
            found = search_filings(
                self._connection,
                self._company_id,
                query,
                self._embedder,
                form_types=form_types,
                date_from=date_from,
                date_to=date_to,
                limit=SEARCH_LIMIT,
            )
        except ValueError as exc:
            raise ToolInputError(str(exc)) from exc
        return [
            _result(
                passage.source_url,
                f"{passage.form_type} filed {passage.filed_at} | {passage.section or 'No section'}",
                _split(passage.content),
            )
            for passage in found.passages
            if passage.content.strip()
        ]

    def read_section(self, source: str, section: str) -> list[SearchResult]:
        """The full text of one section of one filing, up to SECTION_CHARS."""
        rows = self._connection.execute(
            """select d.form_type, d.filed_at, k.section, k.content
               from chunks k join documents d on d.id = k.document_id
               where d.company_id = %s and d.source_url = %s order by k.chunk_index""",
            (self._company_id, source.strip()),
        ).fetchall()
        if not rows:
            raise ToolInputError("Unknown source. Copy the source of a search_filings result exactly.")
        wanted = section.strip().casefold()
        wanted = "" if wanted == "no section" else wanted
        chosen = [row for row in rows if row["section"].strip().casefold() == wanted]
        if not chosen:
            names = list(dict.fromkeys(row["section"] or "No section" for row in rows))[:MAX_LISTED]
            raise ToolInputError(f"Unknown section. This filing has: {'; '.join(names)}")
        text = "\n".join(row["content"] for row in chosen)
        blocks = _split(text[:SECTION_CHARS])
        if len(text) > SECTION_CHARS:
            blocks.append("[ClusterRadar cut the section here. Use search_filings to find text further on.]")
        first = chosen[0]
        title = f"{first['form_type']} filed {first['filed_at']} | {first['section'] or 'No section'}"
        return [_result(source.strip(), title, blocks)] if blocks else []
