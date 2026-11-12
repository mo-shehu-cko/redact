"""Any file a case brings in, read as text segments for redaction. Nothing here writes a file.

`read(path)` returns a `Document`: its segments, each with where it came from (a sheet and cell, a PDF page, an email
part) and, for a spreadsheet cell, the text of the cells before it on the same row (usually the question it answers),
so a name asked for by its field is caught. Files it can't turn into text are listed in `skipped` with the reason,
never passed on as they are.

Readers: openpyxl for XLSX and XLSM, pypdf (BSD) for PDFs with a text layer, the standard library for email (.eml),
Word (.docx) and plain text (.txt, .md, .csv, .json, .log). Images, and PDFs with no text layer, are skipped:
redacting them needs OCR, which isn't built yet.
"""

from __future__ import annotations

import email
import re
import zipfile
from dataclasses import dataclass, field
from email import policy
from html import unescape
from pathlib import Path

TEXT_SUFFIXES = {".txt", ".md", ".csv", ".json", ".log", ".tsv"}
SHEET_SUFFIXES = {".xlsx", ".xlsm"}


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


def read(path: Path) -> Document:
    suffix = path.suffix.lower()
    try:
        if suffix in SHEET_SUFFIXES:
            return _sheet(path)
        if suffix == ".pdf":
            return _pdf(path)
        if suffix == ".eml":
            return _eml(path)
        if suffix == ".docx":
            return _docx(path)
        if suffix in TEXT_SUFFIXES:
            return Document(path.name, "text", [Segment("text", path.read_text(errors="replace"))])
    except Exception as exc:  # a broken file is a skip with its reason, never a crash in the middle of a case
        return Document(path.name, suffix.lstrip("."), skipped=f"couldn't be read ({type(exc).__name__})")
    return Document(path.name, suffix.lstrip(".") or "file", skipped="no text reader for this kind of file")


def _sheet(path: Path) -> Document:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    doc = Document(path.name, "spreadsheet")
    try:
        for ws in wb.worksheets:
            for row in ws.iter_rows():
                before: list[str] = []
                for cell in row:
                    v = cell.value
                    if v is None or hasattr(v, "year"):
                        continue
                    text = str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)
                    if not text.strip():
                        continue
                    coord = getattr(cell, "coordinate", None) or f"R{cell.row}C{cell.column}"
                    doc.segments.append(Segment(f"'{ws.title}'!{coord}", text, " ".join(before)[-300:]))
                    before.append(text)
    finally:
        wb.close()
    return doc


def _pdf(path: Path) -> Document:
    from pypdf import PdfReader

    reader = PdfReader(path)
    doc = Document(path.name, "pdf")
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


def _eml(path: Path) -> Document:
    msg = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    doc = Document(path.name, "email")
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


def _docx(path: Path) -> Document:
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    paragraphs = [unescape(re.sub(r"<[^>]+>", "", p)) for p in re.findall(r"<w:p[ >].*?</w:p>", xml, flags=re.S)]
    text = "\n".join(p for p in paragraphs if p.strip())
    return Document(path.name, "word", [Segment("text", text)] if text else [], "" if text else "no text")


def _html_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style).*?</\1>", "", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", html)
    return unescape(re.sub(r"<[^>]+>", "", html))
