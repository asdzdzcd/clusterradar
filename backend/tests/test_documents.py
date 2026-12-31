"""Filing text: footnotes, EDGAR's filing list, HTML to text, and chunking. No database or network."""

import json
from datetime import date

import pytest

from app.chunking import MAX_CHARS, chunk_text
from app.documents import FilingRef, fetch_text, html_to_text, parse_submissions, submission_documents
from app.edgar import EdgarError, parse_ownership_xml

from .conftest import form4_xml

CIK = "0000320193"


def parse(xml: str):
    return parse_ownership_xml(
        xml, accession_number="A-1", form_type="4", filed_at=date(2026, 1, 7), source_url="https://sec.example/a"
    )


def submissions(rows: list[tuple[str, str, str, str]]) -> str:
    """rows: (accession, form, filing date, primary document)"""
    accession, form, filed, document = zip(*rows, strict=True)
    recent = {"accessionNumber": accession, "form": form, "filingDate": filed, "primaryDocument": document}
    return json.dumps({"filings": {"recent": recent, "files": []}})


# --------------------------------------------------------------------------- Form 4 notes


def test_footnotes_and_remarks_are_kept():
    notes = (
        '<footnotes><footnote id="F1">Bought in  several trades\n at $10.01 to $10.09.</footnote>'
        '<footnote id="F2"> </footnote></footnotes><remarks>Held by a family trust.</remarks>'
    )
    filing = parse(form4_xml().replace("</ownershipDocument>", notes + "</ownershipDocument>"))
    assert filing.footnotes == ("F1: Bought in several trades at $10.01 to $10.09.",)
    assert filing.remarks == "Held by a family trust."


def test_filing_without_notes_has_empty_notes():
    filing = parse(form4_xml())
    assert filing.footnotes == () and filing.remarks == ""


# --------------------------------------------------------------------------- filing list


def test_filing_list_is_filtered_by_form_and_date_range():
    text = submissions(
        [
            ("0000320193-26-000004", "8-K", "2026-03-10", "b.htm"),
            ("0000320193-26-000003", "4", "2026-03-09", "form4.xml"),
            ("0000320193-26-000006", "8-K/A", "2026-03-01", "c.htm"),
            ("0000320193-26-000002", "10-Q", "2026-02-01", "a.htm"),
            ("0000320193-25-000001", "10-K", "2025-01-01", "old.htm"),
            ("0000320193-26-000005", "8-K", "2026-06-01", "late.htm"),
        ]
    )
    refs = parse_submissions(text, CIK, [(date(2026, 1, 1), date(2026, 3, 10))])
    assert [(ref.form_type, ref.filed_at) for ref in refs] == [
        ("8-K", date(2026, 3, 10)),
        ("8-K/A", date(2026, 3, 1)),
        ("10-Q", date(2026, 2, 1)),
    ]
    assert refs[2].document_url == "https://www.sec.gov/Archives/edgar/data/320193/000032019326000002/a.htm"


@pytest.mark.parametrize("text", ["not json", "[]", '{"filings": {}}', '{"filings": {"recent": {"form": ["8-K"]}}}'])
def test_unexpected_filing_list_is_a_clear_error(text):
    with pytest.raises(EdgarError):
        parse_submissions(text, CIK, [(date(2026, 1, 1), date(2026, 3, 10))])


# --------------------------------------------------------------------------- text extraction


def test_html_becomes_readable_lines_without_hidden_data():
    html = """<html><head><title>x</title><style>p{color:red}</style></head><body>
      <div style="display:none"><ix:header><ix:hidden>secret-xbrl</ix:hidden></ix:header></div>
      <p>Item 1A.&nbsp;Risk <b>Factors</b></p><p>Sales &amp; costs<br>rose.</p>
      <table><tr><td>Revenue</td><td>$</td><td>10</td></tr><tr><td>Costs</td><td></td><td>4</td></tr></table>
      <script>alert(1)</script></body></html>"""
    assert html_to_text(html).splitlines() == [
        "Item 1A. Risk Factors",
        "Sales & costs",
        "rose.",
        "Revenue $ 10",
        "Costs 4",
    ]


EIGHT_K = """<SEC-DOCUMENT>
<DOCUMENT>
<TYPE>8-K
<TEXT>
<html><p>Item 2.02 Results of Operations</p><p>See Exhibit 99.1.</p></html>
</TEXT>
</DOCUMENT>
<DOCUMENT>
<TYPE>EX-99.1
<TEXT>
<html><p>Revenue fell 12% in the quarter.</p></html>
</TEXT>
</DOCUMENT>
<DOCUMENT>
<TYPE>GRAPHIC
<TEXT>
begin 644 logo.jpg
</TEXT>
</DOCUMENT>
</SEC-DOCUMENT>"""


def test_8k_text_includes_press_release_exhibits_but_not_images():
    assert [kind for kind, _ in submission_documents(EIGHT_K)] == ["8-K", "EX-99.1", "GRAPHIC"]

    class Client:
        def get_text(self, url: str) -> str:
            assert url.endswith("/000032019326000004/0000320193-26-000004.txt")
            return EIGHT_K

    text = fetch_text(Client(), FilingRef(CIK, "0000320193-26-000004", "8-K", date(2026, 3, 10), "b.htm"))
    assert "Exhibit EX-99.1" in text and "Revenue fell 12%" in text and "logo.jpg" not in text


def test_missing_or_empty_document_is_an_error():
    class Client:
        def __init__(self, body):
            self.body = body

        def get_text(self, url: str):
            return self.body

    ref = FilingRef(CIK, "0000320193-26-000002", "10-Q", date(2026, 2, 1), "a.htm")
    for body in (None, "<html></html>"):
        with pytest.raises(EdgarError):
            fetch_text(Client(body), ref)


# --------------------------------------------------------------------------- chunking


def test_chunks_keep_their_section_and_drop_the_table_of_contents():
    text = "\n".join(
        [
            "ACME INC",
            "Item 1. Business 3",
            "Item 1A. Risk Factors 9",
            "Item 1. Business",
            "We make anvils.",
            "Item 1A. Risk Factors",
            "Demand may fall, as described in",
            "Item 1 of this report and in other places that go on for long enough that nobody could mistake "
            "this wrapped sentence for a section heading in the document.",
        ]
    )
    chunks = chunk_text(text)
    assert [chunk.section for chunk in chunks] == ["", "Item 1. Business", "Item 1A. Risk Factors"]
    assert chunks[1].content == "We make anvils."
    assert [chunk.index for chunk in chunks] == [0, 1, 2]


def test_heading_split_over_two_lines_is_joined():
    chunks = chunk_text("Item 2.02\nResults of Operations and Financial Condition\nRevenue fell.")
    assert [(chunk.section, chunk.content) for chunk in chunks] == [
        ("Item 2.02 Results of Operations and Financial Condition", "Revenue fell.")
    ]


def test_long_text_is_split_with_overlap_and_nothing_is_lost():
    words = [f"word{n}" for n in range(3000)]
    lines = [" ".join(words[start : start + 40]) for start in range(0, 2000, 40)] + [" ".join(words[2000:])]
    chunks = chunk_text("\n".join(lines))
    assert len(chunks) > 5
    assert all(0 < len(chunk.content) <= MAX_CHARS for chunk in chunks)
    seen = " ".join(chunk.content for chunk in chunks).split()
    assert set(seen) == set(words)
    for before, after in zip(chunks, chunks[1:], strict=False):
        assert after.content.split()[0] in before.content.split()
    assert chunk_text("\n".join(lines)) == chunks


def test_blank_text_has_no_chunks():
    assert chunk_text(" \n\n ") == []


def test_long_official_8k_titles_are_headings():
    title = (
        "Item 5.02 Departure of Directors or Certain Officers; Election of Directors; Appointment of Certain "
        "Officers; Compensatory Arrangements of Certain Officers."
    )
    chunks = chunk_text(f"Item 2.02 Results of Operations\nRevenue fell.\n{title}\nThe CFO resigned.")
    assert [chunk.section for chunk in chunks] == ["Item 2.02 Results of Operations", title]


@pytest.mark.parametrize("last_row", ["Item 16. Form 10-K Summary 105", "Item 16. Form 10-K Summary\nPART I"])
def test_text_after_the_table_of_contents_is_not_labelled_with_its_last_row(last_row):
    chunks = chunk_text(
        f"Item 1. Business 3\n{last_row}\nForward-looking statements.\nItem 1. Business\nWe make anvils."
    )
    assert [chunk.section for chunk in chunks] == ["", "Item 1. Business"]


def test_a_sentence_starting_with_part_is_kept():
    chunks = chunk_text("Item 1. Business\nPart II of this report has more.\nPART II - OTHER INFORMATION\nNotes.")
    assert [(chunk.section, chunk.content) for chunk in chunks] == [
        ("Item 1. Business", "Part II of this report has more."),
        ("", "Notes."),
    ]
