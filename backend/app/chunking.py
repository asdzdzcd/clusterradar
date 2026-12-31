"""Split filing text into passages small enough to search, embed and cite."""

from __future__ import annotations

import re
from dataclasses import dataclass

MAX_CHARS = 2000  # about 500 tokens
OVERLAP_CHARS = 200  # repeated from the previous passage so a sentence cut in two stays findable
MAX_HEADING_CHARS = 120
MAX_8K_HEADING_CHARS = 250  # the official title of Item 5.02 is over 150 characters

ITEM_HEADING = re.compile(r"^item\s+\d{1,2}(?:[a-c]|\.\d{2})?\s*[.:\-\u2013\u2014]*\s*(?P<title>.*)$", re.IGNORECASE)
EIGHT_K_ITEM = re.compile(r"^item\s+\d{1,2}\.\d{2}\b", re.IGNORECASE)
PART_HEADING = re.compile(
    r"^part\s+(?:i{1,3}|iv)[\s.:\-\u2013\u2014]*(?:financial information|other information)?$", re.IGNORECASE
)
CONTENTS_ROW = re.compile(r"^item\s+\d{1,2}[a-c]?\b(?!\.\d).*\s\d{1,3}$", re.IGNORECASE)  # ends in a page number
EXHIBIT_HEADING = re.compile(r"^Exhibit EX-\S+$")  # written by documents.py


@dataclass(frozen=True)
class Chunk:
    index: int
    section: str
    content: str


def _heading_limit(line: str) -> int:
    return MAX_8K_HEADING_CHARS if EIGHT_K_ITEM.match(line) else MAX_HEADING_CHARS


def _is_heading(line: str) -> bool:
    if len(line) > _heading_limit(line):
        return False
    if EXHIBIT_HEADING.match(line):
        return True
    match = ITEM_HEADING.match(line)
    # "Item 1A. Risk Factors" is a heading; "Item 1 of this report" is a wrapped sentence.
    return match is not None and (not match["title"] or match["title"][0].isupper())


def _needs_title(line: str) -> bool:
    match = ITEM_HEADING.match(line)
    return match is not None and not match["title"]


def _sections(lines: list[str]) -> list[tuple[str, list[str]]]:
    """(heading, body lines). Headings with no body, such as a table of contents, are dropped."""
    sections: list[tuple[str, list[str]]] = [("", [])]
    for line in lines:
        heading, body = sections[-1]
        if _is_heading(line):
            sections.append(("" if CONTENTS_ROW.match(line) else line, []))
        elif PART_HEADING.match(line):
            sections.append(("", []))
        elif not body and _needs_title(heading) and len(line) <= _heading_limit(heading):
            sections[-1] = (f"{heading} {line}", [])
        else:
            body.append(line)
    return [(heading, body) for heading, body in sections if body]


def _split_line(line: str, limit: int) -> list[str]:
    """Break a line longer than `limit` at spaces (or mid-word when there are none)."""
    pieces = []
    while len(line) > limit:
        cut = line.rfind(" ", 1, limit + 1)
        cut = cut if cut > 0 else limit
        pieces.append(line[:cut].strip())
        line = line[cut:].strip()
    return [*pieces, line] if line else pieces


def _tail(text: str) -> str:
    """The last few whole words of a passage."""
    _, _, words = text[-OVERLAP_CHARS:].partition(" ")
    return words.replace("\n", " ").strip()


def _pack(lines: list[str]) -> list[str]:
    pieces = [piece for line in lines for piece in _split_line(line, MAX_CHARS - OVERLAP_CHARS - 1)]
    passages: list[str] = []
    current = ""
    for piece in pieces:
        joined = f"{current}\n{piece}" if current else piece
        if len(joined) <= MAX_CHARS:
            current = joined
            continue
        passages.append(current)
        overlap = _tail(current)
        current = f"{overlap}\n{piece}" if overlap else piece
    return [*passages, current] if current else passages


def chunk_text(text: str) -> list[Chunk]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    passages = [(section, passage) for section, body in _sections(lines) for passage in _pack(body)]
    return [Chunk(index, section, passage) for index, (section, passage) in enumerate(passages)]
