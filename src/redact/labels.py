"""Labels for measuring the redactor's recall, shared by the labelling page on a Mac (tools/recall), PACT's /labelling
page, and the scoring script, so a label made on either page scores the same way.

`read_for_labels(name, data)` turns a file's bytes into the text a page shows and its hashes. A label is
{"segment", "start", "end", "type"}: the index of a segment and character offsets into that segment's text. A label
record holds hashes, offsets and types only, never text from the file. Writing records to disk is the caller's job.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import NamedTuple

VERSION = 1
TYPES = {
    "person": "Person",
    "merchant": "Merchant or brand",
    "email": "Email",
    "phone": "Phone",
    "address": "Address",
    "postcode": "Postcode",
    "number": "Account or card number",
    "url": "Website or handle",
    # names the redactor should leave as they are; a redaction on one counts against precision, never for recall
    "regulator": "Regulator",
    "institution": "Bank or financial institution",
    "provider": "Service provider",
    "currency": "Currency or token",
}
KEEP = frozenset({"regulator", "institution", "provider", "currency"})


class FileText(NamedTuple):
    file_sha: str
    text_sha: str
    segments: list[tuple[str, str]]  # (location, text)
    skipped: str  # why the file gave no text, when it didn't
    earlier_sha: str  # the text hash before the reader read out-of-range dates as numbers (29 Nov 2026)
    changed: frozenset[int]  # the segments that reading changed
    hidden: frozenset[int] = frozenset()  # the segments from a sheet the workbook hides
    dates: tuple[int, ...] = ()  # date cells, read as text since 8 Dec 2026; before, they gave no segment
    before_dates_sha: str = ""  # the text hash before date cells were read, after numbers were (29 Nov to 8 Dec)


OLD_PDF_READING = "These labels were made on the old reading of this PDF, so they no longer fit. Label it again."


def text_hash(texts: list[str]) -> str:
    """The hash of the text a page shows: every segment, in order, each one's length first so the split counts."""
    h = hashlib.sha256()
    for text in texts:
        data = text.encode("utf-8", "surrogatepass")
        h.update(str(len(data)).encode() + b":" + data)
    return h.hexdigest()


def earlier_text_hash(texts: list[str], changed, dates=()) -> str:
    """The text hash from before the reader read a number too large for a date as the number, when such a cell read
    as "#VALUE!", and before it read date cells at all."""
    changed, dates = set(changed), set(dates)
    return text_hash(["#VALUE!" if i in changed else t for i, t in enumerate(texts) if i not in dates])


def _without(texts: list[str], dates) -> list[str]:
    dates = set(dates)
    return [t for i, t in enumerate(texts) if i not in dates]


def read_for_labels(name: str, data: bytes, reader=None) -> FileText:
    """A file's text for labelling, from its bytes. `reader` is `redact.files` unless given (the Mac tools pass
    their copy of it, loaded without the rest of the redactor)."""
    if reader is None:
        from redact import files as reader
    doc = reader.read_bytes(name, data)
    segments = [(s.location, s.text) for s in doc.segments]
    texts = [t for _, t in segments]
    changed = frozenset(getattr(doc, "numbers_from_dates", ()))
    dates = tuple(sorted(getattr(doc, "dates_as_text", ())))
    current = text_hash(texts)
    earlier = earlier_text_hash(texts, changed, dates) if changed or dates else current
    before_dates = text_hash(_without(texts, dates)) if dates else current
    hidden = frozenset(getattr(doc, "hidden_sheet", ()))
    sha = hashlib.sha256(data).hexdigest()
    return FileText(sha, current, segments, doc.skipped, earlier, changed, hidden, dates, before_dates)


def known_text_hashes(ft: FileText) -> set[str]:
    """Every text hash a label record made on this file can carry and still fit: the current reading, and the
    readings before numbers in date cells (29 Nov 2026) and before date cells (8 Dec 2026)."""
    return {h for h in (ft.text_sha, ft.earlier_sha, ft.before_dates_sha) if h}


def old_pdf_text_hash(name: str, data: bytes, ft: FileText, reader=None) -> str:
    """A PDF's text hash as the reader made it before pdfium (2 Dec 2026): the metadata segment, then each page pypdf
    reads with any text. "" for a file that isn't a PDF, or one pypdf can't read."""
    if reader is None:
        from redact import files as reader
    if not name.lower().endswith(".pdf") or not hasattr(reader, "earlier_pdf_pages"):
        return ""
    from pypdf.errors import PyPdfError

    try:
        pages = [t for t in reader.earlier_pdf_pages(data) if t.strip()]
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, IndexError, OSError):
        return ""  # only a hint for old labels; the file itself was read
    return text_hash([t for loc, t in ft.segments if loc == "metadata"] + pages)


def on_old_pdf_reading(record: dict, ft: FileText, name: str, data: bytes, reader=None) -> bool:
    """Whether the record's labels were made on the old pypdf reading of a PDF, which they no longer fit. pypdf reads
    the file only when the record's text hash fits neither of the file's other hashes."""
    sha = record.get("text_sha256")
    if not sha or sha in known_text_hashes(ft):
        return False
    old = old_pdf_text_hash(name, data, ft, reader)
    return bool(old) and old != ft.text_sha and sha == old


def usable_labels(record: dict, ft: FileText) -> list[dict] | None:
    """The record's labels if they still fit the file's text, else None, with segments counted as today's reading
    counts them. Labels saved before the reader read date cells still fit. Labels saved before it read out-of-range
    dates as numbers fit too, except any on a cell that reading changed, which are dropped."""
    labels = record.get("labels", [])
    sha = record.get("text_sha256")
    if sha == ft.text_sha:
        return labels
    # a reading without the date cells: label segments count from the segments left, so map them onto today's
    kept = [i for i in range(len(ft.segments)) if i not in set(ft.dates)]
    if ft.dates and sha == ft.before_dates_sha:
        return [_moved(lab, kept) for lab in labels if 0 <= int(lab.get("segment", -1)) < len(kept)]
    if (ft.changed or ft.dates) and sha == ft.earlier_sha:
        moved = [_moved(lab, kept) for lab in labels if 0 <= int(lab.get("segment", -1)) < len(kept)]
        return [lab for lab in moved if lab["segment"] not in ft.changed]
    return None


def _moved(label: dict, kept: list[int]) -> dict:
    return {**label, "segment": kept[int(label["segment"])]}


def check_labels(record: dict, lengths: list[int]) -> list[dict]:
    """The record's labels, checked against the lengths of the segments they were made on, with only the four fields
    kept, in order. Raises ValueError on a bad one."""
    out = []
    for item in record.get("labels", []):
        seg, start, end, kind = int(item["segment"]), int(item["start"]), int(item["end"]), str(item["type"])
        if kind not in TYPES:
            raise ValueError(f"unknown label type {kind!r}")
        if not (0 <= seg < len(lengths)) or not (0 <= start < end <= lengths[seg]):
            raise ValueError("a label falls outside its segment")
        out.append({"segment": seg, "start": start, "end": end, "type": kind})
    out.sort(key=lambda x: (x["segment"], x["start"]))
    for a, b in zip(out, out[1:], strict=False):
        if a["segment"] == b["segment"] and b["start"] < a["end"]:
            raise ValueError("two labels overlap")
    return out


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")  # noqa: UP017 (the reviewer zip runs on 3.10)


def safe_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9-]+", "-", name.strip()).strip("-").lower()
    return cleaned[:40] or "reviewer"


def record(reviewer: str, file_sha: str, text_sha: str, lengths: list[int], labels: list[dict], done) -> dict:
    """The label record for one file, with its labels checked against the segment lengths. Raises ValueError on a
    bad label."""
    return {
        "version": VERSION,
        "reviewer": reviewer.strip()[:80],
        "file_sha256": file_sha,
        "text_sha256": text_sha,
        "segments": len(lengths),
        "done": bool(done),
        "saved": now(),
        "labels": check_labels({"labels": labels}, lengths),
    }


def export_body(reviewer: str, records: list[dict]) -> tuple[str, dict]:
    """(file name, body) of one reviewer's export: every record, hashes, offsets and types only."""
    name = f"labels-{safe_name(reviewer)}-{datetime.now().strftime('%Y-%m-%d')}.json"
    return name, {"version": VERSION, "reviewer": reviewer.strip()[:80], "exported": now(), "files": records}
