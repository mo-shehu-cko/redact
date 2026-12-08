"""Tests for the file reader and the shared label helpers. Every file and name here is invented."""

from __future__ import annotations

import io
import logging
import os
import subprocess
import sys
import threading
import zipfile
from datetime import date
from email.message import EmailMessage
from pathlib import Path

import pytest

from redact import files, labels

TEXT = "Hi team,\r\nPlease call Kemi Balogun-Arvelo on +44 20 7946 0123.\rThanks,\n"


def _pdf(
    path: Path, text: str, stream: bytes | None = None, font: str = "Helvetica", title: str = "", blank_page=False
) -> None:
    """A PDF with a text layer, written by hand so the test needs no PDF writer: one page, then a blank one if asked,
    and a Title in its metadata if given."""
    stream = stream or f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    kids = b"[3 0 R 7 0 R] /Count 2" if blank_page else b"[3 0 R] /Count 1"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids " + kids + b" >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /" + font.encode() + b" >>",
        b"<< /Title (" + title.encode() + b") >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    info = " /Info 6 0 R" if title else ""
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R{info} >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(out)


def _workbook(path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "Phone"
    ws["B1"] = 35799726775
    ws["B1"].number_format = "yyyy-mm-dd"
    ws["C1"] = date(2026, 11, 3)
    ws["D1"] = "#VALUE!"
    ws["A2"] = "Account"
    ws["B2"] = 4417
    wb.save(path)


@pytest.fixture()
def folder(tmp_path):
    (tmp_path / "note.txt").write_bytes(TEXT.encode())
    (tmp_path / "bad.txt").write_bytes(b"Caf\xe9 Larkspur\n")
    _workbook(tmp_path / "form.xlsx")
    _pdf(tmp_path / "letter.pdf", "Director: Ada Okonkwo-Fernsby")
    msg = EmailMessage()
    msg["From"] = "Kemi Balogun-Arvelo <kemi@quokkawren.example>"
    msg["Subject"] = "Payout"
    msg.set_content("Please call me on +44 20 7946 0123.")
    (tmp_path / "mail.eml").write_bytes(bytes(msg))
    with zipfile.ZipFile(tmp_path / "memo.docx", "w") as z:
        z.writestr(
            "word/document.xml",
            "<w:document><w:body><w:p><w:r><w:t>Ada Okonkwo-Fernsby</w:t></w:r></w:p></w:body></w:document>",
        )
    (tmp_path / "photo.png").write_bytes(b"\x89PNG\r\n")
    (tmp_path / "broken.xlsx").write_bytes(b"not a workbook")
    return tmp_path


def test_read_bytes_gives_what_read_gives_for_every_kind(folder):
    for path in sorted(folder.iterdir()):
        a, b = files.read(path), files.read_bytes(path.name, path.read_bytes())
        assert (a.name, a.kind, a.segments, a.skipped, a.numbers_from_dates) == (
            b.name,
            b.kind,
            b.segments,
            b.skipped,
            b.numbers_from_dates,
        ), path.name
    assert files.read(folder / "letter.pdf").segments[-1].text.startswith("Director")
    assert files.read(folder / "memo.docx").segments[0].text == "Ada Okonkwo-Fernsby"


def test_text_reads_as_read_text_does(folder):
    assert files.read(folder / "note.txt").segments[0].text == (folder / "note.txt").read_text()
    # not UTF-8: read as Windows-1252, never with a replaced byte
    assert files.read(folder / "bad.txt").segments[0].text == "Café Larkspur\n"


def test_a_number_too_large_for_a_date_is_read_as_the_number(folder):
    doc = files.read(folder / "form.xlsx")
    texts = [s.text for s in doc.segments]
    assert texts == ["Phone", "35799726775", "2026-11-03", "#VALUE!", "Account", "4417"]
    assert doc.numbers_from_dates == [1] and doc.dates_as_text == [2]
    ft = labels.read_for_labels("form.xlsx", (folder / "form.xlsx").read_bytes())
    assert ft.changed == {1} and ft.dates == (2,) and ft.text_sha == labels.text_hash(texts)
    assert ft.earlier_sha == labels.text_hash(["Phone", "#VALUE!", "#VALUE!", "Account", "4417"])
    assert ft.before_dates_sha == labels.text_hash(["Phone", "35799726775", "#VALUE!", "Account", "4417"])


def test_the_date_fallback_prints_no_warning(folder):
    code = "import sys, pathlib; from redact import files; files.read(pathlib.Path(sys.argv[1]))"
    run = subprocess.run([sys.executable, "-c", code, str(folder / "form.xlsx")], capture_output=True, text=True)
    assert run.returncode == 0 and run.stderr == ""


def test_only_pypdf_repair_notes_are_quiet(caplog):
    log = logging.getLogger("pypdf._reader")
    with caplog.at_level(logging.WARNING, logger="pypdf"):
        values = {"id": 6, "gen": 0, "offset": 9}
        log.warning("Ignoring wrong pointing object %(id)d %(gen)d (offset %(offset)d)", values)
        log.warning("Some other pypdf warning")
    assert [r.getMessage() for r in caplog.records] == ["Some other pypdf warning"]


def test_text_hash_counts_where_segments_split():
    assert labels.text_hash(["ab", "c"]) != labels.text_hash(["a", "bc"])


def test_read_for_labels_hashes_the_bytes_and_the_text(folder):
    data = (folder / "note.txt").read_bytes()
    ft = labels.read_for_labels("note.txt", data)
    assert ft.file_sha == __import__("hashlib").sha256(data).hexdigest()
    assert ft.segments == [(s.location, s.text) for s in files.read(folder / "note.txt").segments]
    assert ft.earlier_sha == ft.text_sha and ft.changed == frozenset()
    assert labels.read_for_labels("note.txt", data, reader=files) == ft


def test_check_labels_keeps_four_fields_and_refuses_bad_ones():
    lengths = [len("Kemi Balogun-Arvelo called.")]
    rec = {"labels": [{"segment": 0, "start": 0, "end": 19, "type": "person", "text": "Kemi Balogun-Arvelo"}]}
    assert labels.check_labels(rec, lengths) == [{"segment": 0, "start": 0, "end": 19, "type": "person"}]
    for bad in (
        {"segment": 0, "start": 0, "end": 4, "type": "pet"},
        {"segment": 1, "start": 0, "end": 4, "type": "person"},
        {"segment": 0, "start": 4, "end": 4, "type": "person"},
        {"segment": 0, "start": 0, "end": 99, "type": "person"},
    ):
        with pytest.raises(ValueError):
            labels.check_labels({"labels": [bad]}, lengths)
    with pytest.raises(ValueError):
        labels.check_labels({"labels": [{**rec["labels"][0], "end": 10}, {**rec["labels"][0], "start": 5}]}, lengths)


def test_usable_labels_keep_earlier_labels_except_on_changed_cells(folder):
    ft = labels.read_for_labels("form.xlsx", (folder / "form.xlsx").read_bytes())
    earlier = {
        "text_sha256": ft.earlier_sha,
        "labels": [
            {"segment": 1, "start": 0, "end": 7, "type": "phone"},
            {"segment": 4, "start": 0, "end": 4, "type": "number"},
        ],
    }
    assert labels.usable_labels(earlier, ft) == [{"segment": 5, "start": 0, "end": 4, "type": "number"}]
    before_dates = {**earlier, "text_sha256": ft.before_dates_sha}
    assert labels.usable_labels(before_dates, ft) == [
        {"segment": 1, "start": 0, "end": 7, "type": "phone"},
        {"segment": 5, "start": 0, "end": 4, "type": "number"},
    ]
    assert labels.usable_labels({**earlier, "text_sha256": ft.text_sha}, ft) == earlier["labels"]
    assert labels.usable_labels({**earlier, "text_sha256": "other"}, ft) is None


def test_record_and_export_hold_no_text():
    lab = [{"segment": 0, "start": 0, "end": 4, "type": "person", "text": "Kemi"}]
    rec = labels.record(" Ada Reviewer ", "f" * 64, "t" * 64, [27, 5], lab, 1)
    assert set(rec) == {"version", "reviewer", "file_sha256", "text_sha256", "segments", "done", "saved", "labels"}
    assert rec["reviewer"] == "Ada Reviewer" and rec["segments"] == 2 and rec["done"] is True
    assert rec["labels"] == [{"segment": 0, "start": 0, "end": 4, "type": "person"}]
    with pytest.raises(ValueError):
        labels.record("Ada", "f", "t", [3], lab, False)
    name, body = labels.export_body("Ada Reviewer", [rec])
    assert name.startswith("labels-ada-reviewer-") and name.endswith(".json")
    assert set(body) == {"version", "reviewer", "exported", "files"} and body["files"] == [rec]
    assert "Kemi" not in repr(body)
    assert labels.safe_name("  ") == "reviewer"


def test_labels_loads_without_the_name_model(tmp_path):
    import os

    code = "import redact.labels as r; print(r.text_hash(['a']))"
    env = {**os.environ, "OE_NER_MODEL": str(tmp_path / "no-model")}
    run = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
    assert run.returncode == 0 and run.stdout.strip() == labels.text_hash(["a"])


def test_a_file_that_cant_be_opened_is_skipped_with_its_reason(tmp_path):
    locked = tmp_path / "locked.txt"
    locked.write_text("Kemi Balogun-Arvelo")
    locked.chmod(0)
    (tmp_path / "folder.pdf").mkdir()
    try:
        assert files.read(locked).skipped == "couldn't be read (PermissionError)"
        assert files.read(tmp_path / "folder.pdf").skipped == "not a regular file"
        assert files.read(tmp_path / "missing.txt").skipped == "couldn't be read (FileNotFoundError)"
        assert files.read(locked).segments == []
    finally:
        locked.chmod(0o600)


def test_a_kind_with_no_reader_is_skipped_without_being_opened(tmp_path, monkeypatch):
    (tmp_path / "clip.mov").write_bytes(b"\x00" * 16)
    (tmp_path / "noext").write_bytes(b"a" * (files.TEXT_SNIFF_MAX_BYTES + 1))
    opened = []
    monkeypatch.setattr(Path, "read_bytes", lambda self: opened.append(self.name) or b"")
    assert files.read(tmp_path / "clip.mov").skipped == "no text reader for this kind of file"
    assert files.read(tmp_path / "noext").skipped == "no text reader for this kind of file"
    assert opened == []


def _zip_bytes(entries) -> bytes:
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data, _ in entries:
            z.writestr(name, data)
    out = bytearray(buf.getvalue())
    # zipfile clears the encryption flag when it writes, so it's set in the headers afterwards
    for name, _, encrypted in entries:
        if encrypted:
            raw = name.encode()
            for sig, flag_at, name_at in ((b"PK\x03\x04", 6, 30), (b"PK\x01\x02", 8, 46)):
                i = 0
                while (i := out.find(sig, i)) != -1:
                    if out[i + name_at : i + name_at + len(raw)] == raw:
                        out[i + flag_at] |= 0x1
                    i += 4
    return bytes(out)


def test_a_zip_is_read_file_by_file(folder):
    inner = _zip_bytes([("deep/note.txt", b"Call Ada Okonkwo-Fernsby.", False)])
    data = _zip_bytes(
        [
            ("forms/form.xlsx", (folder / "form.xlsx").read_bytes(), False),
            ("note.txt", TEXT.encode(), False),
            ("clip.mov", b"\x00\x00", False),
            ("__MACOSX/._note.txt", b"junk", False),
            (".DS_Store", b"junk", False),
            ("locked.txt", b"secret", True),
            ("inner.zip", inner, False),
        ]
    )
    doc = files.read_bytes("bundle.zip", data)
    assert doc.kind == "zip" and doc.skipped == ""
    locations = [s.location for s in doc.segments]
    assert locations[:2] == ["forms/form.xlsx 'Sheet'!A1", "forms/form.xlsx 'Sheet'!B1"]
    assert "note.txt text" in locations and "inner.zip deep/note.txt text" in locations
    texts = [s.text for s in doc.segments]
    assert doc.numbers_from_dates == [texts.index("35799726775")]
    assert dict(doc.skipped_parts) == {
        "clip.mov": "no text reader for this kind of file",
        "locked.txt": "encrypted",
        "__MACOSX/._note.txt": "a hidden or macOS copy file, not opened",
        ".DS_Store": "a hidden or macOS copy file, not opened",
    }
    assert files.read_bytes("bundle.zip", data).segments == doc.segments
    (folder / "bundle.zip").write_bytes(data)
    assert files.read(folder / "bundle.zip").segments == doc.segments


def test_zip_paths_with_dots_are_resolved_and_every_dropped_file_is_listed():
    from redact import files

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a/../.env", "Kemi Arvelo")
        z.writestr("./b/../note.txt", "Ada Okoro")
        z.writestr("../../up.txt", "Tunde Bello")
        z.writestr("__MACOSX/._note.txt", "x")
    doc = files.read_bytes("case.zip", buf.getvalue())
    assert sorted(s.location.split()[0] for s in doc.segments) == ["note.txt", "up.txt"]
    assert sorted(doc.skipped_parts) == [
        (".env", "a hidden or macOS copy file, not opened"),
        ("__MACOSX/._note.txt", "a hidden or macOS copy file, not opened"),
    ]


def test_a_zip_with_no_text_is_skipped_with_its_reason():
    doc = files.read_bytes("photos.zip", _zip_bytes([("a.png", b"\x89PNG", False)]))
    assert doc.segments == [] and doc.skipped == "no file in the zip has text the redactor can read"
    assert files.read_bytes("broken.zip", b"not a zip").skipped == "couldn't be read (BadZipFile)"


def test_zip_limits_stop_a_crafted_zip(monkeypatch):
    monkeypatch.setattr(files, "FILE_MAX_BYTES", 10)
    doc = files.read_bytes("big.zip", _zip_bytes([("big.txt", b"x" * 11, False), ("ok.txt", b"Hello", False)]))
    assert dict(doc.skipped_parts) == {"big.txt": "too large to read: over 1e-05 MB"}
    assert [s.text for s in doc.segments] == ["Hello"]
    monkeypatch.setattr(files, "FILE_MAX_BYTES", 100_000_000)
    monkeypatch.setattr(files, "ZIP_MAX_FILES", 1)
    doc = files.read_bytes("many.zip", _zip_bytes([("a.txt", b"A", False), ("b.txt", b"B", False)]))
    assert [s.text for s in doc.segments] == ["A"]
    assert doc.skipped_parts == [("1 more file", "not opened: more than 1 files in the zip")]
    monkeypatch.setattr(files, "ZIP_MAX_FILES", 500)
    nested = _zip_bytes([("c.txt", b"C", False)])
    for _ in range(3):
        nested = _zip_bytes([("n.zip", nested, False)])
    doc = files.read_bytes("nested.zip", nested)
    assert (
        doc.segments == []
        and ("n.zip n.zip", "a zip inside a zip inside a zip, which isn't opened") in doc.skipped_parts
    )


def _letter_by_letter(lines: list[list[str]]) -> bytes:
    """A page drawn the way Google Docs exports one: the page flipped and scaled, each word in its own text block,
    each letter placed with its own Td. pypdf reads each word of such a page on its own line."""
    out = ["1 0 0 -1 0 792 cm q 0.75 0 0 0.75 72 72 cm"]
    for row, words in enumerate(lines):
        x = 0.0
        for w in words:
            out.append(f"BT /F1 17.333334 Tf 1 0 0 -1 {x:.4f} {30 * row + 0.567} Tm")
            out += [("0 -15.69 Td " if k == 0 else "10.4 0 Td ") + f"({ch}) Tj" for k, ch in enumerate(w)]
            out.append("ET")
            x += 10.4 * len(w) + 5
    return " ".join([*out, "Q"]).encode()


def test_a_pdf_drawn_letter_by_letter_keeps_each_line_whole(tmp_path):
    _pdf(tmp_path / "words.pdf", "", _letter_by_letter([["Director:", "Ada", "Okonkwo-Fernsby"]]), font="Courier")
    doc = files.read(tmp_path / "words.pdf")
    pages = [s for s in doc.segments if s.location.startswith("p.")]
    assert [s.location for s in pages] == ["p. 1"]
    assert pages[0].text.split("\n")[0] == "Director: Ada Okonkwo-Fernsby"


def test_pdf_line_ends_and_line_end_hyphens():
    assert files._pdf_text("Kestrel\ufffe\r\nmoor\rPayouts\nLtd") == "Kestrelmoor\nPayouts\nLtd"
    assert files._pdf_text("Quill\ufffe\nfeather Okonkwo-\r\nFernsby") == "Quillfeather Okonkwo-\nFernsby"
    assert files._pdf_text("end\ufffe") == "end-"
    assert files._pdf_text("x\ufffe\n\ny") == "x-\n\ny"  # a blank line after it: two paragraphs
    assert files._pdf_text("UK\ufffe\r\norigin goods") == "UK-\norigin goods"
    assert files._pdf_text("COVID\ufffe\n19 and Ab\ufffe\nCd") == "COVID-\n19 and Ab-\nCd"
    assert files._pdf_text("\ufffe\nstart") == "-\nstart"
    assert files._pdf_text("x\ufffe\ufffe\ny") == "xy"
    assert files._pdf_text("a\ufffe\nb\ufffe\nc") == "abc"  # one character between two marks
    assert files._pdf_text("in\ufffe\nt\ufffe\ner") == "inter"
    for raw in (
        "a\ufffe\nb\ufffe\nc",
        "in\ufffe\nt\ufffe\ner",
        "\ufffe\ufffe",
        "x\ufffe\ny\ufffe",
        "\ufffe\na\ufffe\n",
    ):
        assert "\ufffe" not in files._pdf_text(raw)


def test_a_missing_reader_fails_the_run(tmp_path, monkeypatch):
    import builtins

    real = builtins.__import__

    def no_pdfium(name, *args, **kwargs):
        if name == "pypdfium2":
            raise ModuleNotFoundError("No module named 'pypdfium2'")
        return real(name, *args, **kwargs)

    _pdf(tmp_path / "letter.pdf", "Director: Ada Okonkwo-Fernsby")
    monkeypatch.setattr(builtins, "__import__", no_pdfium)
    with pytest.raises(ModuleNotFoundError):
        files.read(tmp_path / "letter.pdf")


def _zip_lying_size(name: str, body: bytes, size: int) -> bytes:
    """A zip whose headers give `size` as the file's size, when the body is longer."""
    import struct

    out = bytearray(_zip_bytes([(name, body, False)]))
    for sig, at in ((b"PK\x03\x04", 22), (b"PK\x01\x02", 24)):
        i = out.find(sig)
        out[i + at : i + at + 4] = struct.pack("<I", size)
    return bytes(out)


def test_zip_size_limits_hold_for_each_file_and_for_all(monkeypatch):
    monkeypatch.setattr(files, "FILE_MAX_BYTES", 300)
    monkeypatch.setattr(files, "ZIP_MAX_TOTAL_BYTES", 1000)
    doc = files.read_bytes("sum.zip", _zip_bytes([(f"{n}.txt", b"a" * 400, False) for n in range(3)]))
    assert dict(doc.skipped_parts) == {f"{n}.txt": "too large to read: over 0.0003 MB" for n in range(3)}
    monkeypatch.setattr(files, "FILE_MAX_BYTES", 500)
    doc = files.read_bytes("sum.zip", _zip_bytes([(f"{n}.txt", b"a" * 400, False) for n in range(3)]))
    assert len(doc.segments) == 2 and doc.skipped_parts == [("2.txt", "too large to open")]
    # a header that gives a small size can't get a large body read
    doc = files.read_bytes("lie.zip", _zip_lying_size("big.txt", b"a" * 900, 5))
    assert doc.segments == [] and doc.skipped_parts == [("big.txt", "couldn't be read (BadZipFile)")]
    # zipfile itself stops at the header's size; the reader's own check is for a zip library that doesn't
    lying = _zip_lying_size("big.txt", b"a" * 900, 5)
    real_open = zipfile.ZipFile.open
    monkeypatch.setattr(zipfile.ZipFile, "open", lambda self, info, *a, **k: io.BytesIO(b"a" * 900))
    doc = files.read_bytes("lie.zip", lying)
    monkeypatch.setattr(zipfile.ZipFile, "open", real_open)
    assert doc.segments == [] and doc.skipped_parts == [("big.txt", "too large to open")]


def test_the_size_limits_are_as_set():
    assert (files.FILE_MAX_BYTES, files.SHEET_MAX_BYTES, files.ZIP_MAX_BYTES) == (100_000_000, 50_000_000, 300_000_000)
    assert (files.ZIP_MAX_TOTAL_BYTES, files.ZIP_MAX_ENTRIES, files.ZIP_MAX_FILES) == (300_000_000, 5_000, 500)


def test_a_file_over_its_limit_is_skipped_before_it_is_read(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "FILE_MAX_BYTES", 100)
    monkeypatch.setattr(files, "SHEET_MAX_BYTES", 50)
    monkeypatch.setattr(files, "ZIP_MAX_BYTES", 300)
    for name, size in (("note.txt", 101), ("scan.pdf", 101), ("book.xlsx", 51), ("pack.zip", 301)):
        (tmp_path / name).write_bytes(b"a" * size)
    real = Path.read_bytes
    opened = []
    monkeypatch.setattr(Path, "read_bytes", lambda self: opened.append(self.name) or real(self))
    assert files.read(tmp_path / "note.txt").skipped == "too large to read: over 0.0001 MB"
    assert files.read(tmp_path / "scan.pdf").skipped == "too large to read: over 0.0001 MB"
    assert files.read(tmp_path / "book.xlsx").skipped == "too large to read: over 5e-05 MB"
    assert files.read(tmp_path / "pack.zip").skipped == "too large to read: over 0.0003 MB"
    assert opened == []
    (tmp_path / "ok.txt").write_bytes(b"a" * 100)
    assert files.read(tmp_path / "ok.txt").segments[0].text == "a" * 100 and opened == ["ok.txt"]


def test_an_upload_over_its_limit_is_skipped(monkeypatch):
    monkeypatch.setattr(files, "FILE_MAX_BYTES", 100)
    monkeypatch.setattr(files, "SHEET_MAX_BYTES", 50)
    monkeypatch.setattr(files, "ZIP_MAX_BYTES", 300)
    assert files.read_bytes("note.txt", b"a" * 101).skipped.startswith("too large to read")
    assert files.read_bytes("book.xlsx", b"a" * 51).skipped.startswith("too large to read")
    zipped = _zip_bytes([("a.txt", b"A" * 90, False)])
    assert len(zipped) > 100 and files.read_bytes("pack.zip", zipped).segments[0].text == "A" * 90
    monkeypatch.setattr(files, "ZIP_MAX_BYTES", len(zipped) - 1)
    assert files.read_bytes("pack.zip", zipped).skipped.startswith("too large to read")


def test_an_excel_file_in_a_zip_has_the_excel_limit(monkeypatch):
    monkeypatch.setattr(files, "SHEET_MAX_BYTES", 50)
    doc = files.read_bytes("pack.zip", _zip_bytes([("book.xlsx", b"a" * 51, False), ("ok.txt", b"Hi", False)]))
    assert doc.skipped_parts == [("book.xlsx", "too large to read: over 5e-05 MB")]


def test_a_zip_listing_too_many_entries_is_not_opened(monkeypatch):
    zipped = _zip_bytes([(f"{n}.txt", b"x", False) for n in range(3)])
    assert files._zip_entries(zipped) == 3
    monkeypatch.setattr(files, "ZIP_MAX_ENTRIES", 2)
    monkeypatch.setattr(zipfile, "ZipFile", lambda *a, **k: pytest.fail("the list was parsed"))
    doc = files.read_bytes("many.zip", zipped)
    assert doc.segments == [] and doc.skipped == "not opened: it lists 3 entries, more than 2"


def test_a_zip64_entry_count_is_read_from_its_zip64_record():
    import struct

    zipped = bytearray(_zip_bytes([("a.txt", b"x", False)]))
    end = zipped.rfind(b"PK\x05\x06")
    zipped[end + 8 : end + 12] = b"\xff\xff\xff\xff"  # both counts say "see the ZIP64 record"
    record = struct.pack("<4sQHHIIQQQQ", b"PK\x06\x06", 44, 45, 45, 0, 0, 9_000, 9_000, 0, 0)
    locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, end, 1)
    data = bytes(zipped[:end]) + record + locator + bytes(zipped[end:])
    assert files._zip_entries(data) == 9_000
    assert files._zip_entries(b"stub" * 10 + data) == 9_000  # bytes before the zip move every offset
    assert files._zip_entries(b"PK" + bytes(10)) is None


def test_nested_zips_share_one_budget(monkeypatch):
    # 10 inner zips of 4 files each: every level draws on the same total, so nesting can't multiply it
    monkeypatch.setattr(files, "FILE_MAX_BYTES", 2000)
    monkeypatch.setattr(files, "ZIP_MAX_TOTAL_BYTES", 2000)
    inner = _zip_bytes([(f"{n}.txt", b"a" * 250, False) for n in range(4)])
    doc = files.read_bytes("bomb.zip", _zip_bytes([(f"{n}.zip", inner, False) for n in range(10)]))
    assert sum(len(s.text) for s in doc.segments) <= 2000 and doc.skipped_parts
    monkeypatch.setattr(files, "ZIP_MAX_TOTAL_BYTES", 10**9)
    monkeypatch.setattr(files, "ZIP_MAX_FILES", 12)
    doc = files.read_bytes("bomb.zip", _zip_bytes([(f"{n}.zip", inner, False) for n in range(10)]))
    # 0.zip and its 4, 1.zip and its 4, 2.zip and 1 of its files: 12
    assert len(doc.segments) == 9 and ("7 more files", "not opened: more than 12 files in the zip") in doc.skipped_parts
    assert ("2.zip 3 more files", "not opened: more than 12 files in the zip") in doc.skipped_parts


def test_a_damaged_file_in_a_zip_loses_only_itself():
    good = _zip_bytes([("bad.txt", b"Hello there", False), ("ok.txt", b"Fine", False)])
    data = bytearray(good)
    data[data.find(b"Hello")] ^= 0x01  # the stored body no longer matches its CRC
    doc = files.read_bytes("crc.zip", bytes(data))
    assert [s.text for s in doc.segments] == ["Fine"] and doc.skipped_parts == [
        ("bad.txt", "couldn't be read (BadZipFile)")
    ]
    doc = files.read_bytes("outer.zip", _zip_bytes([("crc.zip", bytes(data), False)]))
    assert [s.text for s in doc.segments] == ["Fine"]


def test_a_zip_counts_numbers_read_from_dates_from_its_own_start(folder):
    data = _zip_bytes([("note.txt", b"First", False), ("form.xlsx", (folder / "form.xlsx").read_bytes(), False)])
    doc = files.read_bytes("two.zip", data)
    texts = [s.text for s in doc.segments]
    assert texts[0] == "First" and doc.numbers_from_dates == [texts.index("35799726775")]


def test_the_url_label_type_exists():
    assert labels.TYPES["url"] == "Website or handle"


def _google_docs_pdf(path: Path, **kw) -> bytes:
    _pdf(path, "", _letter_by_letter([["Director:", "Ada", "Okonkwo-Fernsby"]]), font="Courier", **kw)
    return path.read_bytes()


def _old_hash(data: bytes, title: str = "") -> str:
    # the old reader: metadata first, then each page pypdf reads with text
    return labels.text_hash(([title] if title else []) + [t for t in files.earlier_pdf_pages(data) if t.strip()])


def test_labels_made_on_the_old_pdf_reading_are_spotted(tmp_path, monkeypatch):
    data = _google_docs_pdf(tmp_path / "words.pdf")
    ft = labels.read_for_labels("words.pdf", data)
    old = _old_hash(data)
    assert old != ft.text_sha and "\n" in files.earlier_pdf_pages(data)[0].strip()
    assert labels.on_old_pdf_reading({"text_sha256": old}, ft, "words.pdf", data)
    assert labels.on_old_pdf_reading({"text_sha256": old}, ft, "A.PDF", data)
    assert not labels.on_old_pdf_reading({"text_sha256": "0" * 64}, ft, "words.pdf", data)
    assert not labels.on_old_pdf_reading({"text_sha256": old}, ft, "words.txt", data)
    assert labels.usable_labels({"text_sha256": old, "labels": []}, ft) is None
    # pypdf reads the file only when a record fits neither hash
    calls = []
    monkeypatch.setattr(files, "earlier_pdf_pages", lambda d: calls.append(1) or [])
    assert not labels.on_old_pdf_reading({}, ft, "words.pdf", data)
    assert not labels.on_old_pdf_reading({"text_sha256": ft.text_sha}, ft, "words.pdf", data)
    assert calls == []


def test_a_pdf_both_readers_read_alike_has_no_old_reading(tmp_path):
    _pdf(tmp_path / "plain.pdf", "Director: Ada Okonkwo-Fernsby")
    data = (tmp_path / "plain.pdf").read_bytes()
    ft = labels.read_for_labels("plain.pdf", data)
    assert _old_hash(data) == ft.text_sha
    assert labels.usable_labels({"text_sha256": ft.text_sha, "labels": []}, ft) == []
    assert not labels.on_old_pdf_reading({"text_sha256": ft.text_sha}, ft, "plain.pdf", data)


def test_the_old_reading_counts_metadata_and_skips_blank_pages(tmp_path):
    data = _google_docs_pdf(tmp_path / "titled.pdf", title="Payout policy", blank_page=True)
    ft = labels.read_for_labels("titled.pdf", data)
    assert [loc for loc, _ in ft.segments] == ["metadata", "p. 1"]
    old = _old_hash(data, title="Payout policy")
    assert labels.on_old_pdf_reading({"text_sha256": old}, ft, "titled.pdf", data)
    assert not labels.on_old_pdf_reading({"text_sha256": _old_hash(data)}, ft, "titled.pdf", data)
    with_blank = labels.text_hash(["Payout policy", *files.earlier_pdf_pages(data)])
    assert not labels.on_old_pdf_reading({"text_sha256": with_blank}, ft, "titled.pdf", data)


def test_an_unreadable_old_reading_is_no_hint_and_no_error(tmp_path, monkeypatch):
    from pypdf.errors import PdfReadError

    data = _google_docs_pdf(tmp_path / "words.pdf")
    ft = labels.read_for_labels("words.pdf", data)

    def broken(d):
        raise PdfReadError("bad")

    monkeypatch.setattr(files, "earlier_pdf_pages", broken)
    assert labels.old_pdf_text_hash("words.pdf", data, ft) == ""
    assert not labels.on_old_pdf_reading({"text_sha256": "1" * 64}, ft, "words.pdf", data)
    monkeypatch.setattr(files, "earlier_pdf_pages", lambda d: (_ for _ in ()).throw(MemoryError()))
    with pytest.raises(MemoryError):
        labels.old_pdf_text_hash("words.pdf", data, ft)


def _png_header(width: int, height: int) -> bytes:
    import struct
    import zlib

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr))


def _blank_pdf(pages: int) -> bytes:
    from pypdf import PdfWriter

    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(width=100, height=100)
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


def _have_ocr() -> bool:
    try:
        files._tesseract()
    except files.OcrMissing:
        return False
    return True


needs_ocr = pytest.mark.skipif(not _have_ocr(), reason="tesseract isn't installed")


def _scan(lines, mode="L"):
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new(mode, (1400, 90 * len(lines) + 60), 255 if mode == "L" else (255, 255, 255))
    draw = ImageDraw.Draw(img)
    for n, line in enumerate(lines):
        draw.text((40, 40 + 90 * n), line, font=ImageFont.load_default(size=40), fill=0)
    return img


@needs_ocr
@pytest.mark.parametrize("kind", ["PNG", "JPEG", "TIFF", "BMP"])
def test_an_image_is_read_with_ocr(tmp_path, kind):
    pytest.importorskip("PIL")
    buf = io.BytesIO()
    _scan(["Director: Ada Okonkwo-Fernsby", "Telephone +44 20 7946 0123"]).save(buf, kind)
    name = f"scan.{kind.lower()}"
    (tmp_path / name).write_bytes(buf.getvalue())
    doc = files.read(tmp_path / name)
    assert doc.kind == "image" and [s.location for s in doc.segments] == ["image"]
    assert "Ada Okonkwo-Fernsby" in doc.segments[0].text and "7946 0123" in doc.segments[0].text
    assert files.read(tmp_path / name).segments == doc.segments  # the same every time


@needs_ocr
def test_a_blank_image_is_skipped_with_its_reason():
    pytest.importorskip("PIL")
    buf = io.BytesIO()
    _scan([""]).save(buf, "PNG")
    assert files.read_bytes("blank.png", buf.getvalue()).skipped == "no text found in the image"


@needs_ocr
def test_a_scanned_pdf_page_is_read_from_its_image(tmp_path):
    pytest.importorskip("PIL")
    pages = [_scan(["Director: Ada Okonkwo-Fernsby"]).convert("RGB"), _scan(["Kemi Balogun-Arvelo"]).convert("RGB")]
    buf = io.BytesIO()
    pages[0].save(buf, "PDF", resolution=150, save_all=True, append_images=pages[1:])
    doc = files.read_bytes("scan.pdf", buf.getvalue())
    scanned = [s for s in doc.segments if s.location.startswith("p.")]
    assert [s.location for s in scanned] == ["p. 1, scanned", "p. 2, scanned"]
    assert "Ada Okonkwo-Fernsby" in scanned[0].text and "Balogun-Arvelo" in scanned[1].text


@needs_ocr
def test_a_pdf_reads_text_pages_as_text_and_only_blank_ones_with_ocr(tmp_path, monkeypatch):
    _pdf(tmp_path / "letter.pdf", "Director: Ada Okonkwo-Fernsby", blank_page=True)
    seen = []
    monkeypatch.setattr(
        files, "_pdf_scans", lambda data, numbers, budget: seen.append(numbers) or [("", "") for _ in numbers]
    )
    doc = files.read(tmp_path / "letter.pdf")
    assert seen == [[2]] and [s.location for s in doc.segments] == ["p. 1"]


def test_scanned_pages_are_capped(tmp_path, monkeypatch):
    _pdf(tmp_path / "blank.pdf", "", stream=b" ", blank_page=True)
    seen = []
    monkeypatch.setattr(files, "OCR_MAX_PAGES", 1)
    monkeypatch.setattr(
        files, "_pdf_scans", lambda data, numbers, budget: seen.append(numbers) or [("", "") for _ in numbers]
    )
    doc = files.read(tmp_path / "blank.pdf")
    assert seen == [[1]] and doc.skipped == "no text found, on the page or in its images"


def test_ocr_without_tesseract_fails_the_run(monkeypatch):
    monkeypatch.delenv("OE_TESSERACT", raising=False)
    monkeypatch.setattr(files.shutil, "which", lambda name: None)
    monkeypatch.setattr(files, "TESSERACT_PLACES", ())
    with pytest.raises(files.OcrMissing):
        files.read_bytes("scan.png", b"\x89PNG\r\n\x1a\n")
    with pytest.raises(ImportError):
        files.read_bytes("bundle.zip", _zip_bytes([("scan.png", b"\x89PNG\r\n\x1a\n", False)]))


def test_ocr_limits_and_failures(monkeypatch):
    monkeypatch.setattr(files, "OCR_MAX_IMAGE_BYTES", 10)
    assert files.read_bytes("big.png", b"x" * 11).skipped == "too large to read"
    monkeypatch.setattr(files, "OCR_MAX_IMAGE_BYTES", 50_000_000)
    monkeypatch.setattr(files, "_tesseract", lambda: "/usr/bin/false")
    assert files.read_bytes("odd.png", b"x").skipped == "couldn't read the image's size"
    assert files.read_bytes("bad.png", _png_header(10, 10)).skipped == "couldn't be read (RuntimeError)"


def test_a_grey_bitmap_becomes_a_pgm_with_its_padding_dropped():
    assert files._pgm(b"abXYcdXY", 2, 2, 4) == b"P5 2 2 255\nabcd"
    assert files._pgm(b"abcd", 2, 2, 2) == b"P5 2 2 255\nabcd"


@pytest.mark.parametrize(
    "fmt, opts", [("PNG", {}), ("GIF", {}), ("BMP", {}), ("JPEG", {}), ("WEBP", {}), ("WEBP", {"lossless": True})]
)
def test_an_image_size_is_read_from_its_header(fmt, opts):
    img = _scan(["x"], mode="RGB").resize((123, 45))
    out = io.BytesIO()
    img.save(out, fmt, **opts)
    assert files._image_size(out.getvalue()) == (123, 45)


def test_a_small_file_holding_a_huge_picture_isnt_decoded(monkeypatch):
    png = _png_header(60_000, 60_000)
    monkeypatch.setattr(files, "_ocr", lambda *a, **k: pytest.fail("decoded a huge image"))
    assert files.read_bytes("bomb.png", png).skipped == "too large to read"
    assert files._image_size(b"\xff\xd8\xff") is None and files._image_size(b"II*\x00") is None


def test_a_huge_scanned_page_is_drawn_smaller(tmp_path, monkeypatch):
    from pypdf import PdfWriter

    w = PdfWriter()
    w.add_blank_page(width=14_400, height=14_400)
    out = io.BytesIO()
    w.write(out)
    seen = []
    monkeypatch.setattr(files, "OCR_MAX_PIXELS", 1_000_000)
    monkeypatch.setattr(files, "_ocr", lambda image, seconds=0: seen.append(image.split(b"\n", 1)[0]) or "")
    files.read_bytes("big.pdf", out.getvalue())
    width, height = (int(x) for x in seen[0].split()[1:3])
    assert width * height <= 1_000_000 and width > 900


def test_a_pdf_stops_reading_scans_when_its_time_runs_out(monkeypatch):
    from pypdf import PdfWriter

    w = PdfWriter()
    for _ in range(3):
        w.add_blank_page(width=100, height=100)
    out = io.BytesIO()
    w.write(out)
    calls = []
    monkeypatch.setattr(files, "_ocr", lambda image, seconds=0: calls.append(seconds) or "Read")
    monkeypatch.setattr(files, "OCR_DOC_SECONDS", 0)
    assert files.read_bytes("slow.pdf", out.getvalue()).skipped and calls == []
    monkeypatch.setattr(files, "OCR_DOC_SECONDS", 600)
    doc = files.read_bytes("ok.pdf", out.getvalue())
    assert [s.location for s in doc.segments if s.location != "metadata"] == [
        "p. 1, scanned",
        "p. 2, scanned",
        "p. 3, scanned",
    ]
    assert all(0 < s <= files.OCR_SECONDS for s in calls)


def test_keep_types_are_label_types_the_redactor_should_leave():
    assert labels.KEEP <= set(labels.TYPES) and labels.KEEP == {"regulator", "institution", "provider", "currency"}
    assert labels.check_labels({"labels": [{"segment": 0, "start": 0, "end": 3, "type": "regulator"}]}, [5])


class _Done:
    def __init__(self, stdout=b"Read"):
        self.returncode, self.stdout = 0, stdout


def test_tesseract_runs_on_one_thread_with_a_time_limit_and_no_form_feeds(monkeypatch):
    calls = []
    monkeypatch.setattr(files, "_tesseract", lambda: "/usr/bin/true")
    monkeypatch.setattr(files.subprocess, "run", lambda args, **kw: calls.append(kw) or _Done(b"one\fTwo\f"))
    assert files._ocr(b"image", 7) == "oneTwo"
    assert calls[0]["timeout"] == 7 and calls[0]["env"]["OMP_THREAD_LIMIT"] == "1"
    assert "shell" not in calls[0] and "preexec_fn" not in calls[0]
    assert calls[0]["env"]["OE_OCR_KB"] == str(files.OCR_MAX_MEMORY // 1024)


def test_tesseract_starts_under_a_memory_limit_with_its_arguments_kept_apart(monkeypatch):
    args = []
    monkeypatch.setattr(files, "_tesseract", lambda: "/opt/odd place/tesseract")
    monkeypatch.setattr(files.subprocess, "run", lambda a, **kw: args.append(a) or _Done())
    files._ocr(b"image")
    assert args[0][:4] == ["/bin/sh", "-c", files._LIMITED, "/opt/odd place/tesseract"]
    assert "ulimit -v" in files._LIMITED and '"$OE_OCR_KB"' in files._LIMITED and "odd" not in files._LIMITED


def test_the_memory_limit_wrapper_runs_the_program_it_names(tmp_path):
    out = files.subprocess.run(
        ["/bin/sh", "-c", files._LIMITED, "/bin/echo", "kept", "apart"],
        capture_output=True,
        env={**os.environ, "OE_OCR_KB": "3000000"},
        check=True,
    )
    assert out.stdout == b"kept apart\n"


def test_a_page_gets_only_the_time_the_pdf_has_left(monkeypatch):
    seconds = []
    monkeypatch.setattr(files, "_ocr", lambda image, s=0: seconds.append(s) or "Read")
    monkeypatch.setattr(files, "OCR_DOC_SECONDS", 30)
    files.read_bytes("short.pdf", _blank_pdf(1))
    assert 25 < seconds[0] <= 30


def test_one_slow_page_loses_only_itself_and_says_so(monkeypatch):
    def slow(image, s=0):
        if slow.n == 0:
            slow.n += 1
            raise files.subprocess.TimeoutExpired("tesseract", s)
        return "Read"

    slow.n = 0
    monkeypatch.setattr(files, "_ocr", slow)
    doc = files.read_bytes("two.pdf", _blank_pdf(2))
    assert [s.location for s in doc.segments if s.location != "metadata"] == ["p. 2, scanned"]
    assert doc.skipped_parts == [("p. 1", "not read: the page took too long")]


def test_pages_not_read_are_listed_when_time_or_the_page_cap_runs_out(monkeypatch):
    monkeypatch.setattr(files, "_ocr", lambda image, s=0: "Read")
    monkeypatch.setattr(files, "OCR_MAX_PAGES", 1)
    doc = files.read_bytes("three.pdf", _blank_pdf(3))
    assert doc.skipped_parts == [("2 scanned pages", "more than 1 to read")]
    monkeypatch.setattr(files, "OCR_MAX_PAGES", 100)
    monkeypatch.setattr(files, "OCR_DOC_SECONDS", 0)
    doc = files.read_bytes("three.pdf", _blank_pdf(3))
    assert doc.skipped_parts == [("p. 1, p. 2, p. 3", "not read: OCR time ran out")]


def test_a_zip_shares_one_ocr_deadline_across_its_images(monkeypatch):
    seconds, clock = [], [1000.0]
    monkeypatch.setattr(files, "OCR_DOC_SECONDS", 30)
    monkeypatch.setattr(files.time, "monotonic", lambda: clock[0])

    def ocr(image, s=0):  # each image takes 20 s of the zip's 30
        seconds.append(s)
        clock[0] += 20
        return "Read"

    monkeypatch.setattr(files, "_ocr", ocr)
    members = [(f"{n}.png", _png_header(10, 10) + bytes([n]), False) for n in range(3)]
    doc = files.read_bytes("pics.zip", _zip_bytes(members))
    assert seconds == [30, 10] and ("2.png", "not read: OCR time ran out") in doc.skipped_parts


def test_tesseract_in_a_fixed_place_wins_over_one_on_path(tmp_path, monkeypatch):
    early, fixed = tmp_path / "early", tmp_path / "fixed"
    early.mkdir()
    (early / "tesseract").write_text("#!/bin/sh\n")
    (early / "tesseract").chmod(0o755)
    fixed.write_text("")
    monkeypatch.delenv("OE_TESSERACT", raising=False)
    monkeypatch.setenv("PATH", f"{early}:{os.environ['PATH']}")
    monkeypatch.setattr(files, "TESSERACT_PLACES", (str(fixed),))
    assert files._tesseract() == str(fixed)


def test_header_sizes_for_crafted_and_unusual_images():
    import struct

    # a GIF whose screen says 1x1 but whose first frame is 20000x20000
    gif = b"GIF89a" + struct.pack("<HHBBB", 1, 1, 0, 0, 0)
    gif += b"\x21\xf9\x04\x00\x00\x00\x00\x00" + b"\x2c" + struct.pack("<HHHHB", 0, 0, 20_000, 20_000, 0)
    assert files._image_size(gif) == (20_000, 20_000)
    assert files.read_bytes("frame.gif", gif).skipped == "too large to read"
    # a group-4 TIFF's first directory: 20000x20000, as LONG and as SHORT values
    for kind, fmt in ((4, "<HHII"), (3, "<HHIHH")):
        vals = (20_000,) if kind == 4 else (20_000, 0)
        entries = b"".join(struct.pack(fmt, tag, kind, 1, *vals) for tag in (256, 257))
        tiff = b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", 2) + entries + b"\x00" * 4
        assert files._image_size(tiff) == (20_000, 20_000)
        assert files.read_bytes("fax.tif", tiff).skipped == "too large to read"
    assert files.read_bytes("odd.tif", b"II*\x00\x08\x00\x00\x00\x00\x00").skipped == "couldn't read the image's size"
    # a WebP VP8X canvas stores width and height less one
    vp8x = b"RIFF\x00\x00\x00\x00WEBPVP8X" + b"\x00" * 8 + (99).to_bytes(3, "little") + (49).to_bytes(3, "little")
    assert files._image_size(vp8x) == (100, 50)
    # a top-down BMP gives a negative height
    bmp = b"BM" + b"\x00" * 16 + struct.pack("<ii", 64, -32)
    assert files._image_size(bmp) == (64, 32)
    # a JPEG with a Huffman table (DHT, 0xC4) before its frame header
    dht = b"\xff\xc4" + struct.pack(">H", 5) + b"\x00\x10\x20"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, 480, 640, 1) + b"\x01\x11\x00"
    assert files._image_size(b"\xff\xd8" + dht + sof + b"\xff\xd9") == (640, 480)


def _tiff(order: str, pages, kind: int = 4) -> bytes:
    """A TIFF holding only each page's directory: ImageWidth and ImageLength, as LONG (4) or SHORT (3) values."""
    import struct

    e = "<" if order == "II" else ">"
    out = bytearray(order.encode() + struct.pack(e + "H", 42) + struct.pack(e + "I", 8))
    for n, (width, height) in enumerate(pages):
        at = len(out)
        entries = b""
        for tag, value in ((256, width), (257, height)):
            field = struct.pack(e + "HH", value, 0) if kind == 3 else struct.pack(e + "I", value)
            entries += struct.pack(e + "HHI", tag, kind, 1) + field
        next_at = at + 2 + len(entries) + 4 if n + 1 < len(pages) else 0
        out += struct.pack(e + "H", 2) + entries + struct.pack(e + "I", next_at)
    return bytes(out)


@pytest.mark.parametrize("order", ["II", "MM"])
@pytest.mark.parametrize("kind", [3, 4])
def test_a_tiff_is_sized_by_its_largest_page_in_either_byte_order(order, kind):
    assert files._image_size(_tiff(order, [(300, 200)], kind)) == (300, 200)
    bomb = _tiff(order, [(300, 200), (20_000, 20_000)], kind)
    assert files._image_size(bomb) == (20_000, 20_000)
    assert files.read_bytes("pages.tif", bomb).skipped == "too large to read"


def test_a_tiff_with_too_many_pages_or_a_loop_isnt_read(monkeypatch):
    monkeypatch.setattr(files, "TIFF_MAX_PAGES", 2)
    assert files._image_size(_tiff("II", [(10, 10)] * 3)) is None
    loop = bytearray(_tiff("II", [(10, 10), (10, 10)]))
    loop[-4:] = (8).to_bytes(4, "little")  # the last directory points back to the first
    monkeypatch.setattr(files, "TIFF_MAX_PAGES", 10**9)  # only the loop guard can stop it now
    result = []
    worker = threading.Thread(target=lambda: result.append(files._image_size(bytes(loop))), daemon=True)
    worker.start()
    worker.join(timeout=5)  # a missing guard fails here, never hangs the suite
    assert not worker.is_alive() and result == [None]


def test_a_tiff_that_ends_inside_its_next_page_pointer_isnt_read():
    assert files._image_size(_tiff("II", [(10, 10)])[:-2]) is None
    assert files._image_size(_tiff("MM", [(10, 10)])[:-2]) is None


def test_one_slow_image_in_a_zip_loses_only_itself(monkeypatch):
    def ocr(image, s=0):
        if image.endswith(b"\x00"):
            raise files.subprocess.TimeoutExpired("tesseract", s)
        return "Read"

    monkeypatch.setattr(files, "_ocr", ocr)
    members = [(f"{n}.png", _png_header(10, 10) + bytes([n]), False) for n in range(2)]
    doc = files.read_bytes("pics.zip", _zip_bytes(members))
    assert [s.text for s in doc.segments] == ["Read"]
    assert doc.skipped_parts == [("0.png", "not read: the image took too long")]


@pytest.mark.parametrize("state", ["hidden", "veryHidden"])
def test_cells_on_a_hidden_sheet_are_read_and_marked(state):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    wb.active.title = "Answers"
    wb.active["A1"] = "Kemi Balogun-Arvelo"
    spare = wb.create_sheet("Spare")
    spare["A1"] = "Zed Quillfeather"
    spare.sheet_state = state
    out = io.BytesIO()
    wb.save(out)
    doc = files.read_bytes("form.xlsx", out.getvalue())
    assert [s.text for s in doc.segments] == ["Kemi Balogun-Arvelo", "Zed Quillfeather"]
    assert doc.hidden_sheet == [1]
    zipped = files.read_bytes(
        "forms.zip", _zip_bytes([("note.txt", b"Hi", False), ("form.xlsx", out.getvalue(), False)])
    )
    assert zipped.hidden_sheet == [2]


def test_a_file_with_no_extension_is_read_when_its_plain_text(tmp_path):
    from redact import files

    (tmp_path / "Attachment_1").write_text('{"emoji": "thumbs up", "version": 1}')
    doc = files.read(tmp_path / "Attachment_1")
    assert doc.kind == "text" and not doc.skipped and "thumbs up" in doc.segments[0].text
    (tmp_path / "blob").write_bytes(b"\x00\x01PK\x03\x04binary")
    assert files.read(tmp_path / "blob").skipped == "no text reader for this kind of file"
    (tmp_path / "latin").write_bytes("caf\xe9".encode("latin-1"))
    assert files.read(tmp_path / "latin").segments[0].text == "café"
    (tmp_path / "big").write_text("a" * (files.TEXT_SNIFF_MAX_BYTES + 1))
    assert files.read(tmp_path / "big").skipped
    assert files.read_bytes("Attachment_2", b"Kemi Arvelo\n").segments[0].text == "Kemi Arvelo\n"


@pytest.mark.parametrize("name", ["pipe", "pipe.txt", "pipe.pdf"])
def test_a_fifo_is_never_opened_whatever_its_name(tmp_path, name):
    import threading

    from redact import files

    fifo = tmp_path / name
    os.mkfifo(fifo)
    got = []
    t = threading.Thread(target=lambda: got.append(files.read(fifo)), daemon=True)
    t.start()
    t.join(5)
    if t.is_alive():  # opened: write to the FIFO so the reader returns, then fail
        with open(fifo, "w"):
            pass
        t.join(5)
        pytest.fail("the FIFO was opened")
    assert got[0].skipped == "not a regular file"


@pytest.mark.parametrize(
    "data",
    [
        "\ufeffKemi Arvelo, café".encode("utf-16-le"),
        "\ufeffKemi Arvelo, café".encode("utf-16-be"),
        "Kemi Arvelo, café".encode("utf-16"),
        "Kemi Arvelo, café".encode("utf-16-le"),
        "Kemi Arvelo, café".encode("utf-16-be"),
        "Kemi Arvelo, café".encode("utf-32"),
        "Kemi Arvelo, café".encode("utf-8-sig"),
        "Kemi Arvelo, café".encode("cp1252"),
    ],
)
@pytest.mark.parametrize("name", ["note.txt", "note.csv", "note"])
def test_text_is_read_in_utf16_utf32_and_windows_1252(name, data):
    from redact import files

    doc = files.read_bytes(name, data)
    assert [s.text for s in doc.segments] == ["Kemi Arvelo, café"] or name.endswith(".csv"), doc.skipped
    assert "\ufffd" not in "".join(s.text for s in doc.segments)
    if name.endswith(".csv"):
        assert "Kemi Arvelo" in " ".join(s.text for s in doc.segments)


def test_text_in_no_encoding_is_refused_never_half_read():
    from redact import files

    binary = bytes(b for i in range(200) for b in ((i * 37 + 11) % 256 or 1, 0))
    assert files.read_bytes("blob.txt", binary).skipped == "not text in an encoding the redactor reads"

    doc = files.read_bytes("note.txt", b"Kemi \x81\x00Arvelo\x00\x00")
    assert doc.skipped == "not text in an encoding the redactor reads" and not doc.segments


def test_a_sniffed_text_file_loses_its_bom_and_control_bytes_fail_it():
    from redact import files

    assert files.read_bytes("note", "\ufeffKemi Arvelo".encode()).segments[0].text == "Kemi Arvelo"
    assert files.read_bytes("del", b"abc\x7f").skipped and files.read_bytes("c1", "abc\x85".encode()).skipped


def test_a_date_cell_is_read_in_its_own_format(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    from datetime import datetime

    wb = openpyxl.Workbook()
    ws = wb.active
    formats = ["dd/mm/yyyy", "d mmmm yyyy", "yyyymmdd", "mm-dd-yyyy", "dd mm yyyy", "mmm d, yyyy"]
    formats.append("[$-409]yyyy-mm-dd;@")
    for row, fmt in enumerate(formats, 1):
        ws.cell(row, 1, date(1985, 3, 14)).number_format = fmt
    ws.cell(len(formats) + 1, 1, datetime(2026, 11, 3, 9, 30))
    wb.save(tmp_path / "dates.xlsx")
    doc = files.read(tmp_path / "dates.xlsx")
    assert [s.text for s in doc.segments] == [
        "14/03/1985",
        "14 March 1985",
        "19850314",
        "03-14-1985",
        "14 03 1985",
        "Mar 14, 1985",
        "1985-03-14",
        "2026-11-03 9:30:00",
    ]
    assert doc.dates_as_text == list(range(8))


def test_a_date_with_the_general_format_is_read_as_its_number(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    wb.active["A1"] = date(1985, 3, 14)
    wb.active["A1"].number_format = "General"
    wb.save(tmp_path / "dates.xlsx")
    doc = files.read(tmp_path / "dates.xlsx")
    assert [s.text for s in doc.segments] == ["31120"] and doc.dates_as_text == []


def test_date_text_writes_quoted_text_and_times():
    from datetime import datetime

    assert files.date_text(datetime(1985, 3, 14, 17, 5), 'dd"."mm"."yyyy hh:mm AM/PM') == "14.03.1985 05:05 PM"
    assert files.date_text(date(1985, 3, 14), "[$-809]dddd d mmm yy") == "Thursday 14 Mar 85"


def _pages_pdf(texts: list[str], catalog_last: bool = False, packed: bool = False) -> tuple[bytes, list[int]]:
    """A PDF with one page per text, and where each page's content starts. Object 1 is the catalog, 2 the page tree,
    3 the font, then each page and its content. With `catalog_last` the catalog is written at the end, as many
    writers do; with `packed` the catalog, page tree, font, and page objects are in an object stream (PDF 1.5)."""
    import zlib

    pages = [4 + 2 * i for i in range(len(texts))]
    kids = " ".join(f"{n} 0 R" for n in pages)
    dicts = {2: f"<< /Type /Pages /Kids [{kids}] /Count {len(texts)} >>", 3: "<< /Type /Font /Subtype /Type1 >>"}
    for n in pages:
        dicts[n] = f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {n + 1} 0 R "
        dicts[n] += "/Resources << /Font << /F1 3 0 R >> >> >>"
    dicts[3] = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    out, starts = bytearray(b"%PDF-1.5\n"), []

    def put(n: int, body: bytes) -> None:
        out.extend(f"{n} 0 obj\n".encode() + body + b"\nendobj\n")

    catalog = b"<< /Type /Catalog /Pages 2 0 R >>"
    if packed:
        dicts[1] = catalog.decode()
    elif not catalog_last:
        put(1, catalog)
    if packed:
        bodies = [dicts[n].encode() for n in sorted(dicts)]
        at, header = 0, []
        for n, body in zip(sorted(dicts), bodies, strict=True):
            header.append(f"{n} {at}")
            at += len(body) + 1
        first = " ".join(header).encode() + b"\n"
        raw = zlib.compress(first + b"\n".join(bodies))
        head = f"<< /Type /ObjStm /N {len(dicts)} /First {len(first)} /Filter /FlateDecode /Length {len(raw)} >>"
        put(100, head.encode() + b"\nstream\n" + raw + b"\nendstream")
    else:
        put(2, dicts[2].encode())
        put(3, dicts[3].encode())
    for n, text in zip(pages, texts, strict=True):
        if not packed:
            put(n, dicts[n].encode())
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        starts.append(len(out))
        put(n + 1, b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
    if catalog_last and not packed:
        put(1, catalog)
    out += b"xref\n0 1\n0000000000 65535 f \ntrailer\n<< /Size 101 /Root 1 0 R >>\nstartxref\n0\n%%EOF\n"
    return bytes(out), starts


PAGES = ["Larkspur intake form", "Second page of notes", "Third page closes"]


def _texts(doc) -> list[str]:
    return [s.text.strip() for s in doc.segments]


def test_a_pdf_cut_short_gives_the_pages_before_the_cut():
    data, starts = _pages_pdf(PAGES)
    doc = files.read_bytes("cut.pdf", data[: starts[2]])
    assert _texts(doc) == PAGES[:2] and not doc.skipped
    assert doc.skipped_parts == [("p. 3", "not read: the file ends early, after p. 2")]


def test_a_page_cut_through_its_content_counts_as_not_read():
    data, starts = _pages_pdf(PAGES)
    doc = files.read_bytes("cut.pdf", data[: starts[1] + 30])
    assert _texts(doc) == PAGES[:1]
    assert doc.skipped_parts == [("p. 2 to 3", "not read: the file ends early, after p. 1")]


def test_a_pdf_that_lost_only_its_end_says_so():
    data, _ = _pages_pdf(PAGES)
    doc = files.read_bytes("cut.pdf", data[: data.index(b"xref")])
    assert _texts(doc) == PAGES
    assert doc.skipped_parts == [("end of file", "missing: the file ends early, but all 3 pages were read")]


def test_a_pdf_cut_before_its_catalog_is_read():
    data, starts = _pages_pdf(PAGES, catalog_last=True)
    doc = files.read_bytes("cut.pdf", data[: starts[2]])
    assert _texts(doc) == PAGES[:2]
    assert doc.skipped_parts == [("p. 3", "not read: the file ends early, after p. 2")]


def test_a_pdf_cut_short_with_its_pages_in_an_object_stream_is_read():
    data, starts = _pages_pdf(PAGES, packed=True)
    doc = files.read_bytes("cut.pdf", data[: starts[2]])
    assert _texts(doc) == PAGES[:2]


def test_a_pdf_cut_before_its_pages_is_still_unreadable():
    data, starts = _pages_pdf(PAGES, catalog_last=True, packed=True)
    doc = files.read_bytes("cut.pdf", data[:40])
    assert doc.segments == [] and doc.skipped.startswith("couldn't be read")


def test_an_encrypted_pdf_cut_short_is_not_rebuilt():
    data, starts = _pages_pdf(PAGES)
    data = data.replace(b"/Type /Catalog", b"/Type /Catalog /Encrypt 9 0 R", 1)
    doc = files.read_bytes("cut.pdf", data[: starts[2]])
    assert doc.segments == [] and doc.skipped.startswith("couldn't be read")


def test_a_packed_pdf_that_lost_its_end_is_read():
    data, _ = _pages_pdf(PAGES, catalog_last=True, packed=True)
    data = data[: data.index(b"xref")]
    doc = files.read_bytes("cut.pdf", data)
    assert _texts(doc) == PAGES


def test_a_made_up_object_number_is_left_out_of_the_rebuilt_pdf():
    data, starts = _pages_pdf(PAGES)
    cut = data[: starts[2]] + b"\n9999999999 0 obj\n<< >>\nendobj\n"
    fixed = files._repaired_pdf(cut)
    assert fixed is not None and len(fixed) < 2 * len(cut)
    assert _texts(files.read_bytes("cut.pdf", cut)) == PAGES[:2]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("14/03/1985", date(1985, 3, 14)),
        ("1985-03-14", date(1985, 3, 14)),
        ("19850314", date(1985, 3, 14)),
        ("14031985", date(1985, 3, 14)),
        ("Thursday, March 14, 1985", date(1985, 3, 14)),
        ("14th of March 1985", date(1985, 3, 14)),
        ("3/14/1985", date(1985, 3, 14)),
        ("14 03 85", date(1985, 3, 14)),
        ("31/02/1985", None),
        ("Account 4417", None),
        ("29/02/2024", date(2024, 2, 29)),
        ("29/02/2023", None),
        ("29/02/1900", None),
        ("31/04/2024", None),
        ("2024-13-01", None),
        ("2024-00-10", None),
        ("00/03/2024", None),
        ("1900-01-01", date(1900, 1, 1)),
        ("1899-12-31", None),
        ("2099-12-31", date(2099, 12, 31)),
        ("2100-01-01", None),
    ],
)
def test_parse_date_reads_the_usual_forms(text, expected):
    from redact.engine import parse_date

    assert parse_date(text) == expected


def test_parse_date_reads_an_excel_serial_only_when_asked():
    from redact.engine import parse_date

    assert parse_date("31120", serial=True) == date(1985, 3, 14) and parse_date("31120") is None
    assert parse_date("1", serial=True) is None and parse_date("73051", serial=True) is None  # 1899 and 2100
    assert parse_date("2", serial=True) == date(1900, 1, 1)


def test_a_pdf_cut_inside_an_appended_update_reads_the_last_whole_copy():
    data, _ = _pages_pdf(PAGES)
    stream = b"BT /F1 12 Tf 72 720 Td (Replaced second page) Tj ET"
    update = b"7 0 obj\n<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream\nendobj\n"
    doc = files.read_bytes("cut.pdf", data + update[:40])
    assert _texts(doc) == PAGES
    assert doc.skipped_parts == [("end of file", "missing: the file ends early, but all 3 pages were read")]


def test_a_pdf_cut_before_any_page_text_names_every_page():
    data, starts = _pages_pdf(PAGES, packed=True)
    doc = files.read_bytes("cut.pdf", data[: starts[0]])
    assert doc.segments == []
    assert doc.skipped_parts == [("p. 1 to 3", "not read: the file ends early, before p. 1")]


def test_an_encrypted_pdf_cut_short_says_it_is_encrypted():
    pypdf = pytest.importorskip("pypdf")
    data, _ = _pages_pdf(PAGES)
    writer = pypdf.PdfWriter(clone_from=pypdf.PdfReader(io.BytesIO(data)))
    writer.encrypt("", "owner-secret", algorithm="AES-128")
    out = io.BytesIO()
    writer.write(out)
    whole = out.getvalue()
    doc = files.read_bytes("cut.pdf", whole[: int(len(whole) * 0.7)])
    assert doc.segments == [] and doc.skipped == "couldn't be read: it's encrypted, and the file ends early"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("first ends in ser\ufffe\n\nnew paragraph", "first ends in ser-\n\nnew paragraph"),
        ("first ends in ser\ufffe\r\n\r\nnew paragraph", "first ends in ser-\n\nnew paragraph"),
        ("a long\ufffe\n• bullet item", "a long-\n• bullet item"),
        ("a long\ufffe\n- dash item", "a long-\n- dash item"),
        ("an item\ufffe\n2. second item", "an item-\n2. second item"),
        ("an item\ufffe\na) second item", "an item-\na) second item"),
        ("an item\ufffe\niv. fourth item", "an item-\niv. fourth item"),
        ("Kestrel\ufffe\nmoor Payouts", "Kestrelmoor Payouts"),
        ("pay\ufffe\nments go out", "payments go out"),
    ],
)
def test_a_marked_hyphen_joins_a_word_only_inside_a_paragraph(raw, expected):
    assert files._pdf_text(raw) == expected


def _docx_bytes(body: str) -> bytes:
    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r>'
        f"<w:t>{body}</w:t></w:r></w:p></w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


def test_an_office_file_that_unpacks_too_large_is_skipped(monkeypatch):
    openpyxl = pytest.importorskip("openpyxl")
    small = _docx_bytes("Hello")
    big = _docx_bytes("a" * 5_000)  # packs small, unpacks past the limit set below
    assert files.read_bytes("memo.docx", small).segments[0].text == "Hello"
    monkeypatch.setattr(files, "OFFICE_MAX_UNPACKED_BYTES", 4_000)
    assert len(big) < 4_000
    assert files.read_bytes("memo.docx", big).skipped == "too large to read: unpacks to over 0.004 MB"
    wb = openpyxl.Workbook()
    wb.active["A1"] = "x" * 5_000
    buf = io.BytesIO()
    wb.save(buf)
    assert files.read_bytes("book.xlsx", buf.getvalue()).skipped.startswith("too large to read: unpacks to")
    doc = files.read_bytes("pack.zip", _zip_bytes([("memo.docx", big, False), ("ok.txt", b"Hi", False)]))
    assert doc.skipped_parts == [("memo.docx", "too large to read: unpacks to over 0.004 MB")]


def test_an_office_file_draws_on_the_budget_of_the_zip_it_is_in(monkeypatch):
    big = _docx_bytes("a" * 5_000)
    monkeypatch.setattr(files, "ZIP_MAX_TOTAL_BYTES", 6_000)
    doc = files.read_bytes("pack.zip", _zip_bytes([("a.docx", big, False), ("b.docx", big, False)]))
    assert [s.text for s in doc.segments] == ["a" * 5_000]
    assert doc.skipped_parts == [("b.docx", "too large to read: unpacks to more than the zip it's in has left")]


def test_a_zip_whose_last_record_undercounts_its_entries_is_not_opened(monkeypatch):
    zipped = bytearray(_zip_bytes([(f"{n}.txt", b"x", False) for n in range(3)]))
    end = zipped.rfind(b"PK\x05\x06")
    zipped[end + 8 : end + 12] = b"\x01\x00\x01\x00"  # says 1 entry
    assert files._zip_entries(bytes(zipped)) == 3
    monkeypatch.setattr(files, "ZIP_MAX_ENTRIES", 2)
    assert files.read_bytes("many.zip", bytes(zipped)).skipped == "not opened: it lists 3 entries, more than 2"
