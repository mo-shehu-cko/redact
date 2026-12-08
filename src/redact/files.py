"""Any file a case brings in, read as text segments for redaction. Nothing here writes a file.

`read(path)`, or `read_bytes(name, data)` for a file held in memory, returns a `Document`: its segments, each with
where it came from (a sheet and cell, a PDF page, an email part) and, for a spreadsheet cell, the text of the cells
before it on the same row (usually the question it answers), so a name asked for by its field is caught. Files it
can't turn into text are listed in `skipped` with the reason, never passed on as they are.

Readers: openpyxl for XLSX and XLSM, pdfium (pypdfium2) for a PDF's text and pypdf for its metadata, Tesseract OCR
for images and scanned PDF pages, the standard library for email (.eml), Word (.docx), plain text (.txt, .md, .csv,
.json, .log), and zip archives, whose files are read with these same readers.
"""

from __future__ import annotations

import email
import io
import logging
import os
import posixpath
import re
import shutil
import stat
import subprocess
import time
import warnings
import zipfile
from dataclasses import dataclass, field
from email import policy
from html import unescape
from pathlib import Path

TEXT_SUFFIXES = {".txt", ".md", ".csv", ".json", ".log", ".tsv"}
TEXT_SNIFF_MAX_BYTES = 1_000_000  # a file with no extension is read as text up to this size, if it's plain text
SHEET_SUFFIXES = {".xlsx", ".xlsm"}
ZIP_SUFFIXES = {".zip"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif", ".webp"}
# OCR: Tesseract 5.5 with the tessdata_fast data for these languages, so the Mac tools and PACT read a scan alike
OCR_LANGUAGES = "eng+fra+spa+por+deu"
OCR_MAX_IMAGE_BYTES = 50_000_000
OCR_MAX_PAGES = 100  # scanned pages read from one PDF
OCR_DPI = 300
OCR_SECONDS = 120  # for one image or page
OCR_DOC_SECONDS = (
    600  # for all the OCR in one file (a PDF's scans, or every image in a zip); past it, nothing more is read
)
OCR_MAX_MEMORY = 3_000_000_000  # Tesseract's address space, where the system enforces it (Linux; macOS ignores it)
OCR_MAX_PIXELS = 50_000_000  # a larger page is drawn smaller; a larger image isn't read
# the largest file read, on disk, uploaded, or inside a zip: an Excel file, a zip itself, and any other file
SHEET_MAX_BYTES = 50_000_000
ZIP_MAX_BYTES = 300_000_000
FILE_MAX_BYTES = 100_000_000
# limits for a zip, so a crafted one can't fill memory: entries listed, files read, size of all it unpacks to, and
# zips inside zips. The entry count is read from the zip's last record before its list is.
ZIP_MAX_ENTRIES = 5_000
ZIP_MAX_FILES = 500
ZIP_MAX_TOTAL_BYTES = 300_000_000
ZIP_MAX_DEPTH = 2
# an Excel or Word file is a zip of XML: the most its parts may unpack to, so a small file can't fill memory
OFFICE_MAX_UNPACKED_BYTES = 100_000_000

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
    dates_as_text: list[int] = field(default_factory=list)  # date cells, written in their own format (8 Dec 2026)
    # segments from a sheet the workbook hides; they're read and redacted like any other, this only says where they are
    hidden_sheet: list[int] = field(default_factory=list)
    skipped_parts: list[tuple[str, str]] = field(default_factory=list)  # (file in a zip, why it gave no text)


def read(path: Path) -> Document:
    suffix = path.suffix.lower()
    try:
        mode = path.stat().st_mode
    except OSError as exc:
        return Document(path.name, suffix.lstrip("."), skipped=f"couldn't be read ({type(exc).__name__})")
    if not stat.S_ISREG(mode):  # a FIFO, a device, or a folder blocks or fails on open, whatever its name
        return Document(path.name, suffix.lstrip(".") or "file", skipped="not a regular file")
    known = SHEET_SUFFIXES | TEXT_SUFFIXES | ZIP_SUFFIXES | IMAGE_SUFFIXES | {".pdf", ".eml", ".docx"}
    # a file with no extension is opened only when it's small, to see whether it's plain text
    sniff = not suffix and path.stat().st_size <= TEXT_SNIFF_MAX_BYTES
    if suffix not in known and not sniff:
        # skipped before it's opened, so a large image or video is never read into memory
        return Document(path.name, suffix.lstrip(".") or "file", skipped="no text reader for this kind of file")
    too_large = _too_large(path.name, path.stat().st_size)
    if too_large:  # skipped before it's opened
        return Document(path.name, suffix.lstrip(".") or "file", skipped=too_large)
    try:
        data = path.read_bytes()
    except Exception as exc:  # a file that can't be opened is a skip with its reason, never a crash mid-case
        return Document(path.name, suffix.lstrip("."), skipped=f"couldn't be read ({type(exc).__name__})")
    return read_bytes(path.name, data)


class _ZipBudget:
    """What one zip may still open, shared by every zip inside it, so nesting can't multiply the limits."""

    def __init__(self):
        self.files = ZIP_MAX_FILES
        self.bytes = ZIP_MAX_TOTAL_BYTES
        self.ocr_until = time.monotonic() + OCR_DOC_SECONDS  # one OCR deadline for the file and everything in it

    def ocr_left(self) -> float:
        return self.ocr_until - time.monotonic()


def read_bytes(name: str, data: bytes, _depth: int = 0, _budget: _ZipBudget | None = None) -> Document:
    """The same as `read`, for a file held in memory (an upload): nothing is written to disk. `name` picks the reader
    by its suffix and names the document."""
    suffix = Path(name).suffix.lower()
    too_large = _too_large(name, len(data))
    if too_large:
        return Document(name, suffix.lstrip(".") or "file", skipped=too_large)
    _budget = _budget or _ZipBudget()
    if suffix in SHEET_SUFFIXES or suffix == ".docx":
        too_large = _office_too_large(data, _budget)
        if too_large:
            return Document(name, suffix.lstrip("."), skipped=too_large)
    try:
        if suffix in SHEET_SUFFIXES:
            return _sheet(name, data)
        if suffix == ".pdf":
            return _pdf(name, data, _budget)
        if suffix == ".eml":
            return _eml(name, data)
        if suffix == ".docx":
            return _docx(name, data)
        if suffix in TEXT_SUFFIXES:
            return Document(name, "text", [Segment("text", _text(data))])
        if suffix in ZIP_SUFFIXES:
            return _zip(name, data, _depth, _budget)
        if suffix in IMAGE_SUFFIXES:
            return _image(name, data, _budget)
        if not suffix and _plain_text(data):
            return Document(name, "text", [Segment("text", _text(data))])
    except ImportError:  # a reader missing from the install fails the run, never reads as a skipped file
        raise
    except NotText:
        return Document(name, "text", skipped="not text in an encoding the redactor reads")
    except Exception as exc:  # a broken file is a skip with its reason, never a crash in the middle of a case
        return Document(name, suffix.lstrip("."), skipped=f"couldn't be read ({type(exc).__name__})")
    return Document(name, suffix.lstrip(".") or "file", skipped="no text reader for this kind of file")


def _max_bytes(name: str) -> int:
    suffix = Path(name).suffix.lower()
    return SHEET_MAX_BYTES if suffix in SHEET_SUFFIXES else ZIP_MAX_BYTES if suffix in ZIP_SUFFIXES else FILE_MAX_BYTES


def _too_large(name: str, size: int) -> str:
    """Why a file of `size` bytes isn't read, or "" when it's within its limit."""
    limit = _max_bytes(name)
    return "" if size <= limit else f"too large to read: over {_mb(limit)} MB"


def _mb(size: int) -> str:
    return f"{size // 1_000_000 if size % 1_000_000 == 0 else size / 1_000_000:,}"


def _office_too_large(data: bytes, budget: _ZipBudget) -> str:
    """Why an Excel or Word file isn't opened: more parts than a zip may list, or parts that unpack to more than
    `OFFICE_MAX_UNPACKED_BYTES` (or than a zip it's in has left). "" when it's within both, or isn't a zip at all (its
    reader then says why it can't be read). zipfile reads no part past the size its header gives."""
    entries = _zip_entries(data)
    if entries is not None and entries > ZIP_MAX_ENTRIES:
        return f"not opened: it lists {entries:,} parts, more than {ZIP_MAX_ENTRIES:,}"
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            unpacked = sum(i.file_size for i in z.infolist())
    except Exception:
        return ""
    if unpacked > OFFICE_MAX_UNPACKED_BYTES:
        return f"too large to read: unpacks to over {_mb(OFFICE_MAX_UNPACKED_BYTES)} MB"
    if unpacked > budget.bytes + len(data):
        return "too large to read: unpacks to more than the zip it's in has left"
    budget.bytes -= max(0, unpacked - len(data))  # a zip it's in counted the packed bytes already
    return ""


def _zip_entries(data: bytes) -> int | None:
    """How many entries a zip lists, from its end-of-central-directory record (and its ZIP64 record when the count
    is too large for the first), without reading the list. None when there's no such record."""
    at = data.rfind(b"PK\x05\x06", max(0, len(data) - 22 - 65_535))
    if at < 0 or at + 22 > len(data):
        return None
    count = int.from_bytes(data[at + 10 : at + 12], "little")
    # the count can lie: the central directory just before this record holds one signature per entry
    size = int.from_bytes(data[at + 12 : at + 16], "little")
    listed = data.count(b"PK\x01\x02", max(0, at - size), at)
    if count != 0xFFFF:
        return max(count, listed)
    locator = at - 20
    if locator < 0 or data[locator : locator + 4] != b"PK\x06\x07":
        return count
    record = int.from_bytes(data[locator + 8 : locator + 16], "little")
    if data[record : record + 4] != b"PK\x06\x06":
        record = data.rfind(b"PK\x06\x06", 0, locator)  # the offset is off when bytes come before the zip
        if record < 0:
            return count
    size = int.from_bytes(data[record + 40 : record + 48], "little")
    listed = data.count(b"PK\x01\x02", max(0, record - size), record)
    return max(int.from_bytes(data[record + 32 : record + 40], "little"), listed)


def _plain_text(data: bytes) -> bool:
    """Whether a file with no extension is plain text: small, in an encoding `_decode` reads, and no control
    characters but tab and line breaks (a JSON stub, a note). A binary file fails on the first odd byte."""
    if not data or len(data) > TEXT_SNIFF_MAX_BYTES:
        return False
    text = _decode(data)
    return text is not None and not any((ord(c) < 32 and c not in "\t\n\r") or 0x7F <= ord(c) <= 0x9F for c in text)


_BOMS = (
    (b"\x00\x00\xfe\xff", "utf-32"),
    (b"\xff\xfe\x00\x00", "utf-32"),
    (b"\xef\xbb\xbf", "utf-8-sig"),
    (b"\xfe\xff", "utf-16"),
    (b"\xff\xfe", "utf-16"),
)


_CONTROL = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f]")


def _decode(data: bytes) -> str | None:
    """Bytes as text, without its byte order mark: UTF-32 or UTF-16 by the mark, or by NUL bytes in every other
    place when it has none; else UTF-8; else Windows-1252, which Excel and Notepad save. None when it's none of
    those: a replaced byte could be half a name."""
    for bom, codec in _BOMS:
        if data.startswith(bom):
            try:
                return data.decode(codec)
            except UnicodeDecodeError:
                return None
    if b"\x00" in data:
        if len(data) % 2:
            return None
        even, odd = data[0::2], data[1::2]
        codec = "utf-16-le" if odd.count(0) > len(odd) / 2 > even.count(0) else None
        codec = codec or ("utf-16-be" if even.count(0) > len(even) / 2 > odd.count(0) else None)
        try:
            text = data.decode(codec) if codec else None
        except UnicodeDecodeError:
            return None
        # a guess with no mark: binary with NULs in every other place decodes too, so control characters refuse it
        return None if text is None or _CONTROL.search(text) else text
    for codec in ("utf-8", "cp1252"):
        try:
            return data.decode(codec)
        except UnicodeDecodeError:
            pass
    return None


class NotText(ValueError):
    """Bytes in no encoding the redactor reads."""


def _text(data: bytes) -> str:
    """Bytes as text (`_decode`), with every line ending made "\n", as `Path.read_text` gives on a Mac."""
    text = _decode(data)
    if text is None:
        raise NotText("not text in an encoding the redactor reads")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _zip(name: str, data: bytes, depth: int, budget: _ZipBudget) -> Document:
    """Every file in the archive, read with the readers above. Each segment's location starts with the file's path in
    the archive. A file that gives no text is listed in `skipped_parts`; an encrypted one is skipped, never guessed.
    The file count and byte limits are for the whole archive, zips inside it included."""
    doc = Document(name, "zip")
    if depth >= ZIP_MAX_DEPTH:
        doc.skipped = "a zip inside a zip inside a zip, which isn't opened"
        return doc
    entries = _zip_entries(data)
    if entries is not None and entries > ZIP_MAX_ENTRIES:
        doc.skipped = f"not opened: it lists {entries:,} entries, more than {ZIP_MAX_ENTRIES:,}"
        return doc
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        members = []
        for m in z.infolist():
            if m.is_dir():
                continue
            path = _member_path(m.filename)
            if _hidden(path):
                doc.skipped_parts.append((path or m.filename, "a hidden or macOS copy file, not opened"))
            else:
                members.append((path, m))
        over = 0
        for path, info in members:
            if budget.files <= 0:
                over += 1
                continue
            budget.files -= 1
            if info.flag_bits & 0x1:
                doc.skipped_parts.append((path, "encrypted"))
                continue
            too_large = _too_large(path, info.file_size)
            if too_large:
                doc.skipped_parts.append((path, too_large))
                continue
            cap = min(_max_bytes(path), budget.bytes)
            if info.file_size > cap:
                doc.skipped_parts.append((path, "too large to open"))
                continue
            try:
                with z.open(info) as f:
                    body = f.read(cap + 1)  # the size in the header can lie
            except Exception as exc:  # a damaged file loses only itself, not the rest of the zip
                doc.skipped_parts.append((path, f"couldn't be read ({type(exc).__name__})"))
                continue
            if len(body) > cap:
                doc.skipped_parts.append((path, "too large to open"))
                continue
            budget.bytes -= len(body)
            inner = read_bytes(Path(path).name, body, depth + 1, budget)
            start = len(doc.segments)
            doc.segments += [Segment(f"{path} {s.location}".strip(), s.text, s.label) for s in inner.segments]
            doc.numbers_from_dates += [start + i for i in inner.numbers_from_dates]
            doc.dates_as_text += [start + i for i in inner.dates_as_text]
            doc.hidden_sheet += [start + i for i in inner.hidden_sheet]
            doc.skipped_parts += [(f"{path} {p}", why) for p, why in inner.skipped_parts]
            if inner.skipped:
                doc.skipped_parts.append((path, inner.skipped))
        if over:  # one line for them all, never one a file
            doc.skipped_parts.append(
                (
                    f"{over:,} more file{'s' if over > 1 else ''}",
                    f"not opened: more than {ZIP_MAX_FILES} files in the zip",
                )
            )
    if not doc.segments:
        doc.skipped = "no file in the zip has text the redactor can read"
    return doc


def _member_path(name: str) -> str:
    """A zip member's path with "." and ".." resolved and no leading "/" or "../", so "a/../.env" is ".env"."""
    path = posixpath.normpath(name.replace("\\", "/")).lstrip("/")
    while path.startswith("../"):
        path = path[3:]
    return "" if path in (".", "..") else path


def _hidden(path: str) -> bool:
    """macOS's __MACOSX folder and dot files: copies of resource forks, never the case's files."""
    return not path or any(part.startswith(".") or part == "__MACOSX" for part in path.split("/"))


def _sheet_cells(data: bytes, dates: bool) -> list[tuple[str, list[tuple[str, object, str, str]], bool]]:
    """(sheet title, [(coordinate, value, data type, number format of a date)], whether the sheet is hidden) per row,
    in order. With `dates` off, openpyxl leaves every date-formatted number as the number."""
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
                    fmt = getattr(cell, "number_format", "") if hasattr(cell.value, "year") else ""
                    cells.append((coord, cell.value, getattr(cell, "data_type", ""), fmt))
                rows.append((ws.title, cells, getattr(ws, "sheet_state", "visible") != "visible"))
    finally:
        wb.close()
    return rows


_MONTHS = ("January February March April May June July August September October November December").split()
_DAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
# one piece of an Excel number format: a quoted or escaped literal, a run of one date or time letter, AM/PM, or any
# other character, which is written as it is
_FORMAT_PART_RE = re.compile(r'"[^"]*"|\\.|(?i:am/pm|a/p)|([ymdhs])\1*', re.I)


def date_text(value, fmt: str) -> str:
    """A date cell as Excel shows it, from its number format ("dd/mm/yyyy" gives "14/03/1985"). A format with no
    date parts ("General", "@"), or one Excel's codes don't cover, gives the ISO form ("1985-03-14", with the time
    when it isn't midnight)."""
    fmt = re.sub(r"\[[^\]]*\]", "", (fmt or "").split(";")[0])  # a colour, locale or elapsed-time code
    hour = getattr(value, "hour", 0)
    if not re.search(r"(?i)[ymd]", re.sub(r'"[^"]*"|\\.', "", fmt)):
        iso = value.date().isoformat() if hasattr(value, "date") else value.isoformat()
        return iso if not (hour or getattr(value, "minute", 0) or getattr(value, "second", 0)) else value.isoformat(" ")
    parts = list(_FORMAT_PART_RE.finditer(fmt))
    twelve = any(m.group(0).lower() in ("am/pm", "a/p") for m in parts)
    out, pos, last = [], 0, ""
    for k, m in enumerate(parts):
        out.append(fmt[pos : m.start()])
        pos = m.end()
        tok, low = m.group(0), m.group(0).lower()
        if tok.startswith('"'):
            out.append(tok[1:-1])
        elif tok.startswith("\\"):
            out.append(tok[1:])
        elif low in ("am/pm", "a/p"):
            pm = hour >= 12
            text = ("PM" if pm else "AM") if low == "am/pm" else ("P" if pm else "A")
            out.append(text if tok[0].isupper() else text.lower())
        else:
            ch, n = low[0], len(low)
            # "m" after an hour or before a second is minutes, as in Excel
            after = next((p.group(0).lower()[0] for p in parts[k + 1 :] if p.group(0).lower()[0] in "ymdhs"), "")
            if ch == "m" and (last == "h" or after == "s"):
                out.append(f"{getattr(value, 'minute', 0):0{min(n, 2)}d}")
            elif ch == "y":
                out.append(f"{value.year % 100:02d}" if n <= 2 else f"{value.year:04d}")
            elif ch == "m":
                out.append(
                    str(value.month)
                    if n == 1
                    else f"{value.month:02d}"
                    if n == 2
                    else _MONTHS[value.month - 1][:3]
                    if n == 3
                    else _MONTHS[value.month - 1]
                )
            elif ch == "d":
                out.append(
                    str(value.day)
                    if n == 1
                    else f"{value.day:02d}"
                    if n == 2
                    else _DAYS[value.weekday()][:3]
                    if n == 3
                    else _DAYS[value.weekday()]
                )
            elif ch == "h":
                h = hour % 12 or 12 if twelve else hour
                out.append(str(h) if n == 1 else f"{h:02d}")
            elif ch == "s":
                sec = getattr(value, "second", 0)
                out.append(str(sec) if n == 1 else f"{sec:02d}")
            last = ch
    out.append(fmt[pos:])
    return "".join(out).strip()


def _sheet(name: str, data: bytes) -> Document:
    rows = _sheet_cells(data, dates=True)
    # openpyxl turns a date-formatted number too large for a date into the error "#VALUE!". Such a number is often a
    # phone or account number, so it's read again without dates and kept as the number. A cell that holds the error
    # itself stays "#VALUE!".
    raw = {}
    if any(v == "#VALUE!" and t == "e" for _, cells, _ in rows for _, v, t, _ in cells):
        raw = {(title, c): v for title, cells, _ in _sheet_cells(data, dates=False) for c, v, _, _ in cells}
    doc = Document(name, "spreadsheet")
    for title, cells, hidden in rows:
        before: list[str] = []
        for coord, v, t, fmt in cells:
            if v == "#VALUE!" and t == "e" and isinstance(raw.get((title, coord)), (int, float)):
                v = raw[(title, coord)]
                doc.numbers_from_dates.append(len(doc.segments))
            if hasattr(v, "year"):
                text = date_text(v, fmt)
                doc.dates_as_text.append(len(doc.segments))
            else:
                text = str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)
            if not text.strip():
                continue
            if hidden:
                doc.hidden_sheet.append(len(doc.segments))
            doc.segments.append(Segment(f"'{title}'!{coord}", text, " ".join(before)[-300:]))
            before.append(text)
    return doc


def _pdf(name: str, data: bytes, budget: _ZipBudget) -> Document:
    from pypdf import PdfReader

    doc = Document(name, "pdf")
    # a PDF cut short (a broken upload or download, or one cut inside an update appended to it) has lost its last
    # cross-reference table, so the readers can't open it or read an older copy of what the cut changed. It's
    # rebuilt from the last complete copy of each object and read up to the first page that's missing.
    cut = _cut_short(data)
    if cut and _PDF_ENCRYPTED_RE.search(data):
        doc.skipped = "couldn't be read: it's encrypted, and the file ends early"
        return doc
    fixed = _repaired_pdf(data) if cut else None
    pages, total = [], None
    if fixed is not None:
        try:
            reader = PdfReader(io.BytesIO(fixed))
            pages, total = _pdf_pages(fixed, up_to_damage=True)
            data = fixed
        except Exception:
            fixed = None
    if fixed is None:
        reader = PdfReader(io.BytesIO(data))
        pages = _pdf_pages(data)
    if reader.metadata:
        meta = " ".join(str(v) for v in reader.metadata.values() if isinstance(v, str))
        if meta.strip():
            doc.segments.append(Segment("metadata", meta))
    if total is not None:
        while pages and not pages[-1].strip():
            pages.pop()  # the pages before the cut that loaded with their content lost
        if len(pages) < total:
            where = f"p. {len(pages) + 1}" + (f" to {total}" if total > len(pages) + 1 else "")
            end = f"after p. {len(pages)}" if pages else "before p. 1"
            doc.skipped_parts.append((where, f"not read: the file ends early, {end}"))
        else:
            doc.skipped_parts.append(("end of file", f"missing: the file ends early, but all {total} pages were read"))
    # a page with no text layer is a scan: it's read from its image, up to OCR_MAX_PAGES of them
    blank = [n for n, text in enumerate(pages, start=1) if not text.strip()]
    scanned = blank[:OCR_MAX_PAGES]
    read_from_image = dict(zip(scanned, _pdf_scans(data, scanned, budget), strict=True)) if scanned else {}
    for n, text in enumerate(pages, start=1):
        if text.strip():
            doc.segments.append(Segment(f"p. {n}", text))
        elif read_from_image.get(n, ("", ""))[0].strip():
            doc.segments.append(Segment(f"p. {n}, scanned", read_from_image[n][0]))
    # pages left out say so, so a reviewer knows the output is short of them
    if len(blank) > OCR_MAX_PAGES:
        doc.skipped_parts.append((f"{len(blank) - OCR_MAX_PAGES} scanned pages", f"more than {OCR_MAX_PAGES} to read"))
    for why in ("not read: OCR time ran out", "not read: the page took too long"):
        late = [n for n, (_, w) in read_from_image.items() if w == why]
        if late:
            doc.skipped_parts.append((", ".join(f"p. {n}" for n in late), why))
    if not any(s.location.startswith("p.") for s in doc.segments):
        cut = "the file ends early, and no page's text was left"
        why = "on the page or in its images" if total is None else cut
        doc.segments, doc.skipped = [], f"no text found, {why}"
    return doc


class OcrMissing(ImportError):
    """Tesseract isn't installed. It's an ImportError so it fails the run, as a missing reader does, never reading as
    a file with no text."""


TESSERACT_PLACES = ("/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract", "/usr/bin/tesseract")


def _tesseract() -> str:
    # the fixed places before PATH, so a folder early on PATH can't stand in for it
    for path in (os.environ.get("OE_TESSERACT"), *TESSERACT_PLACES, shutil.which("tesseract")):
        if path and Path(path).is_file():
            return path
    raise OcrMissing("tesseract isn't installed: on a Mac, brew install tesseract; in a Debian image, tesseract-ocr")


# Tesseract starts through sh so `ulimit -v` caps its memory: preexec_fn isn't safe in a server with threads. The
# script is fixed and Tesseract's path and arguments go in as "$0" and "$@", never into the script. Where ulimit -v
# fails (macOS), Tesseract starts anyway; the pixel caps and the time limit still hold.
_LIMITED = 'ulimit -v "$OE_OCR_KB" 2>/dev/null; exec "$0" "$@"'


def _ocr(image: bytes, seconds: float = OCR_SECONDS) -> str:
    """Text read from an image's bytes (any kind Tesseract reads: PNG, JPEG, TIFF, BMP, GIF, WebP, PNM), on one
    thread so a scan reads the same every time."""
    result = subprocess.run(
        ["/bin/sh", "-c", _LIMITED, _tesseract(), "stdin", "stdout", "-l", OCR_LANGUAGES, "--psm", "3"],
        input=image,
        capture_output=True,
        timeout=seconds,
        check=False,
        env={**os.environ, "OMP_THREAD_LIMIT": "1", "OE_OCR_KB": str(OCR_MAX_MEMORY // 1024)},
    )
    if result.returncode != 0:
        # Tesseract's message can name a language file; it never holds the image's text
        raise RuntimeError(f"tesseract failed ({result.returncode})")
    text = result.stdout.decode("utf-8", errors="replace").replace("\f", "")
    return _text(text.encode()).strip()


def _image_size(data: bytes) -> tuple[int, int] | None:
    """An image's width and height from its header, for PNG, GIF, BMP, JPEG and WebP; None for another kind (TIFF),
    which only the time limit bounds. A small file can hold a huge picture, so the size is checked before Tesseract
    decodes it."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        if data[:6] in (b"GIF87a", b"GIF89a"):
            return _gif_size(data)
        if data[:4] in (b"II*\x00", b"MM\x00*"):
            return _tiff_size(data)
        if data[:2] == b"BM":
            return abs(int.from_bytes(data[18:22], "little", signed=True)), abs(
                int.from_bytes(data[22:26], "little", signed=True)
            )
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            kind = data[12:16]
            if kind == b"VP8X":
                return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
            if kind == b"VP8 ":
                return int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF
            if kind == b"VP8L":
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        if data[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7 or marker == 0xFF:
                    i += 1 if marker == 0xFF else 2
                    continue
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    return int.from_bytes(data[i + 7 : i + 9], "big"), int.from_bytes(data[i + 5 : i + 7], "big")
                i += 2 + int.from_bytes(data[i + 2 : i + 4], "big")
    except (IndexError, ValueError):
        return None
    return None


def _gif_size(data: bytes) -> tuple[int, int] | None:
    """The larger of a GIF's screen and its first frame, since a frame can be far larger than the screen it says."""
    width, height = int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
    i = 13 + (3 * 2 ** ((data[10] & 7) + 1) if data[10] & 0x80 else 0)
    while i < len(data):
        if data[i] == 0x2C:  # image descriptor: left, top, width, height
            frame_w, frame_h = (
                int.from_bytes(data[i + 5 : i + 7], "little"),
                int.from_bytes(data[i + 7 : i + 9], "little"),
            )
            if i + 9 > len(data):
                return None
            return max(width, frame_w), max(height, frame_h)
        if data[i] != 0x21:  # neither a frame nor an extension: the file ends or is damaged
            return None
        i += 2  # extension: introducer and label, then sub-blocks until a zero length
        while i < len(data) and data[i]:
            i += data[i] + 1
        i += 1
    return None


TIFF_MAX_PAGES = 50  # pages whose size is read; a TIFF with more isn't read


def _tiff_size(data: bytes) -> tuple[int, int] | None:
    """The largest page of a TIFF, from ImageWidth and ImageLength in each directory, since Tesseract reads every page.
    None when a directory can't be read or there are more than TIFF_MAX_PAGES."""
    order = "little" if data[:2] == b"II" else "big"
    at, seen, largest = int.from_bytes(data[4:8], order), set(), (0, 0)
    while at:
        if at in seen or len(seen) >= TIFF_MAX_PAGES or at + 2 > len(data):
            return None
        seen.add(at)
        count = int.from_bytes(data[at : at + 2], order)
        found = {}
        for k in range(count):
            entry = data[at + 2 + 12 * k : at + 14 + 12 * k]
            if len(entry) < 12:
                return None
            tag, kind = int.from_bytes(entry[0:2], order), int.from_bytes(entry[2:4], order)
            if tag in (256, 257):
                # a SHORT sits in the first two bytes of the value field, in either byte order
                found[tag] = int.from_bytes(entry[8:10] if kind == 3 else entry[8:12], order)
        if 256 not in found or 257 not in found:
            return None
        if found[256] * found[257] > largest[0] * largest[1]:
            largest = (found[256], found[257])
        next_at = at + 2 + 12 * count
        if next_at + 4 > len(data):
            return None
        at = int.from_bytes(data[next_at : next_at + 4], order)
    return largest if seen else None  # no directory at all


def _image(name: str, data: bytes, budget: _ZipBudget) -> Document:
    if len(data) > OCR_MAX_IMAGE_BYTES:
        return Document(name, "image", skipped="too large to read")
    size = _image_size(data)
    if size is None:  # a size it can't read could be any size, so it isn't decoded
        return Document(name, "image", skipped="couldn't read the image's size")
    if size[0] * size[1] > OCR_MAX_PIXELS:
        return Document(name, "image", skipped="too large to read")
    left = budget.ocr_left()
    if left < 1:
        return Document(name, "image", skipped="not read: OCR time ran out")
    try:
        text = _ocr(data, min(OCR_SECONDS, left))
    except subprocess.TimeoutExpired:
        return Document(name, "image", skipped="not read: the image took too long")
    if not text:
        return Document(name, "image", skipped="no text found in the image")
    return Document(name, "image", [Segment("image", text)])


def _pdf_scans(data: bytes, numbers: list[int], budget: _ZipBudget) -> list[tuple[str, str]]:
    """The text of the given pages (numbered from 1), each drawn at OCR_DPI in grey (smaller when that would pass
    OCR_MAX_PIXELS) and read with OCR, as (text, why not read). A page not read gives the reason: OCR time ran out,
    or the page took too long. One slow page loses only itself."""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        out = []
        for n in numbers:
            left = budget.ocr_left()
            if left < 1:
                out.append(("", "not read: OCR time ran out"))
                continue
            page = pdf[n - 1]
            try:
                width, height = page.get_size()
                scale = OCR_DPI / 72
                if width * height * scale * scale > OCR_MAX_PIXELS:
                    scale = (OCR_MAX_PIXELS / max(width * height, 1)) ** 0.5
                bitmap = page.render(scale=scale, grayscale=True)
                try:
                    image = _pgm(bitmap.buffer, bitmap.width, bitmap.height, bitmap.stride)
                    try:
                        out.append((_ocr(image, min(OCR_SECONDS, left)), ""))
                    except subprocess.TimeoutExpired:
                        why = (
                            "not read: the page took too long" if left >= OCR_SECONDS else "not read: OCR time ran out"
                        )
                        out.append(("", why))
                finally:
                    bitmap.close()
            finally:
                page.close()
        return out
    finally:
        pdf.close()


def _pgm(buffer, width: int, height: int, stride: int) -> bytes:
    """A grey bitmap as a PGM image, the simplest kind Tesseract reads, so no image library is needed."""
    raw = bytes(buffer)
    rows = raw if stride == width else b"".join(raw[y * stride : y * stride + width] for y in range(height))
    return f"P5 {width} {height} 255\n".encode() + rows


def _pdf_pages(data: bytes, up_to_damage: bool = False):
    """Each page's text, read by pdfium. pypdf reads a PDF that places each word on its own (Google Docs writes them
    this way) one word per line, which splits a name across lines; pdfium joins the words on a line and reads
    ligatures such as "ﬁ" as letters. Line breaks become "\n", and a word broken with a hyphen at a line end is joined
    again. With `up_to_damage`, for a repaired file: (the pages before the first that won't load, the page count)."""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        pages = []
        for i in range(len(pdf)):
            try:
                page = pdf[i]
            except pdfium.PdfiumError:
                if not up_to_damage:
                    raise
                return pages, len(pdf)
            textpage = page.get_textpage()
            try:
                text = textpage.get_text_range()
            finally:
                textpage.close()
                page.close()
            pages.append(_pdf_text(text))
        return (pages, len(pdf)) if up_to_damage else pages
    finally:
        pdf.close()


# an encryption dictionary, which a cut can keep when it takes the trailer that points to it
_PDF_ENCRYPTED_RE = re.compile(rb"/Encrypt\b|/Filter\s*/Standard\b")


def _cut_short(data: bytes) -> bool:
    """The file ends early: there's no end-of-file marker, or an object starts after the last one (an appended
    update cut short)."""
    end = data.rfind(b"%%EOF")
    return end < 0 or bool(_PDF_OBJ_RE.search(data, end))


_PDF_OBJ_RE = re.compile(rb"(?<![0-9])(\d{1,10})[ \t\r\n]+(\d{1,5})[ \t\r\n]+obj\b")
_PDF_MAX_OBJECTS = 1_000_000  # the highest object number kept, so a made-up number can't build a huge table
_PDF_MAX_UNPACKED = 200_000_000  # bytes unpacked from object streams in all


def _repaired_pdf(data: bytes) -> bytes | None:
    """A PDF cut short, rebuilt from its complete objects with a new cross-reference table, or None when no page is
    left to rebuild from. Objects packed in object streams (PDF 1.5 and later) are unpacked into the file, as
    the table can't point inside a stream. Of two plain copies of an object the later counts, as an incremental
    update's would, and a plain copy counts over a packed one."""
    import zlib

    body = data[: data.rfind(b"endobj") + len(b"endobj")] if b"endobj" in data else b""
    objects: dict[int, tuple[int, bytes]] = {}  # number -> (generation, what's between "obj" and "endobj")
    unpacked = 0
    for m in _PDF_OBJ_RE.finditer(body):
        stop = body.find(b"endobj", m.end())
        if stop < 0:
            break
        if int(m.group(1)) > _PDF_MAX_OBJECTS:
            continue
        inner = body[m.end() : stop]
        objects[int(m.group(1))] = (int(m.group(2)), inner)
        if re.search(rb"/Type\s*/ObjStm\b", inner[: inner.find(b"stream")]):
            head = inner[: inner.find(b"stream")]
            n, first = re.search(rb"/N\s+(\d+)", head), re.search(rb"/First\s+(\d+)", head)
            raw = inner[inner.find(b"stream") + 6 :].lstrip(b"\r\n")
            raw = raw[: raw.rfind(b"endstream")]
            if not (n and first and re.search(rb"/Filter\s*/FlateDecode\b", head)):
                continue
            try:
                packed = zlib.decompressobj().decompress(raw, max(0, _PDF_MAX_UNPACKED - unpacked) or 1)
            except zlib.error:
                continue
            unpacked += len(packed)
            nums = [int(x) for x in packed[: int(first.group(1))].split()]
            pairs = list(zip(nums[0::2], nums[1::2], strict=False))[: int(n.group(1))]
            for k, (num, at) in enumerate(pairs):
                start = int(first.group(1)) + at
                end = int(first.group(1)) + pairs[k + 1][1] if k + 1 < len(pairs) else len(packed)
                if num <= _PDF_MAX_OBJECTS:
                    objects.setdefault(num, (0, b"\n" + packed[start:end].strip() + b"\n"))
    if not objects:
        return None
    root = next((n for n, (_, inner) in objects.items() if re.search(rb"/Type\s*/Catalog\b", inner)), None)
    if root is None:
        # many writers put the catalog last, so the cut took it: a new one points at the page tree's root when it
        # survived, else at a new tree of the pages left, in the order they're written
        trees = [n for n, (_, inner) in objects.items() if re.search(rb"/Type\s*/Pages\b", inner)]
        tops = [n for n in trees if not re.search(rb"/Parent\s", objects[n][1])]
        pages_root = tops[0] if tops else max(objects) + 2
        if not tops:
            kids = [n for n, (_, inner) in objects.items() if re.search(rb"/Type\s*/Page\b(?!s)", inner)]
            if not kids:
                return None
            refs = " ".join(f"{n} {objects[n][0]} R" for n in kids)
            objects[pages_root] = (0, f"\n<< /Type /Pages /Kids [{refs}] /Count {len(kids)} >>\n".encode())
        root = max(objects) + 1 if tops else pages_root - 1
        ref = f"{pages_root} {objects[pages_root][0]} R"
        objects[root] = (0, f"\n<< /Type /Catalog /Pages {ref} >>\n".encode())
    out, offsets = bytearray(b"%PDF-1.7\n"), {}
    for num, (gen, inner) in sorted(objects.items()):
        offsets[num] = (len(out), gen)
        out += f"{num} {gen} obj".encode() + inner + b"endobj\n"
    size = max(objects) + 1
    xref = len(out)
    out += f"xref\n0 {size}\n".encode()
    out += b"".join(
        f"{offsets[n][0]:010d} {offsets[n][1]:05d} n \n".encode() if n in offsets else b"0000000000 65535 f \n"
        for n in range(size)
    )
    out += f"trailer\n<< /Size {size} /Root {root} {objects[root][0]} R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def earlier_pdf_pages(data: bytes) -> list[str]:
    """Each page's text as the reader read it before pdfium (2 Dec 2026), with pypdf. Only for spotting labels made
    on that reading, which no longer fit."""
    from pypdf import PdfReader

    return [page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages]


# a line that starts a list item, not the rest of a word: "• item", "- item", "2. item", "a) item", "iv. item"
_LIST_START_RE = re.compile(r"[ \t]*(?:[•●▪◦‣·*\-–—]|\d+[.)]|[a-z][.)]|[ivx]+[.)])(?:\s|$)")


def _pdf_text(raw: str) -> str:
    """pdfium's text for a page with its line breaks made "\n". pdfium marks a hyphen at a line end with U+FFFE. It
    was a word break, and the mark and the line break go, only when one line break follows it, a lower-case letter
    comes before it and after the break, and the next line goes on with the paragraph rather than starting a list
    item: "Kestrel-" and "moor" read as "Kestrelmoor", the way a name list holds it. Anywhere else it's kept as "-"
    with its line breaks: "UK-" before "origin", a mark before a blank line or a bullet. A hyphen pdfium doesn't
    mark is an ordinary "-" and stays."""

    def join(m: re.Match) -> str:
        breaks = m.group(1)
        lines = breaks.count("\n") + breaks.replace("\r\n", "").count("\r")
        # the neighbours are read, never consumed, so a mark one character after another still sees its own
        before = m.string[m.start() - 1] if m.start() else ""
        after = m.string[m.end()] if m.end() < len(m.string) else ""
        word_break = before.islower() and after.islower() and lines <= 1
        if word_break and lines == 1 and _LIST_START_RE.match(m.string, m.end()):
            word_break = False
        return "" if word_break else "-" + breaks

    raw = re.sub("\ufffe+((?:\r\n|\r|\n)*)", join, raw)
    return raw.replace("\r\n", "\n").replace("\r", "\n")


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
