"""What the labelling page and the scoring script share: reading a file into segments, its hashes, and where labels
are kept. Runs on Python 3.10 or later with only the standard library, plus openpyxl, pypdf and pypdfium2 for
sheets and PDFs.

A label file holds hashes, offsets and types only. It never holds a file name, a path or any text from the file.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

if sys.version_info < (3, 10):  # noqa: UP036 (a reviewer's Mac may have 3.9)
    sys.exit(
        f"This needs Python 3.10 or later, and this Mac's python3 is {sys.version.split()[0]}. "
        "Install Python 3.13 from https://www.python.org/downloads/macos/ (or ask IT), "
        "then run the same command with python3.13."
    )

HERE = Path(__file__).resolve().parent
LABELS_HOME = Path(
    os.environ.get("OE_REDACT_LABELS", Path.home() / "Library" / "Application Support" / "oe-redact-labels")
)


def _load(copy: str, name: str):
    """A module of the redactor's package, loaded by path so the redactor itself (and its model) isn't imported. The
    zip for a second reviewer carries copies beside this file (oe_files.py, oe_labels.py), so both people read files
    and check labels the same way PACT does."""
    for path in (HERE / copy, HERE.parent.parent / "src" / "redact" / f"{name}.py"):
        if path.is_file():
            vendor = HERE / "vendor"
            if vendor.is_dir() and str(vendor) not in sys.path:
                sys.path.insert(0, str(vendor))
            spec = importlib.util.spec_from_file_location(f"oe_recall_{name}", path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[f"oe_recall_{name}"] = module
            spec.loader.exec_module(module)
            return module
    raise RuntimeError(f"Can't find the redactor's {name}.py ({copy} or src/redact/{name}.py).")


def _load_reader():
    return _load("oe_files.py", "files")


_labels = _load("oe_labels.py", "labels")
VERSION, TYPES, FileText = _labels.VERSION, _labels.TYPES, _labels.FileText
KEEP = _labels.KEEP
text_hash, usable_labels, safe_name, now = _labels.text_hash, _labels.usable_labels, _labels.safe_name, _labels.now
OLD_PDF_READING = _labels.OLD_PDF_READING
CHANGED_TEXT = "These labels were made on different text from this file's, so they no longer fit. Label it again."


def check_labels(record: dict, texts: list[str]) -> list[dict]:
    """The record's labels, checked against the segment texts they were made on (see `redact.labels`)."""
    return _labels.check_labels(record, [len(t) for t in texts])


_reader = None


def reader():
    global _reader
    if _reader is None:
        _reader = _load_reader()
    return _reader


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_file(path: Path) -> FileText:
    """A file's text for labelling, read the way PACT's /labelling page reads an upload."""
    return read_file_with_context(path)[0]


# a cell's location: "'Sheet'!B12", or with the path of a file in a zip before it ("forms/a.xlsx 'Sheet'!B12")
SHEET_CELL_RE = re.compile(r"^(?P<sheet>(?:.* )?'.*')!(?P<col>[A-Z]+)(?P<row>\d+)$")


def read_file_with_context(path: Path) -> tuple[FileText, list[str]]:
    """(the file's text for labelling, a line of context per segment). For a spreadsheet cell, the context is the
    column's top cell and the cells before it in its row, so a reviewer can tell what a bare number is. The context is
    shown on the page only, never saved."""
    seen = {}

    class _Capture:
        def read_bytes(self, name, data):
            seen["doc"] = reader().read_bytes(name, data)
            return seen["doc"]

        def __getattr__(self, attr):  # the reader's other functions, such as earlier_pdf_pages
            return getattr(reader(), attr)

    ft = _labels.read_for_labels(path.name, path.read_bytes(), reader=_Capture())
    segs = seen["doc"].segments
    tops: dict[tuple[str, str], str] = {}
    for s in segs:
        m = SHEET_CELL_RE.match(s.location)
        if m:
            tops.setdefault((m["sheet"], m["col"]), (int(m["row"]), s.text))
    context = []
    for s in segs:
        parts = []
        m = SHEET_CELL_RE.match(s.location)
        if m:
            top_row, top = tops[(m["sheet"], m["col"])]
            if top_row < int(m["row"]):
                parts.append(f"Column {m['col']} starts: {top[:80]}")
        if getattr(s, "label", ""):
            parts.append(f"{'Row so far' if m else 'Header'}: {s.label[-200:]}")
        context.append(" · ".join(parts))
    return ft, context


PACT_MAP = "pact.judge.golden:_cases"
PACT_MAP_FILE = "_redaction-map.md"
CASE_LABEL_RE = re.compile(r"Case \d+")


def pact_golden_sources() -> tuple[int, set[str]]:
    """(how many golden cases, their source folders), chosen as PACT's golden run chooses them: the case numbers in
    package.sh's GOLDEN_CASES, each matched to its folder by the Salesforce case records' golden_folder column."""
    numbers = importlib.import_module("pact.judge.management.commands.aml_eval").golden_cases()
    records = importlib.import_module("pact.judge.case_records").load_records()
    by_number = {r.case_number: r.folder for r in records if r.folder}
    return len(numbers), {by_number[n] for n in numbers if n in by_number}


def case_numbers(spec: str) -> set[str]:
    """ "01-08,13,15-21" -> {"Case 01", ..., "Case 21"}: case labels by number, with ranges."""
    out = set()
    for part in (p.strip() for p in spec.split(",") if p.strip()):
        lo, _, hi = part.partition("-")
        if not lo.isdigit() or (hi and not hi.isdigit()):
            raise SystemExit(f"--cases takes numbers and ranges such as 01-08,13; {part!r} isn't one.")
        for n in range(int(lo), int(hi or lo) + 1):
            out.add(f"Case {n:02d}")
    return out


def map_cases(folder: Path, spec: str = PACT_MAP, golden=None, only: set[str] | None = None):
    """The cases an app's own map names, read by the app's own function, in memory. The function takes the folder and
    returns (label, source folder, files) per case; only the label ("Case 03") is ever shown or reported.

    With PACT's map, only the golden cases are kept (`golden`, default `pact_golden_sources`): the map also lists cases
    outside the recall set. `golden` returns (how many, their source folders)."""
    if spec == PACT_MAP and not (folder / PACT_MAP_FILE).is_file():
        # without its map, PACT's reader labels each case with its folder's name, which may be a merchant's
        raise SystemExit(f"{folder} has no {PACT_MAP_FILE}, so --map can't be used on it.")
    if only is None and golden is None and spec == PACT_MAP:
        golden = pact_golden_sources
    module, _, name = spec.partition(":")
    rows = getattr(importlib.import_module(module), name)(folder)
    if only is not None:
        # cases named by number replace the golden choice
        rows = [r for r in rows if r[0] in only]
        if not rows:
            raise SystemExit("The map has none of the cases --cases names.")
        golden = None
    if golden is not None:
        wanted, sources = golden()
        rows = [r for r in rows if r[1] in sources]
        if not rows:
            raise SystemExit(f"The map has none of the {wanted} golden cases, so --map stops here.")
        if len(rows) != wanted:
            # counts only: a missing case's folder name may be a merchant's
            print(
                f"The map has {len(rows)} of the {wanted} golden cases; the others have no map row yet.",
                file=sys.stderr,
            )
    out, labels, files_seen = [], set(), set()
    for label, src, files in rows:
        if not CASE_LABEL_RE.fullmatch(str(label)):
            raise SystemExit("A case in the map isn't labelled \"Case NN\", so it isn't shown or scored.")
        if label in labels:
            raise SystemExit(f"{label} appears twice in the map.")
        labels.add(label)
        for f in files:
            if Path(f).resolve() in files_seen:
                raise SystemExit(f"A file of {label} is also in another case of the map.")
            files_seen.add(Path(f).resolve())
        out.append((label, folder / src if src else folder, list(files)))
    return out


def case_files(folder: Path) -> list[Path]:
    """Every file under a folder that isn't hidden, in a fixed order."""
    out = []
    for p in sorted(folder.rglob("*")):
        if p.is_file() and not any(part.startswith(".") for part in p.relative_to(folder).parts):
            out.append(p)
    return out


def reviewer_dir(reviewer: str) -> Path:
    path = LABELS_HOME / safe_name(reviewer)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    LABELS_HOME.chmod(0o700)
    path.chmod(0o700)
    return path


def label_path(reviewer: str, file_sha: str) -> Path:
    return reviewer_dir(reviewer) / f"{file_sha}.json"


def on_old_pdf_reading(record: dict, ft: FileText, path: Path) -> bool:
    """Whether the record was made on the old pypdf reading of the PDF at `path` (see `redact.labels`)."""
    if not record.get("text_sha256") or record["text_sha256"] in (ft.text_sha, ft.earlier_sha):
        return False  # decided without reading the file again
    return _labels.on_old_pdf_reading(record, ft, path.name, path.read_bytes(), reader=reader())


def load_labels(reviewer: str, file_sha: str) -> dict | None:
    path = label_path(reviewer, file_sha)
    if not path.is_file():
        return None
    return json.loads(path.read_text())


def _keep_aside(path: Path, txt_sha: str) -> None:
    """Before a record made on other text is replaced, keep it as <sha>.json.<its text sha>.stale (offsets and types
    only, as every record), one copy for each earlier text, so labels that no longer fit are never lost. The export
    and the scoring read *.json only."""
    if not path.is_file():
        return
    try:
        old = json.loads(path.read_text())
    except ValueError:
        return
    old_sha = str(old.get("text_sha256", ""))
    if old_sha == txt_sha or not re.fullmatch(r"[0-9a-f]{64}", old_sha):
        return
    aside = path.with_name(f"{path.name}.{old_sha}.stale")
    if not aside.exists():
        aside.write_text(path.read_text())
        aside.chmod(0o600)


def save_labels(reviewer: str, file_sha: str, txt_sha: str, segments: list[str], labels: list[dict], done: bool):
    data = _labels.record(reviewer, file_sha, txt_sha, [len(t) for t in segments], labels, done)
    path = label_path(reviewer, file_sha)
    _keep_aside(path, txt_sha)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.chmod(0o600)
    tmp.replace(path)
    return data


def export(reviewer: str) -> tuple[str, bytes]:
    """Every label file of one reviewer as one JSON file to email: hashes, offsets and types only."""
    folder = reviewer_dir(reviewer)
    records = [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]
    name, body = _labels.export_body(reviewer, records)
    return name, json.dumps(body, indent=1).encode()


def all_label_records(paths: list[Path]) -> list[dict]:
    """Label records from reviewer folders and export files, in any mix."""
    out = []
    for p in paths:
        if not p.exists():
            raise SystemExit(f"There are no labels at {p}.")
        if p.is_dir():
            out += [json.loads(f.read_text()) for f in sorted(p.rglob("*.json"))]
        else:
            data = json.loads(p.read_text())
            out += data["files"] if "files" in data else [data]
    return out
