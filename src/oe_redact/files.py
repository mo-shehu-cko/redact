"""Any file a case brings in, read as text segments for redaction. Nothing here writes a file.

`read(path)`, or `read_bytes(name, data)` for a file held in memory, returns a `Document`: its segments, each with
where it came from (a sheet and cell, a PDF page, an email part) and, for a spreadsheet cell, the text of the cells
before it on the same row (usually the question it answers), so a name asked for by its field is caught. Files it
can't turn into text are listed in `skipped` with the reason, never passed on as they are.

Readers: openpyxl for XLSX and XLSM, pypdf (BSD) for PDFs with a text layer, the standard library for email (.eml),
Word (.docx) and plain text (.txt, .md, .csv, .json, .log). Images, and PDFs with no text layer, are skipped:
redacting them needs OCR, which isn't built yet.
"""

from __future__ import annotations

import email
import io
import logging
import re
import warnings
import zipfile
from dataclasses import dataclass, field
from email import policy
from html import unescape
from pathlib import Path

TEXT_SUFFIXES = {".txt", ".md", ".csv", ".json", ".log", ".tsv"}
SHEET_SUFFIXES = {".xlsx", ".xlsm"}

# openpyxl warns when a date-formatted cell holds a number too large for a date; _sheet reads that number instead
warnings.filterwarnings("ignore", message=r"Cell \S+ is marked as a date but the serial value", module="openpyxl")


class _QuietRepairs(logging.Filter):
    """Drops pypdf's note that it skipped a cross-reference pointing at the wrong place: pypdf repairs it and the text
    still comes out. Every other pypdf message reaches the app's logs as before."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not str(record.msg).startswith("Ignoring wrong pointing object")


logging.getLogger("pypdf._reader").addFilter(_QuietRepairs())


@dataclass(frozen=True)
class Segment:
    location: str
    text: str
    label: str = ""  # the row's question or the email header name; read for cues, redacted along with the text


@dataclass
class Document:
    name: str
    kind: str
    segments: list[Segment] = field(default_factory=list)
    skipped: str = ""  # why this file produced no text, when it didn't
    numbers_from_dates: list[int] = field(default_factory=list)  # segments read as a number, not "#VALUE!"


def read(path: Path) -> Document:
    suffix = path.suffix.lower()
    if suffix not in SHEET_SUFFIXES | TEXT_SUFFIXES | {".pdf", ".eml", ".docx"}:
        # skipped before it's opened, so a large image or video is never read into memory
        return Document(path.name, suffix.lstrip(".") or "file", skipped="no text reader for this kind of file")
    try:
        data = path.read_bytes()
    except Exception as exc:  # a file that can't be opened is a skip with its reason, never a crash mid-case
        return Document(path.name, suffix.lstrip("."), skipped=f"couldn't be read ({type(exc).__name__})")
    return read_bytes(path.name, data)


def read_bytes(name: str, data: bytes) -> Document:
    """The same as `read`, for a file held in memory (an upload): nothing is written to disk. `name` picks the reader
    by its suffix and names the document."""
    suffix = Path(name).suffix.lower()
    try:
        if suffix in SHEET_SUFFIXES:
            return _sheet(name, data)
        if suffix == ".pdf":
            return _pdf(name, data)
        if suffix == ".eml":
            return _eml(name, data)
        if suffix == ".docx":
            return _docx(name, data)
        if suffix in TEXT_SUFFIXES:
            return Document(name, "text", [Segment("text", _text(data))])
    except Exception as exc:  # a broken file is a skip with its reason, never a crash in the middle of a case
        return Document(name, suffix.lstrip("."), skipped=f"couldn't be read ({type(exc).__name__})")
    return Document(name, suffix.lstrip(".") or "file", skipped="no text reader for this kind of file")


def _text(data: bytes) -> str:
    """Bytes as UTF-8 text, with a bad byte replaced and every line ending made "\n", as `Path.read_text` gives on a
    Mac."""
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def _sheet_cells(data: bytes, dates: bool) -> list[tuple[str, list[tuple[str, object, str]]]]:
    """(sheet title, [(coordinate, value, data type)]) per row, in order. With `dates` off, openpyxl leaves every
    date-formatted number as the number."""
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    if not dates:
        wb._date_formats = set()
    rows = []
    try:
        for ws in wb.worksheets:
            for row in ws.iter_rows():
                cells = []
                for cell in row:
                    if cell.value is None:
                        continue
                    coord = getattr(cell, "coordinate", None) or f"R{cell.row}C{cell.column}"
                    cells.append((coord, cell.value, getattr(cell, "data_type", "")))
                rows.append((ws.title, cells))
    finally:
        wb.close()
    return rows


def _sheet(name: str, data: bytes) -> Document:
    rows = _sheet_cells(data, dates=True)
    # openpyxl turns a date-formatted number too large for a date into the error "#VALUE!". Such a number is often a
    # phone or account number, so it's read again without dates and kept as the number. A cell that holds the error
    # itself stays "#VALUE!".
    raw = {}
    if any(v == "#VALUE!" and t == "e" for _, cells in rows for _, v, t in cells):
        raw = {(title, c): v for title, cells in _sheet_cells(data, dates=False) for c, v, _ in cells}
    doc = Document(name, "spreadsheet")
    for title, cells in rows:
        before: list[str] = []
        for coord, v, t in cells:
            if v == "#VALUE!" and t == "e" and isinstance(raw.get((title, coord)), (int, float)):
                v = raw[(title, coord)]
                doc.numbers_from_dates.append(len(doc.segments))
            if hasattr(v, "year"):
                continue
            text = str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)
            if not text.strip():
                continue
            doc.segments.append(Segment(f"'{title}'!{coord}", text, " ".join(before)[-300:]))
            before.append(text)
    return doc


def _pdf(name: str, data: bytes) -> Document:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    doc = Document(name, "pdf")
    if reader.metadata:
        meta = " ".join(str(v) for v in reader.metadata.values() if isinstance(v, str))
        if meta.strip():
            doc.segments.append(Segment("metadata", meta))
    for n, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        if text.strip():
            doc.segments.append(Segment(f"p. {n}", text))
    if not any(s.location.startswith("p.") for s in doc.segments):
        doc.segments, doc.skipped = [], "no text layer (a scan or images); needs OCR"
    return doc


def _eml(name: str, data: bytes) -> Document:
    msg = email.message_from_bytes(data, policy=policy.default)
    doc = Document(name, "email")
    for header in ("From", "To", "Cc", "Bcc", "Reply-To", "Date", "Subject"):
        for value in msg.get_all(header) or []:
            doc.segments.append(Segment(f"header {header}", f"{header}: {value}", header))
    for n, part in enumerate(msg.walk(), start=1):
        ctype = part.get_content_type()
        if part.is_multipart() or part.get_content_disposition() == "attachment":
            continue
        if ctype in ("text/plain", "text/html"):
            body = part.get_content()
            if ctype == "text/html":
                body = _html_text(body)
            if body.strip():
                doc.segments.append(Segment(f"body {n}", body))
    return doc


def _docx(name: str, data: bytes) -> Document:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    paragraphs = [unescape(re.sub(r"<[^>]+>", "", p)) for p in re.findall(r"<w:p[ >].*?</w:p>", xml, flags=re.S)]
    text = "\n".join(p for p in paragraphs if p.strip())
    return Document(name, "word", [Segment("text", text)] if text else [], "" if text else "no text")


def _html_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style).*?</\1>", "", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", html)
    return unescape(re.sub(r"<[^>]+>", "", html))
