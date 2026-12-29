"""Company filings (8-K, 10-Q, 10-K): find them in EDGAR's filing list and turn them into plain text."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from typing import Protocol

from .edgar import SEC_ARCHIVES, EdgarError, pad_cik

COMPANY_FORMS = frozenset({"8-K", "10-Q", "10-K"})

DateRange = tuple[date, date]


class TextClient(Protocol):
    def get_text(self, url: str) -> str | None: ...


@dataclass(frozen=True)
class FilingRef:
    cik: str
    accession_number: str
    form_type: str
    filed_at: date
    primary_document: str

    @property
    def folder_url(self) -> str:
        return f"{SEC_ARCHIVES}/edgar/data/{int(self.cik)}/{self.accession_number.replace('-', '')}"

    @property
    def document_url(self) -> str:
        return f"{self.folder_url}/{self.primary_document}"

    @property
    def submission_url(self) -> str:
        return f"{self.folder_url}/{self.accession_number}.txt"

    @property
    def source_url(self) -> str:
        """The page a reader should open. An 8-K's text spans several files, so link to its index."""
        return f"{self.folder_url}/{self.accession_number}-index.htm" if self.form_type == "8-K" else self.document_url


# --------------------------------------------------------------------------- filing list


def submissions_url(cik: str) -> str:
    return f"https://data.sec.gov/submissions/CIK{pad_cik(cik)}.json"


def parse_submissions(text: str, cik: str, ranges: list[DateRange]) -> list[FilingRef]:
    """Company filings filed within any of `ranges` (inclusive), newest first as EDGAR lists them.

    Only the "recent" block is read. It holds at least a year of filings, which is more
    than the radar looks back.
    """
    try:
        recent = json.loads(text)["filings"]["recent"]
        rows = [
            FilingRef(cik, accession, form, date.fromisoformat(filed), document)
            for accession, form, filed, document in zip(
                recent["accessionNumber"],
                recent["form"],
                recent["filingDate"],
                recent["primaryDocument"],
                strict=True,
            )
            if form in COMPANY_FORMS
        ]
    except (ValueError, KeyError, TypeError) as exc:
        raise EdgarError(f"Unexpected filing list for CIK {cik}: {exc!r}") from exc
    return [
        row
        for row in rows
        if (row.primary_document or row.form_type == "8-K")
        and any(start <= row.filed_at <= end for start, end in ranges)
    ]


# --------------------------------------------------------------------------- HTML to text

BLOCK_TAGS = frozenset(
    "address article aside blockquote br center dd div dl dt footer h1 h2 h3 h4 h5 h6 header hr li main ol p pre "
    "section table tbody tfoot thead title tr ul".split()
)
CELL_TAGS = frozenset({"td", "th"})
HIDDEN_TAGS = frozenset({"script", "style", "title", "ix:header"})  # ix:header holds hidden XBRL data
LOOKS_LIKE_HTML = re.compile(r"<(?:html|body|div|p|table|font)\b", re.IGNORECASE)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in HIDDEN_TAGS:
            self._hidden += 1
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")
        elif tag in CELL_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in HIDDEN_TAGS:
            self._hidden = max(0, self._hidden - 1)
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(re.sub(r"\s+", " ", data))


def _clean_lines(text: str) -> str:
    # PostgreSQL text cannot hold NUL characters, and zero-width spaces break word search.
    text = text.replace("\x00", "").replace("\u200b", "")
    lines = (re.sub(r"\s+", " ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def html_to_text(html: str) -> str:
    """One line per paragraph or table row. Plain-text documents keep their own lines."""
    if not LOOKS_LIKE_HTML.search(html):
        return _clean_lines(html)
    extractor = _TextExtractor()
    extractor.feed(html)
    extractor.close()
    return _clean_lines("".join(extractor.parts))


# --------------------------------------------------------------------------- fetching

DOCUMENT = re.compile(r"<DOCUMENT>\s*<TYPE>([^\s<]+).*?<TEXT>(.*?)</TEXT>", re.DOTALL | re.IGNORECASE)


def submission_documents(submission: str) -> list[tuple[str, str]]:
    """(type, body) of each document in a full EDGAR submission (.txt)."""
    return [(match[1].upper(), match[2]) for match in DOCUMENT.finditer(submission)]


def _eight_k_text(submission: str) -> str:
    """The 8-K and its EX-99 exhibits. The 8-K itself often says little more than "see Exhibit 99.1"."""
    sections = []
    for kind, body in submission_documents(submission):
        if body.lstrip().upper().startswith("<PDF>"):
            continue
        if kind == "8-K":
            sections.append(html_to_text(body))
        elif kind.startswith("EX-99"):
            sections.append(f"Exhibit {kind}\n{html_to_text(body)}")
    return "\n".join(section for section in sections if section)


def fetch_text(client: TextClient, ref: FilingRef) -> str:
    is_eight_k = ref.form_type == "8-K"
    raw = client.get_text(ref.submission_url if is_eight_k else ref.document_url)
    if raw is None:
        raise EdgarError(f"{ref.form_type} {ref.accession_number} not found")
    text = _eight_k_text(raw) if is_eight_k else html_to_text(raw)
    if not text:
        raise EdgarError(f"{ref.form_type} {ref.accession_number} has no readable text")
    return text
