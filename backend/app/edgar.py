"""SEC EDGAR access: the daily form index and Form 4 ownership documents.

The radar scans every Form 4 filed on a day (from the daily form index), not a
fixed ticker list: insider cluster buys mostly happen at small and mid-size
companies nobody thought to put on a watch list.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

import httpx
from defusedxml import DefusedXmlException, ElementTree

SEC_ARCHIVES = "https://www.sec.gov/Archives"
MIN_SECONDS_BETWEEN_REQUESTS = 0.125  # 8 requests/second, under SEC's 10/second limit
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class EdgarError(Exception):
    """A filing or index could not be fetched or understood."""


class EdgarUnavailable(EdgarError):
    """SEC is down, throttling or refusing us. The file itself may be fine, so ask again later."""


# --------------------------------------------------------------------------- HTTP


class EdgarClient:
    """Throttled HTTP client. SEC requires a User-Agent naming the app and a contact email."""

    def __init__(self, user_agent: str, transport: httpx.BaseTransport | None = None):
        if not user_agent or "@" not in user_agent:
            raise EdgarError(
                "SEC_USER_AGENT must name your app and a contact email, "
                'for example "ClusterRadar/1.0 (you@example.com)"'
            )
        self._client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
            timeout=httpx.Timeout(20.0),
            transport=transport,
            follow_redirects=True,
        )
        self._last_request = 0.0

    def close(self) -> None:
        self._client.close()

    def get_text(self, url: str) -> str | None:
        """Return the body, or None when the file does not exist. Retries throttling and server errors.

        sec.gov serves Archives from S3, so a missing file (a weekend's daily index, or
        today's before it is published) comes back as a 403 with an S3 AccessDenied body.
        Any other 403 means SEC refused the client, usually over the User-Agent.
        """
        for attempt in range(4):
            wait = MIN_SECONDS_BETWEEN_REQUESTS - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()
            try:
                response = self._client.get(url)
            except httpx.TransportError as exc:
                if attempt == 3:
                    raise EdgarUnavailable(f"Network error for {url}: {exc}") from exc
                time.sleep(2**attempt)
                continue
            except httpx.HTTPError as exc:  # corrupt compression or a redirect loop
                raise EdgarError(f"Unreadable response for {url}: {exc}") from exc
            if response.status_code == 404:
                return None
            if response.status_code == 403:
                if "<Code>AccessDenied</Code>" in response.text:
                    return None
                raise EdgarUnavailable(
                    f"SEC refused the request (403) for {url}. Check SEC_USER_AGENT: it must name the app "
                    "and give a real contact email, and requests must stay under 10 a second."
                )
            if response.status_code in RETRYABLE_STATUS and attempt < 3:
                time.sleep(2**attempt)
                continue
            if response.status_code in RETRYABLE_STATUS:
                raise EdgarUnavailable(f"SEC returned {response.status_code} for {url}")
            if response.status_code >= 400:
                raise EdgarError(f"SEC returned {response.status_code} for {url}")
            return response.text
        raise EdgarUnavailable(f"Gave up on {url}")


# --------------------------------------------------------------------------- daily index


@dataclass(frozen=True)
class IndexEntry:
    form_type: str
    cik: str
    filed_at: date
    accession_number: str
    path: str  # e.g. edgar/data/320193/0000320193-26-000123.txt


INDEX_LINE = re.compile(
    r"^(?P<form>\S+(?: \S+)*?)\s{2,}.*?\s(?P<cik>\d+)\s+(?P<date>\d{8})\s+(?P<path>edgar/\S+\.txt)\s*$"
)


def daily_index_url(day: date) -> str:
    quarter = (day.month - 1) // 3 + 1
    return f"{SEC_ARCHIVES}/edgar/daily-index/{day.year}/QTR{quarter}/form.{day:%Y%m%d}.idx"


def parse_daily_index(text: str, forms: frozenset[str] = frozenset({"4", "4/A"})) -> list[IndexEntry]:
    """Return one entry per Form 4 / 4/A accession.

    A Form 4 is listed twice in the index (under the issuer and under the
    reporting owner) with the same file name, so entries are de-duplicated.
    """
    seen: set[str] = set()
    entries: list[IndexEntry] = []
    for line in text.splitlines():
        match = INDEX_LINE.match(line)
        if not match or match["form"] not in forms:
            continue
        path = match["path"]
        accession = path.rsplit("/", 1)[-1].removesuffix(".txt")
        if accession in seen:
            continue
        seen.add(accession)
        raw_date = match["date"]
        entries.append(
            IndexEntry(
                form_type=match["form"],
                cik=match["cik"],
                filed_at=date(int(raw_date[:4]), int(raw_date[4:6]), int(raw_date[6:])),
                accession_number=accession,
                path=path,
            )
        )
    return entries


# --------------------------------------------------------------------------- Form 4 parsing


@dataclass(frozen=True)
class ParsedTransaction:
    row_index: int
    transaction_date: date
    security_title: str
    transaction_code: str
    acquired_disposed: str
    shares: Decimal
    price: Decimal | None
    value: Decimal | None
    shares_owned_after: Decimal | None
    direct_ownership: bool
    is_derivative: bool


@dataclass(frozen=True)
class ParsedOwner:
    cik: str
    name: str
    is_director: bool
    is_officer: bool
    is_ten_percent_owner: bool
    officer_title: str | None


@dataclass(frozen=True)
class ParsedFiling:
    accession_number: str
    form_type: str
    filed_at: date
    period_of_report: date | None
    issuer_cik: str
    issuer_name: str
    issuer_ticker: str
    owner: ParsedOwner
    planned_trade: bool
    source_url: str
    transactions: list[ParsedTransaction] = field(default_factory=list)
    footnotes: tuple[str, ...] = ()  # "F1: text", in filing order
    remarks: str = ""


def _strip_namespaces(element) -> None:
    for node in element.iter():
        if isinstance(node.tag, str) and "}" in node.tag:
            node.tag = node.tag.split("}", 1)[1]


def _text(node, path: str) -> str:
    """Text at `path`, reading through the <value> wrapper Form 4 uses for most fields."""
    if node is None:
        return ""
    found = node.find(path)
    if found is None:
        return ""
    value = found.find("value")
    target = value if value is not None else found
    return (target.text or "").strip()


def _prose(node) -> str:
    """All text inside a node, on one line."""
    return " ".join("".join(node.itertext()).split()) if node is not None else ""


def _footnotes(root) -> tuple[str, ...]:
    notes = ((note.get("id", ""), _prose(note)) for note in root.iterfind("footnotes/footnote"))
    return tuple(f"{note_id}: {text}" if note_id else text for note_id, text in notes if text)


def _decimal(raw: str) -> Decimal | None:
    cleaned = raw.replace(",", "").replace("$", "").strip()
    if not cleaned:
        return None
    try:
        number = Decimal(cleaned)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _bool(raw: str) -> bool:
    return raw.strip().lower() in {"1", "true", "y", "yes"}


def _date(raw: str) -> date | None:
    # Dates are YYYY-MM-DD, occasionally with a timezone suffix such as 2026-01-05-05:00.
    try:
        return date.fromisoformat(raw.strip()[:10])
    except ValueError:
        return None


def pad_cik(cik: str) -> str:
    digits = re.sub(r"\D", "", cik)
    if not digits:
        raise EdgarError(f"Invalid CIK {cik!r}")
    return digits.zfill(10)


def extract_ownership_xml(submission_text: str) -> str:
    """Pull the <ownershipDocument> XML out of a full EDGAR submission (.txt)."""
    for block in re.findall(r"<XML>(.*?)</XML>", submission_text, flags=re.DOTALL | re.IGNORECASE):
        if "ownershipDocument" in block:
            return block.strip()
    raise EdgarError("No ownershipDocument XML in the submission")


def parse_ownership_xml(
    xml: str, *, accession_number: str, form_type: str, filed_at: date, source_url: str
) -> ParsedFiling:
    try:
        root = ElementTree.fromstring(xml.encode("utf-8"))
    except (ElementTree.ParseError, DefusedXmlException) as exc:
        raise EdgarError(f"Malformed or unsafe ownership XML: {exc}") from exc
    _strip_namespaces(root)
    if root.tag != "ownershipDocument":
        raise EdgarError("Document is not an ownershipDocument")

    issuer = root.find("issuer")
    issuer_cik = _text(issuer, "issuerCik")
    if not issuer_cik:
        raise EdgarError("Filing has no issuer CIK")
    ticker = _text(issuer, "issuerTradingSymbol").upper()
    if ticker in {"NONE", "N/A", "NA", "-"}:
        ticker = ""

    # Joint filings list several owners (e.g. a fund and its general partner). They
    # report one economic purchase, so the first owner stands for the group: counting
    # each would inflate the distinct-insider count.
    owner_node = root.find("reportingOwner")
    owner_cik = _text(owner_node, "reportingOwnerId/rptOwnerCik")
    if not owner_cik:
        raise EdgarError("Filing has no reporting owner CIK")
    relationship = owner_node.find("reportingOwnerRelationship") if owner_node is not None else None
    owner = ParsedOwner(
        cik=pad_cik(owner_cik),
        name=_text(owner_node, "reportingOwnerId/rptOwnerName") or "Unknown reporting owner",
        is_director=_bool(_text(relationship, "isDirector")),
        is_officer=_bool(_text(relationship, "isOfficer")),
        is_ten_percent_owner=_bool(_text(relationship, "isTenPercentOwner")),
        officer_title=_text(relationship, "officerTitle") or None,
    )

    period = _date(_text(root, "periodOfReport"))
    fallback_date = period or filed_at
    transactions: list[ParsedTransaction] = []
    row_index = 0
    for table, row_tag, is_derivative in (
        ("nonDerivativeTable", "nonDerivativeTransaction", False),
        ("derivativeTable", "derivativeTransaction", True),
    ):
        table_node = root.find(table)
        if table_node is None:
            continue
        for row in table_node.findall(row_tag):
            row_index += 1
            code = _text(row, "transactionCoding/transactionCode").upper()
            acquired_disposed = _text(row, "transactionAmounts/transactionAcquiredDisposedCode").upper()
            if not code or acquired_disposed not in {"A", "D"}:
                continue
            shares = _decimal(_text(row, "transactionAmounts/transactionShares")) or Decimal(0)
            price = _decimal(_text(row, "transactionAmounts/transactionPricePerShare"))
            value = (shares * price).quantize(Decimal("0.01")) if price is not None else None
            ownership = _text(row, "ownershipNature/directOrIndirectOwnership").upper()
            transactions.append(
                ParsedTransaction(
                    row_index=row_index,
                    transaction_date=_date(_text(row, "transactionDate")) or fallback_date,
                    security_title=_text(row, "securityTitle") or "Common Stock",
                    transaction_code=code,
                    acquired_disposed=acquired_disposed,
                    shares=shares,
                    price=price,
                    value=value,
                    shares_owned_after=_decimal(_text(row, "postTransactionAmounts/sharesOwnedFollowingTransaction")),
                    direct_ownership=ownership != "I",
                    is_derivative=is_derivative,
                )
            )

    return ParsedFiling(
        accession_number=accession_number,
        form_type=form_type,
        filed_at=filed_at,
        period_of_report=period,
        issuer_cik=pad_cik(issuer_cik),
        issuer_name=_text(issuer, "issuerName") or "Unknown issuer",
        issuer_ticker=ticker,
        owner=owner,
        planned_trade=_bool(_text(root, "aff10b5One")),
        source_url=source_url,
        transactions=transactions,
        footnotes=_footnotes(root),
        remarks=_prose(root.find("remarks")),
    )


def filing_index_url(entry: IndexEntry) -> str:
    cik = int(entry.cik)
    return (
        f"{SEC_ARCHIVES}/edgar/data/{cik}/{entry.accession_number.replace('-', '')}/{entry.accession_number}-index.htm"
    )


def fetch_filing(client: EdgarClient, entry: IndexEntry) -> ParsedFiling:
    text = client.get_text(f"{SEC_ARCHIVES}/{entry.path}")
    if text is None:
        raise EdgarError(f"Submission {entry.accession_number} not found")
    return parse_ownership_xml(
        extract_ownership_xml(text),
        accession_number=entry.accession_number,
        form_type=entry.form_type,
        filed_at=entry.filed_at,
        source_url=filing_index_url(entry),
    )
