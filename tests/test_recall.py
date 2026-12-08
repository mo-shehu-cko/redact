"""Tests for the redaction labelling page and scoring script. Every document and name here is invented."""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools" / "recall"
sys.path.insert(0, str(TOOLS))

import common  # noqa: E402
import label  # noqa: E402
import score  # noqa: E402

from redact import ner  # noqa: E402

TEXT = (
    "Hi team,\nPlease call Kemi Balogun-Arvelo on +44 20 7946 0123 about the payout.\n"
    "Her email is kemi.ba@quokkawren.example and the office is at 14 Larkspur Row, Dunmere DN4 7QX.\n"
    "Thanks,\nTunde\n"
)
SPANS = [
    ("Kemi Balogun-Arvelo", "person"),
    ("+44 20 7946 0123", "phone"),
    ("kemi.ba@quokkawren.example", "email"),
    ("14 Larkspur Row", "address"),
    ("DN4 7QX", "postcode"),
    ("Tunde", "person"),
]


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "LABELS_HOME", tmp_path / "labels")
    case = tmp_path / "cases" / "case-a"
    case.mkdir(parents=True)
    (case / "note.txt").write_text(TEXT)
    return tmp_path, case


def _labels(text):
    return [{"segment": 0, "start": text.index(s), "end": text.index(s) + len(s), "type": t} for s, t in SPANS]


def _save(case, reviewer="Ada Reviewer", labels=None):
    sha, txt, segments, *_ = common.read_file(case / "note.txt")
    texts = [t for _, t in segments]
    return common.save_labels(reviewer, sha, txt, texts, labels if labels is not None else _labels(texts[0]), True)


def test_a_label_file_holds_no_text_and_no_file_name(home):
    tmp, case = home
    _save(case)
    stored = next((tmp / "labels").rglob("*.json")).read_text()
    for s, _ in SPANS:
        assert s not in stored
    assert "note.txt" not in stored
    data = json.loads(stored)
    assert set(data) == {"version", "reviewer", "file_sha256", "text_sha256", "segments", "done", "saved", "labels"}


def test_overlapping_or_out_of_range_labels_are_refused(home):
    _, case = home
    with pytest.raises(ValueError):
        _save(
            case,
            labels=[
                {"segment": 0, "start": 0, "end": 5, "type": "person"},
                {"segment": 0, "start": 3, "end": 8, "type": "phone"},
            ],
        )
    with pytest.raises(ValueError):
        _save(case, labels=[{"segment": 0, "start": 0, "end": 10_000, "type": "person"}])
    with pytest.raises(ValueError):
        _save(case, labels=[{"segment": 0, "start": 0, "end": 3, "type": "shoe size"}])


def test_alignment_counts_a_label_found_only_when_every_character_is_replaced():
    raw = "Call Kemi Balogun today."
    token = re.compile(r"\[[A-Z]+(?:-\d+)?\]")
    whole = "Call [PERSON-1] today."
    part = "Call Kemi [PERSON-1] today."
    start, end = raw.index("Kemi"), raw.index(" today")
    survives, _, redactions = score.alignment(raw, raw, whole, token)
    assert not survives(start, end)
    assert len(redactions) == 1
    survives, _, _ = score.alignment(raw, raw, part, token)
    assert survives(start, end)


def test_letters_inside_a_placeholder_never_line_up_with_the_original():
    raw = "Signed: PERSON NAME here"
    token = re.compile(r"\[[A-Z]+(?:-\d+)?\]")
    survives, _, _ = score.alignment(raw, raw, "Signed: [PERSON-1] here", token)
    assert not survives(raw.index("PERSON"), raw.index(" here"))


def test_the_page_needs_its_token_and_saves_labels(home):
    _, case = home
    state = label.State(case, "Ada Reviewer")
    server = ThreadingHTTPServer(("127.0.0.1", 0), label.make_handler(state))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with pytest.raises(urllib.error.HTTPError) as no_token:
            urllib.request.urlopen(base + "/api/files")
        no_token.value.close()
        assert no_token.value.code == 403
        with pytest.raises(urllib.error.HTTPError) as no_page:
            urllib.request.urlopen(base + "/")
        no_page.value.close()
        page = _open_page(base, state)
        assert "Redaction labels" in page and "Ada Reviewer" in page

        def call(path, body=None):
            req = urllib.request.Request(base + path, data=body, headers={"X-Token": state.token})
            with urllib.request.urlopen(req) as response:
                return response.read()

        files = json.loads(call("/api/files"))["files"]
        assert [f["name"] for f in files] == ["note.txt"]
        doc = json.loads(call("/api/file/0"))
        labels = _labels(doc["segments"][0]["text"])
        saved = json.loads(
            call("/api/file/0", json.dumps({"labels": labels, "done": True, "rev": doc["rev"]}).encode())
        )
        assert saved["labels"] == len(SPANS) and saved["done"]
        exported = call("/api/export").decode()
        assert '"file_sha256"' in exported and "Kemi" not in exported
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(not ner.ready(), reason="the name model isn't on this machine")
def test_score_reports_recall_precision_and_agreement(home):
    tmp, case = home
    _save(case, "Ada Reviewer")
    _save(case, "Ben Second", labels=_labels(TEXT)[:3])
    result = score.score(score.folder_cases(tmp / "cases"), [tmp / "labels"], score.load_factory(None))
    assert result["files_found"] == 1 and result["text_mismatch"] == 0
    ada = result["reviewers"]["Ada Reviewer"]
    assert ada["labels"] == len(SPANS)
    assert ada["by_type"]["email"]["found"] == 1 and ada["by_type"]["phone"]["found"] == 1
    assert ada["by_type"]["person"]["found"] == 2  # "Tunde" became "[SIGNATURE REMOVED]"
    assert 0 < ada["recall"] <= 1 and ada["precision"] is not None
    pair = result["agreement"]["Ada Reviewer / Ben Second"]
    assert pair["files"] == 1 and pair["b_matched"] == 3 and pair["a_matched"] == 3


def test_a_file_changed_since_labelling_is_counted_not_scored(home):
    tmp, case = home
    _save(case)
    record = next((tmp / "labels").rglob("*.json"))
    data = json.loads(record.read_text())
    data["text_sha256"] = "0" * 64
    record.write_text(json.dumps(data))
    result = score.score(score.folder_cases(tmp / "cases"), [tmp / "labels"], lambda folder: _NeverRedactor())
    assert result["text_mismatch"] == 1 and result["reviewers"] == {}


class _NeverRedactor:
    def document(self, path):
        raise AssertionError("not reached")


MAP = """| Case | Folder | Files |
|---|---|---|
| Case 01 | Quokkawren Holdings | note.txt |
| Case 02 | Larkspur Trading | other.txt |
"""


def _map_folder(tmp):
    root = tmp / "golden"
    for folder, name, text in (("Quokkawren Holdings", "note.txt", TEXT), ("Larkspur Trading", "other.txt", "Hi.\n")):
        (root / folder).mkdir(parents=True)
        (root / folder / name).write_text(text)
    (root / "_redaction-map.md").write_text(MAP)
    return root


def _fake_cases(folder):
    rows = []
    for line in (folder / "_redaction-map.md").read_text().splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 3 and re.fullmatch(r"Case \d+", cells[0]):
            rows.append((cells[0], cells[1], [folder / cells[1] / f for f in cells[2].split(",")]))
    return rows


def test_map_cases_report_under_the_map_labels_only(home):
    tmp, _ = home
    root = _map_folder(tmp)
    _save(root / "Quokkawren Holdings")
    result = score.score(
        score.map_cases(root, "test_recall:_fake_cases"), [tmp / "labels"], lambda folder: _CountingRedactor()
    )
    assert set(result["cases"]) == {"Case 01"}
    assert result["files_found"] == 1 and result["files_unlabelled"] == 1
    assert "Quokkawren" not in json.dumps(result) and "Larkspur Trading" not in json.dumps(result)


def test_folder_cases_never_use_folder_names(home):
    tmp, _ = home
    root = _map_folder(tmp)
    labels = [label for label, _, _ in score.folder_cases(root)]
    assert labels == ["top level", "folder 1", "folder 2"]


def test_pact_map_reader_works_when_pact_is_installed(home):
    golden = pytest.importorskip("pact.judge.golden")
    tmp, _ = home
    root = _map_folder(tmp)
    cases = score.map_cases(root, golden=lambda: (2, {"Quokkawren Holdings", "Larkspur Trading"}))
    assert [label for label, _, _ in cases] == ["Case 01", "Case 02"]
    assert cases[0][2] == [root / "Quokkawren Holdings" / "note.txt"]
    assert golden.MAP_FILE == "_redaction-map.md"


class _CountingRedactor:
    """Hands each segment back with every letter of a labelled span replaced, so the test needs no model."""

    def document(self, path):
        from redact.redactor import RedactedDocument

        text = path.read_text()
        for s, _ in SPANS:
            text = text.replace(s, "[PERSON-1]")
        return RedactedDocument(name=path.name, kind="text", segments=[("text", text)], reports=[])


def _serve(state):
    server = ThreadingHTTPServer(("127.0.0.1", 0), label.make_handler(state))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def _call(base, state, path, body=None, host=None):
    headers = {"X-Token": state.token}
    if host:
        headers["Host"] = host
    req = urllib.request.Request(base + path, data=body, headers=headers)
    try:
        with urllib.request.urlopen(req) as response:
            return response.read()
    except urllib.error.HTTPError as err:
        err.close()  # its socket, so no test leaves one open
        raise


def test_a_posted_label_keeps_only_its_four_fields(home):
    tmp, case = home
    state = label.State(case, "Ada Reviewer")
    server, base = _serve(state)
    try:
        doc = json.loads(_call(base, state, "/api/file/0"))
        text = doc["segments"][0]["text"]
        labels = [{**lab, "text": "Kemi Balogun-Arvelo", "note": "x"} for lab in _labels(text)]
        _call(base, state, "/api/file/0", json.dumps({"labels": labels, "done": True, "rev": doc["rev"]}).encode())
        exported = json.loads(_call(base, state, "/api/export"))
        for item in exported["files"][0]["labels"]:
            assert set(item) == {"segment", "start", "end", "type"}
        assert "Kemi" not in json.dumps(exported)
    finally:
        server.shutdown()
        server.server_close()


def test_the_right_token_from_another_host_name_is_refused(home):
    _, case = home
    state = label.State(case, "Ada Reviewer")
    server, base = _serve(state)
    try:
        with pytest.raises(urllib.error.HTTPError) as err:
            _call(base, state, "/api/files", host="evil.test")
        assert err.value.code == 403
    finally:
        server.shutdown()
        server.server_close()


def test_invalid_json_gets_a_400(home):
    _, case = home
    state = label.State(case, "Ada Reviewer")
    server, base = _serve(state)
    try:
        for body in (b"{not json", b"[1, 2]"):
            with pytest.raises(urllib.error.HTTPError) as err:
                _call(base, state, "/api/file/0", body)
            assert err.value.code == 400
    finally:
        server.shutdown()
        server.server_close()


def test_the_text_hash_counts_where_segments_split():
    assert common.text_hash(["ab", "c"]) != common.text_hash(["a", "bc"])


SYSTEM_PYTHON = Path("/usr/bin/python3")


def _system_python_is_39():
    if not SYSTEM_PYTHON.is_file():
        return False
    import subprocess

    out = subprocess.run([str(SYSTEM_PYTHON), "-c", "import sys; print(sys.version_info[:2])"], capture_output=True)
    return out.stdout.strip() == b"(3, 9)"


@pytest.mark.skipif(not _system_python_is_39(), reason="/usr/bin/python3 isn't Python 3.9 on this machine")
@pytest.mark.parametrize("script", ["label.py", "score.py", "make_zip.py"])
def test_python_39_stops_with_a_message(script, tmp_path):
    import subprocess

    out = subprocess.run(
        [str(SYSTEM_PYTHON), str(TOOLS / script), "--help"], capture_output=True, text=True, cwd=tmp_path
    )
    assert out.returncode != 0
    assert "Python 3.10 or later" in out.stderr
    assert "Traceback" not in out.stderr


def test_a_redactor_error_is_counted_by_type_without_its_message(home, capsys):
    tmp, case = home
    _save(case)

    class Leaky:
        def document(self, path):
            raise RuntimeError("Kemi Balogun-Arvelo broke it")

    result = score.score(score.folder_cases(tmp / "cases"), [tmp / "labels"], lambda folder: Leaky())
    assert result["failed_files"] == {"RuntimeError": 1}
    assert "Kemi" not in json.dumps(result)


def test_the_page_lists_only_map_cases_by_label(home):
    tmp, _ = home
    root = _map_folder(tmp)
    (root / "Case 99 other").mkdir()
    (root / "Case 99 other" / "x.txt").write_text("other case")
    state = label.State(root, "Ada Reviewer", score.map_cases(root, "test_recall:_fake_cases"))
    names = [f["name"] for f in state.summary()]
    assert names == ["Case 01 · note.txt", "Case 02 · other.txt"]
    assert not any("Quokkawren" in n or "Larkspur Trading" in n for n in names)


def test_map_refuses_a_folder_without_its_map_file(home, capsys):
    tmp, _ = home
    root = tmp / "nomap"
    (root / "Quokkawren Holdings").mkdir(parents=True)
    (root / "Quokkawren Holdings" / "note.txt").write_text(TEXT)
    with pytest.raises(SystemExit) as stop:
        score.map_cases(root)
    assert "Quokkawren" not in str(stop.value) and "Quokkawren" not in capsys.readouterr().out
    assert str(stop.value) == f"{root} has no _redaction-map.md, so --map can't be used on it."


def _rows(*rows):
    return lambda folder: rows


def test_map_files_missing_from_disk_are_counted(home, monkeypatch):
    tmp, _ = home
    root = _map_folder(tmp)
    (root / "_redaction-map.md").write_text(
        MAP + "| Case 03 | Quokkawren Holdings | gone.pdf |\n| Case 04 | Gone Folder | x.txt |\n"
    )
    _save(root / "Quokkawren Holdings")
    result = score.score(
        score.map_cases(root, "test_recall:_fake_cases"), [tmp / "labels"], lambda folder: _CountingRedactor()
    )
    assert result["files_not_on_disk"] == 2


@pytest.mark.parametrize(
    "rows",
    [
        [("Case 01", "A", ["a.txt"]), ("Case 01", "B", ["b.txt"])],
        [("Case 01", "A", ["same.txt"]), ("Case 02", "A", ["same.txt"])],
        [("Quokkawren Holdings", "A", ["a.txt"])],
    ],
)
def test_map_refuses_duplicate_labels_shared_files_and_other_labels(rows, home, monkeypatch):
    tmp, _ = home
    fixed = [(label, src, [tmp / src / f for f in files]) for label, src, files in rows]
    monkeypatch.setattr(sys.modules[__name__], "_bad_rows", lambda folder: fixed, raising=False)
    with pytest.raises(SystemExit) as stop:
        score.map_cases(tmp, "test_recall:_bad_rows")
    assert "Quokkawren" not in str(stop.value)


def test_the_server_logs_nothing_about_requests(home, capfd):
    _, case = home
    state = label.State(case, "Ada Reviewer")
    server, base = _serve(state)
    try:
        _call(base, state, "/api/files")
        _call(base, state, "/api/file/0")
    finally:
        server.shutdown()
        server.server_close()
    out, err = capfd.readouterr()
    assert "note.txt" not in out + err and "GET" not in out + err


def test_map_keeps_only_the_golden_cases(home):
    tmp, _ = home
    root = _map_folder(tmp)
    cases = score.map_cases(root, "test_recall:_fake_cases", golden=lambda: (1, {"Larkspur Trading"}))
    assert [label for label, _, _ in cases] == ["Case 02"]
    state = label.State(root, "Ada Reviewer", cases)
    assert state.names == ["Case 02 · other.txt"]


def test_map_keeps_the_golden_cases_it_has_and_says_how_many_are_missing(home, capsys):
    tmp, _ = home
    root = _map_folder(tmp)
    cases = score.map_cases(root, "test_recall:_fake_cases", golden=lambda: (2, {"Larkspur Trading", "Wombatfern Ltd"}))
    assert [label for label, _, _ in cases] == ["Case 02"]
    err = capsys.readouterr().err
    assert "1 of the 2 golden cases" in err and "Wombatfern" not in err


def test_map_stops_when_it_has_no_golden_case(home):
    tmp, _ = home
    root = _map_folder(tmp)
    with pytest.raises(SystemExit) as stop:
        score.map_cases(root, "test_recall:_fake_cases", golden=lambda: (1, {"Wombatfern Ltd"}))
    assert str(stop.value) == "The map has none of the 1 golden cases, so --map stops here."


def test_golden_sources_come_from_package_numbers_and_case_records(monkeypatch):
    import types

    eval_mod = types.ModuleType("fake_eval")
    eval_mod.golden_cases = lambda: ["0001", "0002"]
    records_mod = types.ModuleType("fake_records")
    rec = types.SimpleNamespace
    records_mod.load_records = lambda: [
        rec(case_number="0001", folder="Larkspur Trading"),
        rec(case_number="0002", folder="Quokkawren Holdings"),
        rec(case_number="0003", folder="Wombatfern Ltd"),
        rec(case_number="0004", folder=""),
    ]
    monkeypatch.setitem(sys.modules, "pact.judge.management.commands.aml_eval", eval_mod)
    monkeypatch.setitem(sys.modules, "pact.judge.case_records", records_mod)
    assert common.pact_golden_sources() == (2, {"Larkspur Trading", "Quokkawren Holdings"})


def _date_workbook(path):
    openpyxl = pytest.importorskip("openpyxl")
    from datetime import date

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


def test_a_number_too_large_for_a_date_is_read_as_the_number(tmp_path):
    _date_workbook(tmp_path / "form.xlsx")
    ft = common.read_file(tmp_path / "form.xlsx")
    assert [t for _, t in ft.segments] == ["Phone", "35799726775", "2026-11-03", "#VALUE!", "Account", "4417"]
    assert ft.changed == {1}
    assert ft.earlier_sha == common.text_hash(["Phone", "#VALUE!", "#VALUE!", "Account", "4417"])


def test_the_date_fallback_prints_no_warning(tmp_path):
    import subprocess

    _date_workbook(tmp_path / "form.xlsx")
    code = (
        "import sys, pathlib; sys.path.insert(0, sys.argv[1]); import common; "
        "common.read_file(pathlib.Path(sys.argv[2]))"
    )
    run = subprocess.run(
        [sys.executable, "-c", code, str(Path(common.__file__).parent), str(tmp_path / "form.xlsx")],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0 and run.stderr == ""


def test_labels_made_before_the_date_fallback_still_count(tmp_path):
    _date_workbook(tmp_path / "form.xlsx")
    ft = common.read_file(tmp_path / "form.xlsx")
    earlier = {
        "text_sha256": ft.earlier_sha,
        "labels": [
            {"segment": 1, "start": 0, "end": 7, "type": "phone"},
            {"segment": 4, "start": 0, "end": 4, "type": "number"},
        ],
    }
    assert common.usable_labels(earlier, ft) == [{"segment": 5, "start": 0, "end": 4, "type": "number"}]
    assert common.usable_labels({**earlier, "text_sha256": ft.text_sha}, ft) == earlier["labels"]
    assert common.usable_labels({**earlier, "text_sha256": "other"}, ft) is None


def test_only_pypdf_repair_notes_are_quiet(caplog):
    import logging

    common.reader()
    log = logging.getLogger("pypdf._reader")
    with caplog.at_level(logging.WARNING, logger="pypdf"):
        values = {"id": 6, "gen": 0, "offset": 9}
        log.warning("Ignoring wrong pointing object %(id)d %(gen)d (offset %(offset)d)", values)
        log.warning("Some other pypdf warning")
    assert [r.getMessage() for r in caplog.records] == ["Some other pypdf warning"]


def test_the_page_counts_offsets_as_python_does_after_an_emoji():
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("needs node to run the page's offset functions")
    page = (Path(common.__file__).parent / "page.html").read_text()
    block = page[page.index("// offsets: begin") : page.index("// offsets: end")]
    text = "Ticket \U0001f60a from Zed Quillfeather \U0001f469\u200d\U0001f4bb"
    name_at, end = text.index("Zed"), len(text)
    name_end = name_at + len("Zed Quillfeather")
    js = block + (
        "const t = process.argv[1]; const u = t.indexOf('Zed');"
        f"console.log(JSON.stringify([toChar(t, u), toChar(t, t.length), toUnit(t, {name_at}), toUnit(t, {end}),"
        f"t.slice(toUnit(t, {name_at}), toUnit(t, {name_end}))]));"
    )
    out = json.loads(subprocess.run([node, "-e", js, text], capture_output=True, text=True, check=True).stdout)
    assert out[0] == name_at and out[1] == end
    assert out[2] == name_at + 1 and out[3] == len(text.encode("utf-16-le")) // 2
    assert out[4] == "Zed Quillfeather"
    # a label from the name to the segment's end, in Python characters, passes the server's check
    assert common.check_labels({"labels": [{"segment": 0, "start": out[0], "end": out[1], "type": "person"}]}, [text])


def _js_function(page: str, name: str) -> str:
    """The source of one top-level function in page.html, up to the next top-level line."""
    start = page.index(f"function {name}(")
    end = page.index("\n}\n", start)
    return page[start:end]


def test_the_page_converts_offsets_wherever_it_draws_or_reads_a_selection():
    page = (Path(common.__file__).parent / "page.html").read_text()
    assert "toUnit(text, lab.start)" in _js_function(page, "paint")
    assert "toUnit(text, lab.end)" in _js_function(page, "paint")
    add = _js_function(page, "addLabel")
    assert "start = toChar(text, start)" in add and "end = toChar(text, end)" in add
    remove = _js_function(page, "removeAtCaret")
    assert remove.count("toChar(text, offsetIn(") == 2


def test_cases_by_number_replace_the_golden_choice(home):
    tmp, _ = home
    root = _map_folder(tmp)
    cases = score.map_cases(root, "test_recall:_fake_cases", golden=lambda: (1, {"Larkspur Trading"}), only={"Case 01"})
    assert [label for label, _, _ in cases] == ["Case 01"]
    assert common.case_numbers("01-03, 7") == {"Case 01", "Case 02", "Case 03", "Case 07"}
    with pytest.raises(SystemExit):
        common.case_numbers("one")
    with pytest.raises(SystemExit):
        score.map_cases(root, "test_recall:_fake_cases", only={"Case 09"})


def test_the_page_link_survives_a_restart(home):
    _, case = home
    first = label.State(case, "Ada Reviewer").token
    assert label.State(case, "Ada Reviewer").token == first and len(first) >= 32
    path = common.reviewer_dir("Ada Reviewer") / ".page-secret"
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert label.State(case, "Kemi Reviewer").token != first


def test_a_spreadsheet_cell_shows_its_column_top_and_row(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Volumes"
    ws["A1"], ws["B1"] = "Month", "Payouts"
    ws["A2"], ws["B2"] = "April", 46113
    wb.save(tmp_path / "form.xlsx")
    ft, context = common.read_file_with_context(tmp_path / "form.xlsx")
    assert [loc for loc, _ in ft.segments] == ["'Volumes'!A1", "'Volumes'!B1", "'Volumes'!A2", "'Volumes'!B2"]
    assert context[0] == ""
    assert context[3] == "Column B starts: Payouts · Row so far: April"
    assert common.read_file(tmp_path / "form.xlsx") == ft


def test_the_open_button_opens_only_a_listed_file_with_the_token(home, monkeypatch):
    _, case = home
    state = label.State(case, "Ada Reviewer")
    opened = []
    monkeypatch.setattr(label.sys, "platform", "darwin")
    monkeypatch.setattr(label.subprocess, "run", lambda args, **kw: opened.append(args))
    server = ThreadingHTTPServer(("127.0.0.1", 0), label.make_handler(state))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with pytest.raises(urllib.error.HTTPError) as no_token:
            urllib.request.urlopen(urllib.request.Request(base + "/api/open/0", data=b"{}"))
        no_token.value.close()
        assert no_token.value.code == 403
        with pytest.raises(urllib.error.HTTPError) as missing:
            urllib.request.urlopen(
                urllib.request.Request(base + "/api/open/9", data=b"{}", headers={"X-Token": state.token})
            )
        missing.value.close()
        assert missing.value.code == 404
        req = urllib.request.Request(base + "/api/open/0", data=b"{}", headers={"X-Token": state.token})
        with urllib.request.urlopen(req) as response:
            assert json.loads(response.read()) == {"opened": True, "finder": False}
        assert opened == [["open", "--", str(state.files[0])]]
    finally:
        server.shutdown()


def _post(base, path, token):
    req = urllib.request.Request(base + path, data=b"{}", headers={"X-Token": token})
    try:
        with urllib.request.urlopen(req) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as err:
        with err:
            return err.code, err.read()


def test_the_open_button_only_shows_in_finder_kinds_the_reader_doesnt_read(home, monkeypatch):
    _, case = home
    kinds = ["statement.command", "run.terminal", "tool.sh", "a.pkg", "link.webloc", "x.html"]
    kinds += ["x.COMMAND", "a.pdf.command", "noext"]
    for name in [*kinds, "mail.eml", "bundle.zip", "form.pdf", "Doc.PDF", "macros.xlsm"]:
        (case / name).write_bytes(name.encode())  # distinct bytes, so no file is a copy of another
    state = label.State(case, "Ada Reviewer")
    opened = []
    monkeypatch.setattr(label.subprocess, "run", lambda args, **kw: opened.append(args))
    server = ThreadingHTTPServer(("127.0.0.1", 0), label.make_handler(state))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    index = {p.name: str(i) for i, p in enumerate(state.files)}
    try:
        monkeypatch.setattr(label.sys, "platform", "linux")
        assert _post(base, f"/api/open/{index['form.pdf']}", state.token)[0] == 400
        monkeypatch.setattr(label.sys, "platform", "darwin")
        for name in kinds:  # a script or a link is never opened, only shown in Finder, where nothing runs
            assert _post(base, f"/api/open/{index[name]}", state.token) == (200, {"opened": True, "finder": True})
        assert opened == [["open", "-R", "--", str(state.files[int(index[name])])] for name in kinds]
        opened.clear()
        for name in ("mail.eml", "bundle.zip", "form.pdf", "Doc.PDF", "macros.xlsm"):
            code, out = _post(base, f"/api/open/{index[name]}", state.token)
            assert code == 200 and out["opened"], name
        assert [a[:2] for a in opened] == [
            ["open", "-e"],
            ["open", "-R"],
            ["open", "--"],
            ["open", "--"],
            ["open", "-R"],
        ]
        for odd in ("00", "-1", "1e0", "%EF%BC%90"):
            assert _post(base, f"/api/open/{odd}", state.token)[0] == 404, odd
        assert _post(base, f"/api/open/{index['form.pdf']}", "é")[0] == 403
    finally:
        server.shutdown()


def test_the_page_token_file_is_private_and_never_followed(home):
    folder = common.reviewer_dir("Ada Reviewer")
    path = folder / ".page-secret"
    path.write_text("x" * 31)
    path.chmod(0o644)
    token = label.page_token("Ada Reviewer")
    assert len(token) >= 32 and path.read_text() == token and path.stat().st_mode & 0o777 == 0o600
    path.chmod(0o644)
    assert label.page_token("Ada Reviewer") == token and path.stat().st_mode & 0o777 == 0o600
    target = home[0] / "elsewhere.txt"
    target.write_text("k" * 40)
    target.chmod(0o644)
    path.unlink()
    path.symlink_to(target)
    token = label.page_token("Ada Reviewer")
    assert token != "k" * 40 and target.read_text() == "k" * 40 and target.stat().st_mode & 0o777 == 0o644
    assert not path.is_symlink() and path.read_text() == token
    path.unlink()
    path.symlink_to(home[0] / "missing.txt")
    token = label.page_token("Ada Reviewer")
    assert not (home[0] / "missing.txt").exists() and path.read_text() == token
    path.unlink()
    path.mkdir()
    with pytest.raises(SystemExit, match="is a folder"):
        label.page_token("Ada Reviewer")


def test_cell_context_is_capped_and_works_inside_a_zip(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    import io
    import zipfile

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Volumes"
    ws["A1"], ws["B1"] = "Month", "P" * 100
    ws["A2"], ws["B2"] = "R" * 300, 46113
    buf = io.BytesIO()
    wb.save(buf)
    (tmp_path / "form.xlsx").write_bytes(buf.getvalue())
    _, context = common.read_file_with_context(tmp_path / "form.xlsx")
    assert context[3] == f"Column B starts: {'P' * 80} · Row so far: {'R' * 200}"
    with zipfile.ZipFile(tmp_path / "bundle.zip", "w") as z:
        z.writestr("forms/form.xlsx", buf.getvalue())
    _, context = common.read_file_with_context(tmp_path / "bundle.zip")
    assert context[3] == f"Column B starts: {'P' * 80} · Row so far: {'R' * 200}"


def test_labels_that_no_longer_fit_are_never_drawn(home):
    tmp, case = home
    _save(case)
    record = next((tmp / "labels").rglob("*.json"))
    data = json.loads(record.read_text())
    data["text_sha256"] = "0" * 64
    record.write_text(json.dumps(data))
    state = label.State(case, "Ada Reviewer")
    assert state.summary()[0]["labels"] == 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), label.make_handler(state))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        req = urllib.request.Request(base + "/api/file/0", headers={"X-Token": state.token})
        with urllib.request.urlopen(req) as response:
            body = json.loads(response.read())
        assert body["labels"] == [] and body["stale"] == common.CHANGED_TEXT and not body["done"]
    finally:
        server.shutdown()


def test_labels_on_the_old_pdf_reading_say_label_again(home):
    from test_files import _google_docs_pdf, _old_hash

    tmp, case = home
    (case / "note.txt").unlink()
    data = _google_docs_pdf(case / "letter.pdf")
    ft = common.read_file(case / "letter.pdf")
    texts = [t for _, t in ft.segments]
    common.save_labels("Ada Reviewer", ft.file_sha, ft.text_sha, texts, [], True)
    record = next((tmp / "labels").rglob("*.json"))
    data = json.loads(record.read_text())
    data["text_sha256"] = _old_hash((case / "letter.pdf").read_bytes())
    record.write_text(json.dumps(data))
    result = score.score(score.folder_cases(tmp / "cases"), [tmp / "labels"], lambda folder: _NeverRedactor())
    assert result["old_pdf_reading"] == 1 and result["text_mismatch"] == 0

    state = label.State(case, "Ada Reviewer")
    server = ThreadingHTTPServer(("127.0.0.1", 0), label.make_handler(state))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def get():
        req = urllib.request.Request(base + "/api/file/0", headers={"X-Token": state.token})
        with urllib.request.urlopen(req) as response:
            return json.loads(response.read())

    try:
        body = get()
        assert body["labels"] == [] and body["stale"] == common.OLD_PDF_READING
        # the first save keeps the old record aside, offsets and types only
        assert _post_json(base, "/api/file/0", state.token, {"rev": get()["rev"]})[0] == 200
        aside = record.with_name(f"{record.name}.{data['text_sha256']}.stale")
        assert json.loads(aside.read_text()) == data and aside.stat().st_mode & 0o777 == 0o600
        assert get()["stale"] == ""
        # saving again on the same text makes no copy, and the first copy stays as it was
        assert _post_json(base, "/api/file/0", state.token, {"rev": get()["rev"]})[0] == 200
        assert [p.name for p in record.parent.glob("*.stale")] == [aside.name]
        assert json.loads(aside.read_text()) == data
        assert len(json.loads(common.export("Ada Reviewer")[1])["files"]) == 1
        data["text_sha256"] = "0" * 64
        record.write_text(json.dumps(data))
        assert get()["stale"] == common.CHANGED_TEXT
        # a record from another earlier text keeps its own copy
        assert _post_json(base, "/api/file/0", state.token, {"rev": get()["rev"]})[0] == 200
        assert (
            len(list(record.parent.glob("*.stale"))) == 2 and json.loads(aside.read_text())["text_sha256"] != "0" * 64
        )
    finally:
        server.shutdown()


def test_a_fitting_record_never_reads_the_file_again(tmp_path, monkeypatch):
    (tmp_path / "note.txt").write_text("Hello")
    ft = common.read_file(tmp_path / "note.txt")
    reads = []
    real = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: reads.append(self) or real(self))
    assert not common.on_old_pdf_reading({"text_sha256": ft.text_sha}, ft, tmp_path / "note.txt")
    assert not common.on_old_pdf_reading({}, ft, tmp_path / "note.txt")
    assert reads == []


@pytest.mark.parametrize("bad", ["../x", "zz", ""])
def test_a_record_with_a_bad_text_hash_saves_with_no_stale_copy(home, bad):
    _, case = home
    _save(case)
    record = next(common.reviewer_dir("Ada Reviewer").glob("*.json"))
    data = json.loads(record.read_text())
    data["text_sha256"] = bad
    record.write_text(json.dumps(data))
    _save(case)
    assert list(record.parent.glob("*.stale")) == [] and json.loads(record.read_text())["text_sha256"] != bad


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _get(base, path, cookie="", host=""):
    opener = urllib.request.build_opener(_NoRedirect)
    headers = {"Cookie": cookie} if cookie else {}
    if host:
        headers["Host"] = host
    req = urllib.request.Request(base + path, headers=headers)
    try:
        with opener.open(req) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as err:
        with err:
            return err.code, dict(err.headers), err.read()


def _open_page(base, state):
    port = int(base.rsplit(":", 1)[1])
    code, headers, _ = _get(base, label.link(port, state.token).split(port and f":{port}", 1)[1])
    assert code == 303 and headers["Location"] == "/"
    cookie = headers["Set-Cookie"].split(";")[0]
    status, _, body = _get(base, "/", cookie)
    assert status == 200
    return body.decode()


def test_a_one_time_link_gives_a_cookie_and_works_once(home):
    _, case = home
    state = label.State(case, "Ada Reviewer")
    server = ThreadingHTTPServer(("127.0.0.1", 0), label.make_handler(state))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    try:
        path = "/?c=" + label.one_time_code(state.token)
        status, headers, _ = _get(base, path)
        assert status == 303 and headers["Location"] == "/"
        cookie = headers["Set-Cookie"]
        assert cookie.startswith(f"{label.COOKIE}={label.cookie_value(state.token)};") and state.token not in cookie
        assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Max-Age=604800" in cookie
        assert _get(base, path)[0] == 403  # used
        assert _get(base, "/", cookie.split(";")[0])[0] == 200
        assert _get(base, "/")[0] == 403
        assert _get(base, "/", f"{label.COOKIE}={'x' * 32}")[0] == 403
        assert _get(base, f"/?t={state.token}")[0] == 403  # the old kind of link is gone
        assert _get(base, "/?c=" + label.one_time_code(state.token, now=time.time() - 121))[0] == 403
        assert _get(base, "/?c=" + label.one_time_code("y" * 32))[0] == 403
        assert _get(base, "/health")[::2] == (200, b"oe-labels ok")
        good = f"{label.COOKIE}={label.cookie_value(state.token)}"
        assert _get(base, "/", good, host="evil.example")[0] == 403
        assert _get(base, "/?c=" + label.one_time_code(state.token), host="evil.example")[0] == 403
        assert _get(base, "/health", host="evil.example")[::2] == (403, b"forbidden")
        assert _get(base, "/", f"{label.COOKIE}={state.token}")[0] == 403  # the raw secret isn't the cookie
    finally:
        server.shutdown()


def test_codes_expire_and_are_tied_to_the_secret():
    used = set()
    now = 1_800_000_000
    code = label.one_time_code("s" * 32, now=now)
    assert not label.code_ok("s" * 32, code, set(), now=now + 121)
    assert not label.code_ok("s" * 32, code, set(), now=now - 1)
    assert not label.code_ok("t" * 32, code, set(), now=now)
    assert not label.code_ok("s" * 32, "abc." + code.split(".")[1], set(), now=now)
    assert label.code_ok("s" * 32, code, used, now=now + 120) and not label.code_ok("s" * 32, code, used, now=now)


def test_the_old_link_token_file_is_removed(home):
    folder = common.reviewer_dir("Ada Reviewer")
    (folder / ".page-token").write_text("z" * 32)
    secret = label.page_token("Ada Reviewer")
    assert not (folder / ".page-token").exists() and secret != "z" * 32


def test_link_mode_opens_a_fresh_link_without_reading_files(home, capsys, monkeypatch):
    _, case = home
    with pytest.raises(SystemExit, match="No labelling page has run for Ada Reviewer"):
        label.main(["--reviewer", "Ada Reviewer", "--folder", str(case), "--port", "8799", "--link", "--no-browser"])
    label.page_token("Ada Reviewer")
    monkeypatch.setattr(label, "State", lambda *a, **k: pytest.fail("link mode read the files"))
    label.main(["--reviewer", "Ada Reviewer", "--folder", str(case), "--port", "8799", "--link", "--no-browser"])
    url = capsys.readouterr().out.strip()
    assert url.startswith("http://127.0.0.1:8799/?c=")
    assert label.code_ok(label.page_token("Ada Reviewer"), url.split("?c=")[1], set())


def test_the_launcher_template_fills_to_a_valid_script(tmp_path):
    import shlex
    import subprocess

    text = (Path(label.__file__).parent / "launch.command.template").read_text()
    fields = {
        "REPO": "/tmp/redact",
        "PY": "/tmp/py",
        "REVIEWER": "Ada O'Reviewer",
        "FOLDER": "/tmp/My Cases",
        "CASES": "01-08,13",
    }
    for k, v in fields.items():
        text = text.replace("{{" + k + "}}", shlex.quote(v))
    assert "{{" not in text
    script = tmp_path / "x.command"
    script.write_text(text)
    assert subprocess.run(["zsh", "-n", str(script)], check=False).returncode == 0


def test_the_page_secret_is_replaced_after_a_week(home):
    import os

    first = label.page_token("Ada Reviewer")
    path = common.reviewer_dir("Ada Reviewer") / ".page-secret"
    six_days = time.time() - 6 * 86400
    os.utime(path, (six_days, six_days))
    assert label.page_token("Ada Reviewer") == first
    eight_days = time.time() - 8 * 86400
    os.utime(path, (eight_days, eight_days))
    assert label.page_token("Ada Reviewer", renew=False) == first  # --link, for a page already running
    second = label.page_token("Ada Reviewer")
    assert second != first and path.read_text() == second and path.stat().st_mode & 0o777 == 0o600


def test_the_labels_list_holds_each_saved_label_with_its_text_and_case(home):
    _, case = home
    _save(case)
    state = label.State(case.parent, "Ada Reviewer")
    found = state.all_labels()
    assert [(x["text"], x["type"]) for x in found] == SPANS
    assert {x["file"] for x in found} == {0} and state.summary()[0]["case"] == "case-a"


def test_a_file_saved_twice_is_listed_once(home):
    _, case = home
    (case / "note copy.txt").write_text(TEXT)
    state = label.State(case, "Ada Reviewer")
    rows = state.summary()
    assert len(rows) == 1 and len(rows[0]["copies"]) == 1


def test_link_keeps_a_week_old_secret_for_the_running_page(home, capsys):
    import os

    _, case = home
    old = label.State(case, "Ada Reviewer").token
    path = common.reviewer_dir("Ada Reviewer") / ".page-secret"
    stamp = time.time() - 8 * 86400
    os.utime(path, (stamp, stamp))
    label.main(["--reviewer", "Ada Reviewer", "--folder", str(case), "--port", "8791", "--link", "--no-browser"])
    assert path.read_text().strip() == old and path.stat().st_mtime == pytest.approx(stamp, abs=1)
    code = re.search(r"\?c=([0-9]+\.[0-9a-f]+)", capsys.readouterr().out).group(1)
    assert label.code_ok(old, code, set())


def test_a_label_to_keep_counts_a_redaction_on_it_never_a_find(home):
    tmp, case = home
    keep = [
        {"segment": 0, "start": TEXT.index("team"), "end": TEXT.index("team") + 4, "type": "regulator"},
        {"segment": 0, "start": TEXT.index("+44"), "end": TEXT.index("+44") + 16, "type": "provider"},
    ]
    _save(case, labels=[x for x in _labels(TEXT) if x["type"] != "phone"] + keep)
    result = score.score(score.folder_cases(tmp / "cases"), [tmp / "labels"], lambda folder: _CountingRedactor())
    ada = result["reviewers"]["Ada Reviewer"]
    assert ada["labels"] == len(SPANS) - 1 and "regulator" not in ada["by_type"]
    assert ada["keep"]["regulator"] == {"labels": 1, "redacted": 0}
    assert ada["keep"]["provider"] == {"labels": 1, "redacted": 1}


def test_a_label_never_changes_how_the_breaks_next_to_it_draw():
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("needs node to run the page's drawing functions")
    page = (Path(common.__file__).parent / "page.html").read_text()
    soft = page[page.index("const SOFT_BREAK") : page.index("\n", page.index("const SOFT_BREAK"))]
    block = page[page.index("// offsets: begin") : page.index("// offsets: end")]
    funcs = "\n}\n".join(_js_function(page, n) for n in ("softBreaks", "addText", "paint")) + "\n}\n"
    js = (
        block
        + soft
        + "\n"
        + funcs
        + """
const TYPES = {person: "Person"}, SHORT = {person: "P"};
const mk = tag => ({tag, children: [], className: "", dataset: {}, textContent: "", title: "",
  appendChild(c) { this.children.push(c); }, addEventListener() {}, classList: {contains: c => c === "prose"}});
global.document = {createTextNode: t => ({tag: "#text", textContent: t}), createElement: mk};
const draw = n => n.tag === "#text" ? n.textContent : n.className === "soft" ? " " : n.children.map(draw).join("");
const out = [];
for (const [text, word] of JSON.parse(process.argv[1])) {
  const plain = mk("pre"); paint(plain, text, []);
  const at = text.indexOf(word), marked = mk("pre");
  paint(marked, text, [{start: at, end: at + word.length, type: "person"}]);
  out.push([draw(plain), draw(marked)]);
}
console.log(JSON.stringify(out));
"""
    )
    cases = [["Paid to\nzed quillfeather", "zed quillfeather"], ["Signed Zed.\nnext line", "Zed."]]
    run = subprocess.run([node, "-e", js, json.dumps(cases)], capture_output=True, text=True, check=True)
    drawn = json.loads(run.stdout)
    assert drawn[0] == ["Paid to zed quillfeather"] * 2
    assert drawn[1] == ["Signed Zed.\nnext line"] * 2


def test_score_counts_a_copy_of_a_labelled_file_once(home):
    tmp, case = home
    _save(case)
    other = tmp / "cases" / "case-b"
    other.mkdir()
    (other / "note again.txt").write_text(TEXT)
    result = score.score(score.folder_cases(tmp / "cases"), [tmp / "labels"], lambda folder: _CountingRedactor())
    assert result["files_found"] == 1 and result["reviewers"]["Ada Reviewer"]["labels"] == len(SPANS)


def test_the_labels_list_cuts_long_text_and_leaves_out_labels_that_no_longer_fit(home):
    tmp, case = home
    long = "Quillfeather " * 30
    (case / "note.txt").write_text(long)
    _save(case, labels=[{"segment": 0, "start": 0, "end": len(long) - 1, "type": "merchant"}])
    state = label.State(case, "Ada Reviewer")
    assert len(state.all_labels()[0]["text"]) == 200
    record = next((tmp / "labels").rglob("*.json"))
    data = json.loads(record.read_text())
    data["text_sha256"] = "0" * 64
    record.write_text(json.dumps(data))
    assert label.State(case, "Ada Reviewer").all_labels() == []


def _post_json(base, path, token, body):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={"X-Token": token})
    try:
        with urllib.request.urlopen(req) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as err:
        with err:
            return err.code, err.read()


def test_label_every_match_finds_whole_words_across_line_breaks_and_skips_labelled_ones(home):
    _, case = home
    (case / "note.txt").write_text("Zed Quill Ltd pays.\nZed\nQuill Ltd again. zed quill ltd. Zed Quillfeather.")
    _save(case, labels=[{"segment": 0, "start": 0, "end": 13, "type": "merchant"}])
    state = label.State(case, "Ada Reviewer")
    found = state.matches("Zed Quill Ltd", state.scope("file", 0), "merchant")
    text = state.read(0).segments[0][1]
    assert [text[f["start"] : f["end"]] for f in found] == ["Zed\nQuill Ltd", "zed quill ltd"]
    added, removed = state.add_labels(found, "merchant")
    assert removed == [] and len(state.labels(0)) == 3 and state.matches("zed quill ltd", [0], "merchant") == []
    assert state.remove_labels(added) == 2 and len(state.labels(0)) == 1
    assert state.matches(" ", [0]) == [] and state.matches("Z", [0]) == []
    with pytest.raises(ValueError):
        state.add_labels(found, "nonsense")


def test_label_every_match_can_replace_the_labels_it_overlaps_and_undo_puts_them_back(home):
    _, case = home
    (case / "note.txt").write_text("Acme pays. Acme Ltd pays. Acme Ltd again.")
    text = (case / "note.txt").read_text()
    first = [{"segment": 0, "start": m, "end": m + 4, "type": "merchant"} for m in (0, 11)]
    _save(case, labels=first + [{"segment": 0, "start": 26, "end": 34, "type": "person"}])
    state = label.State(case, "Ada Reviewer")
    found = state.matches("Acme Ltd", [0], "merchant")
    assert [len(f["overlaps"]) for f in found] == [1, 1]  # "Acme" inside one, a person label on the other
    added, removed = state.add_labels(found, "merchant")
    assert added == [] and removed == []  # without replace, nothing that overlaps is touched
    added, removed = state.add_labels(found, "merchant", replace=True)
    assert [(text[a["start"] : a["end"]], a["type"]) for a in added] == [("Acme Ltd", "merchant")] * 2
    assert len(removed) == 2 and {x["type"] for x in state.labels(0)} == {"merchant"}
    assert state.remove_labels(added, removed) == 2
    assert sorted(state.labels(0), key=lambda x: x["start"]) == sorted(
        first + [{"segment": 0, "start": 26, "end": 34, "type": "person"}], key=lambda x: x["start"]
    )


def test_label_every_match_over_the_api_needs_the_token_and_keeps_done(home):
    _, case = home
    _save(case)  # marked done, with every span labelled
    (case / "other.txt").write_text("Call Kemi Balogun-Arvelo today.")
    state = label.State(case, "Ada Reviewer")
    server, base = _serve(state)
    try:
        body = {"q": "kemi balogun-arvelo", "scope": "all", "file": None, "type": "person"}
        assert _post_json(base, "/api/find", state.token, body)[1] == {
            "matches": 1,
            "overlapping": 0,
            "files": 1,
            "labelled": 1,
        }
        assert _post_json(base, "/api/labelall", "wrong", body)[0] == 403
        code, out = _post_json(base, "/api/labelall", state.token, body)
        assert code == 200 and len(out["added"]) == 1 and out["removed"] == []
        note = next(i for i, p in enumerate(state.files) if p.name == "note.txt")
        assert common.load_labels("Ada Reviewer", state.read(note).file_sha)["done"]
        assert _post_json(base, "/api/unlabel", state.token, {"labels": out["added"]})[1] == {"removed": 1}
        assert _post_json(base, "/api/labelall", state.token, {**body, "type": "bad"})[0] == 400
    finally:
        server.shutdown()


def test_remove_every_label_takes_off_the_phrases_labels_in_scope_and_undo_puts_them_back(home):
    _, case = home
    (case / "note.txt").write_text("Threshold (T) is a token. Set a max threshold.\nKemi Arvelo signs.")
    text = (case / "note.txt").read_text()
    at = [text.index("Threshold"), text.index("threshold")]
    mine = [{"segment": 0, "start": a, "end": a + 9, "type": "currency"} for a in at]
    kemi = {"segment": 0, "start": text.index("Kemi"), "end": text.index("Kemi") + 11, "type": "person"}
    _save(case, labels=mine + [kemi])
    state = label.State(case, "Ada Reviewer")
    server, base = _serve(state)
    try:
        body = {"q": "THRESHOLD", "scope": "file", "file": 0, "type": "merchant"}
        assert _post_json(base, "/api/find", state.token, body)[1]["labelled"] == 2
        assert _post_json(base, "/api/unlabelall", "wrong", body)[0] == 403
        code, out = _post_json(base, "/api/unlabelall", state.token, body)
        assert code == 200 and out["added"] == [] and len(out["removed"]) == 2
        assert state.labels(0) == [kemi]  # other labels stay
        assert _post_json(base, "/api/unlabel", state.token, {"labels": [], "restore": out["removed"]})[0] == 200
        assert sorted(state.labels(0), key=lambda x: x["start"]) == sorted(mine + [kemi], key=lambda x: x["start"])
        assert state.labelled("Thresh", [0]) == []  # the whole label text, never part of it
    finally:
        server.shutdown()


def test_a_save_from_a_page_drawn_before_a_label_all_is_refused_and_the_bulk_labels_stay(home):
    _, case = home
    (case / "note.txt").write_text("Acme Ltd pays. Acme Ltd again. Zed Quill signs.")
    state = label.State(case, "Ada Reviewer")
    server, base = _serve(state)
    try:
        before = json.loads(_call(base, state, "/api/file/0"))
        body = {"q": "acme ltd", "scope": "file", "file": 0, "type": "merchant"}
        assert len(_post_json(base, "/api/labelall", state.token, body)[1]["added"]) == 2
        hand = [{"segment": 0, "start": 31, "end": 40, "type": "person"}]
        stale = {"labels": hand, "done": False, "rev": before["rev"]}
        code, out = _post_json(base, "/api/file/0", state.token, stale)
        assert code == 409 and len(state.labels(0)) == 2
        fresh = json.loads(_call(base, state, "/api/file/0"))
        ok = {"labels": fresh["labels"] + hand, "done": False, "rev": fresh["rev"]}
        code, out = _post_json(base, "/api/file/0", state.token, ok)
        assert code == 200 and out["rev"] != fresh["rev"] and len(state.labels(0)) == 3
        assert _post_json(base, "/api/file/0", state.token, {**ok, "rev": None})[0] == 409
    finally:
        server.shutdown()


def test_label_every_match_takes_the_phrase_literally_and_as_whole_words(home):
    _, case = home
    (case / "note.txt").write_text(
        "axb and a.b. Acmeson, SuperAcme and Acme. Z pays. Kemi-Arvelo and Wallester-issued."
    )
    state = label.State(case, "Ada Reviewer")
    text = state.read(0).segments[0][1]

    def spans(q, kind=None):
        return [text[m["start"] : m["end"]] for m in state.matches(q, [0], kind)]

    assert spans("a.b") == ["a.b"]  # never "axb"
    assert spans("Acme") == ["Acme"]  # never inside "Acmeson" or "SuperAcme"
    assert spans("Z") == [] and spans("Z pays") == ["Z pays"]  # one character is too short to label every match
    assert spans("Kemi", "person") == [] and spans("Kemi", "merchant") == ["Kemi"]
    assert spans("Wallester", "institution") == ["Wallester"]


def test_label_every_match_leaves_out_files_whose_labels_no_longer_fit(home):
    tmp, case = home
    _save(case)
    record = next((tmp / "labels").rglob("*.json"))
    data = json.loads(record.read_text())
    data["text_sha256"] = "0" * 64
    record.write_text(json.dumps(data))
    state = label.State(case, "Ada Reviewer")
    assert state.matches("Tunde", [0], "person") == []


def test_label_every_match_keeps_the_labelled_file_done_and_stays_in_its_case(home):
    tmp, case = home
    (case / "note.txt").write_text("Zed Quill signs.")
    _save(case, labels=[])  # marked done, no labels yet
    other = tmp / "cases" / "case-b"
    other.mkdir()
    (other / "far.txt").write_text("Zed Quill elsewhere.")
    state = label.State(tmp / "cases", "Ada Reviewer")
    mine = next(i for i, p in enumerate(state.files) if p.name == "note.txt")
    found = state.matches("Zed Quill", state.scope("case", mine), "person")
    assert {f["file"] for f in found} == {mine}
    state.add_labels(found, "person")
    assert common.load_labels("Ada Reviewer", state.read(mine).file_sha)["done"]


def test_undo_never_puts_a_replaced_label_back_over_a_newer_one(home):
    _, case = home
    (case / "note.txt").write_text("Acme Ltd pays.")
    _save(case, labels=[{"segment": 0, "start": 0, "end": 4, "type": "merchant"}])
    state = label.State(case, "Ada Reviewer")
    added, removed = state.add_labels(state.matches("Acme Ltd", [0], "merchant"), "merchant", replace=True)
    ft = state.read(0)
    hand = [{"segment": 0, "start": 0, "end": 8, "type": "person"}]
    common.save_labels("Ada Reviewer", ft.file_sha, ft.text_sha, [t for _, t in ft.segments], hand, True)
    state.remove_labels(added, removed)
    assert state.labels(0) == hand


def test_label_every_match_reads_at_most_200_characters_of_the_phrase(home):
    _, case = home
    long = "Acme " + "B" * 250
    (case / "note.txt").write_text(f"{long} pays.")
    state = label.State(case, "Ada Reviewer")
    server, base = _serve(state)
    try:
        body = {"q": long, "scope": "file", "file": 0, "type": "merchant"}
        assert _post_json(base, "/api/find", state.token, body)[1]["matches"] == 0  # cut to 200, it fits no word
        assert len(state.matches(long, [0], "merchant")) == 1
    finally:
        server.shutdown()


def test_five_label_alls_at_once_add_each_label_once(home):
    _, case = home
    (case / "note.txt").write_text("Acme Ltd pays. Acme Ltd again.")
    state = label.State(case, "Ada Reviewer")
    server, base = _serve(state)
    try:
        body = {"q": "acme ltd", "scope": "file", "file": 0, "type": "merchant"}
        results = []
        threads = [
            threading.Thread(target=lambda: results.append(_post_json(base, "/api/labelall", state.token, body)))
            for _ in range(5)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        assert sorted(code for code, _ in results) == [200] * 5
        assert sum(len(out["added"]) for _, out in results) == 2 and len(state.labels(0)) == 2
    finally:
        server.shutdown()


def test_template_text_is_what_two_other_cases_share_or_a_form_value(home):
    tmp, case = home
    root = tmp / "cases"
    for name, text in (("case-b", "Question one"), ("case-c", "Question one\n"), ("case-d", "QUESTION ONE")):
        (root / name).mkdir()
        (root / name / "form.txt").write_text(text)
    (case / "form.txt").write_text("Question  ONE")
    (case / "tick.txt").write_text("FALSE")
    (case / "id.txt").write_text("iii.1.g")
    (case / "phone.txt").write_text("35799726775")
    state = label.State(root, "Ada Reviewer")
    tpl = {state.names[i]: state.template(i) for i in range(len(state.files))}
    assert tpl["case-a/form.txt"] == [True] and tpl["case-a/tick.txt"] == [True] and tpl["case-a/id.txt"] == [True]
    assert tpl["case-a/phone.txt"] == [False] and tpl["case-a/note.txt"] == [False]
    assert tpl["case-b/form.txt"] == [True]  # shared with case-a, case-c, and case-d
    (root / "case-c" / "form.txt").write_text("Something else")
    state = label.State(root, "Ada Reviewer")
    assert state.template(state.names.index("case-a/form.txt")) == [False]  # two other cases aren't enough


def test_the_questionnaire_masters_own_text_is_template_text(home, tmp_path):
    tmp, case = home
    pin = tmp_path / "master.json"
    pin.write_text(
        json.dumps(
            {
                "tabs": {
                    "AML": [
                        {
                            "question": "Who is your\nMLRO?",
                            "section": "I - Company",
                            "template": {"E": "Give the full name", "F": False},
                        }
                    ]
                }
            }
        )
    )
    master = label.master_text(pin)
    assert master == {"who is your mlro?", "i - company", "give the full name"}
    (case / "q.txt").write_text("Who is your MLRO?")
    (case / "a.txt").write_text("Kemi Arvelo")
    state = label.State(tmp / "cases", "Ada Reviewer", master=master)
    tpl = {state.names[i]: state.template(i) for i in range(len(state.files))}
    assert tpl["case-a/q.txt"] == [True] and tpl["case-a/a.txt"] == [False]
    assert label.State(tmp / "cases", "Ada Reviewer").template(state.names.index("case-a/q.txt")) == [False]


def test_a_cell_repeating_one_earlier_in_the_file_is_template_text(home):
    openpyxl = pytest.importorskip("openpyxl")
    tmp, case = home
    wb = openpyxl.Workbook()
    for title in ("AML", "AML + AFT"):
        ws = wb.create_sheet(title)
        ws["A1"], ws["B1"] = "Kemi Arvelo", f"Only on {title}"
    del wb["Sheet"]
    wb.save(case / "combined.xlsx")
    state = label.State(tmp / "cases", "Ada Reviewer")
    i = state.names.index("case-a/combined.xlsx")
    shown = [t for (_, t), hidden in zip(state.read(i).segments, state.template(i), strict=True) if not hidden]
    assert sorted(shown) == ["Kemi Arvelo", "Only on AML", "Only on AML + AFT"]


@pytest.mark.parametrize("text", ["TRUE", "false", "iii.", "iii.1.g", "xviii.", "ix.2", "3.1.2", "1.2", "12.3."])
def test_a_tick_box_value_or_question_number_is_form_text(text):
    assert label.State.FORM_ONLY.fullmatch(text)


@pytest.mark.parametrize(
    "text",
    ["iiii.", "iiii", "vi", "Vi", "Xi", "V", "I", "V.", "12.34.56", "250.000", "1.000.000", "12.05", "1.2.3.4", "7"],
)
def test_a_value_that_may_need_a_label_is_never_form_text(text):
    assert not label.State.FORM_ONLY.fullmatch(text)


def test_the_page_gets_hidden_sheets_with_the_file_and_template_text_only_when_it_asks(home):
    openpyxl = pytest.importorskip("openpyxl")
    tmp, case = home
    wb = openpyxl.Workbook()
    wb.active.title = "Shown"
    wb.active["A1"] = "Kemi Arvelo"
    wb.active["A2"] = "FALSE"
    back = wb.create_sheet("Back")
    back["A1"] = "Owner"
    back.sheet_state = "hidden"
    wb.save(case / "form.xlsx")
    state = label.State(tmp / "cases", "Ada Reviewer")
    i = state.names.index("case-a/form.xlsx")
    assert state.read(i).hidden == frozenset({2})
    server, base = _serve(state)
    try:
        segs = json.loads(_call(base, state, f"/api/file/{i}"))["segments"]
        assert [s["hidden"] for s in segs] == [False, False, True]
        assert all("template" not in s for s in segs)
        assert not state._seen_in  # opening a file doesn't read the whole folder
        assert json.loads(_call(base, state, f"/api/template/{i}")) == {"template": [False, True, False]}
        with pytest.raises(urllib.error.HTTPError) as err:
            _call(base, state, "/api/template/99")
        assert err.value.code == 404
    finally:
        server.shutdown()


def test_each_file_has_its_own_link_by_hash_never_by_name(home):
    _, case = home
    state = label.State(case, "Ada Reviewer")
    server, base = _serve(state)
    try:
        key = json.loads(_call(base, state, "/api/files"))["files"][0]["key"]
        link = f"/f/{key}"
        status, headers, _ = _get(base, f"{link}?c=" + label.one_time_code(state.token))
        assert status == 303 and headers["Location"] == link  # a one-time link to a file comes back to that file
        cookie = headers["Set-Cookie"].split(";")[0]
        status, _, body = _get(base, link, cookie)
        assert status == 200 and b"Redaction labels" in body
        assert _get(base, link)[0] == 403  # still needs the cookie
        for bad in ("/f/note.txt", f"/f/{key}0", f"/f/{key.upper()}", "/f/"):
            assert _get(base, bad, cookie)[0] != 200
    finally:
        server.shutdown()


def test_web_addresses_are_found_for_review_and_labelled_as_websites(home):
    tmp, case = home
    (case / "links.txt").write_text(
        "See https://www.quokkawren.example/. And (http://a.example/x?y=1), plain www.b.example"
    )
    state = label.State(tmp / "cases", "Ada Reviewer")
    i = state.names.index("case-a/links.txt")
    server, base = _serve(state)
    try:
        body = json.dumps({"urls": True, "scope": "file", "file": i}).encode()
        found = json.loads(_call(base, state, "/api/find", body))
        assert found["matches"] == 2 and [x["text"] for x in found["items"]] == [
            "https://www.quokkawren.example/",
            "http://a.example/x?y=1",
        ]
        out = json.loads(_call(base, state, "/api/labelall", body))
        assert len(out["added"]) == 2 and {x["type"] for x in out["added"]} == {"url"}
        assert json.loads(_call(base, state, "/api/find", body))["matches"] == 0  # labelled now
    finally:
        server.shutdown()


def test_currencies_are_found_for_review_and_labelled_as_currencies(home):
    tmp, case = home
    (case / "money.txt").write_text("A pound of flour was bought that day.\nPaid 40 EUR, 0.1 BTC, euros, and 5 pounds.")
    state = label.State(tmp / "cases", "Ada Reviewer")
    i = state.names.index("case-a/money.txt")
    server, base = _serve(state)
    try:
        body = json.dumps({"currencies": True, "scope": "file", "file": i}).encode()
        found = json.loads(_call(base, state, "/api/find", body))
        assert [x["text"] for x in found["items"]] == ["EUR", "BTC", "euros", "pounds"]  # "a pound of" stays
        text = state.read(i).segments[found["items"][0]["segment"]][1]
        assert text[found["items"][0]["start"] :].startswith("EUR")  # each item says where it is, to jump to it
        out = json.loads(_call(base, state, "/api/labelall", body))
        assert len(out["added"]) == 4 and {x["type"] for x in out["added"]} == {"currency"}
        assert json.loads(_call(base, state, "/api/find", body))["matches"] == 0
    finally:
        server.shutdown()


def test_only_the_ticked_currencies_are_labelled(home):
    tmp, case = home
    (case / "money.txt").write_text("1.2.5. SAR filed.\nPaid 40 EUR and 0.1 BTC.")
    state = label.State(tmp / "cases", "Ada Reviewer")
    i = state.names.index("case-a/money.txt")
    server, base = _serve(state)
    try:
        ask = {"currencies": True, "scope": "file", "file": i}
        found = json.loads(_call(base, state, "/api/find", json.dumps(ask).encode()))["items"]
        assert [x["text"] for x in found] == ["EUR", "BTC"]  # a section number isn't an amount
        only = [[x["file"], x["segment"], x["start"]] for x in found if x["text"] == "BTC"]
        out = json.loads(_call(base, state, "/api/labelall", json.dumps({**ask, "only": only}).encode()))
        assert [x["type"] for x in out["added"]] == ["currency"] and len(out["added"]) == 1
        left = json.loads(_call(base, state, "/api/find", json.dumps(ask).encode()))["items"]
        assert [x["text"] for x in left] == ["EUR"]
    finally:
        server.shutdown()


def test_a_long_run_of_dots_after_a_web_address_is_quick(home):
    tmp, case = home
    (case / "dots.txt").write_text("https://a.example" + "." * 32000 + " end")
    state = label.State(tmp / "cases", "Ada Reviewer")
    i = state.names.index("case-a/dots.txt")
    t = time.monotonic()
    found = state.web_addresses([i])
    assert time.monotonic() - t < 1
    text = state.read(i).segments[0][1]
    assert [text[f["start"] : f["end"]] for f in found] == ["https://a.example"]


def test_a_file_the_page_cant_open_is_shown_in_finder(tmp_path):
    assert label.open_command(tmp_path / "Attachment_1") == ["open", "-R", "--", str(tmp_path / "Attachment_1")]
    assert label.open_command(tmp_path / "a.pdf") == ["open", "--", str(tmp_path / "a.pdf")]


def test_a_link_is_only_shown_in_finder_whatever_its_name(tmp_path):
    (tmp_path / "run.command").write_text("echo hi")
    (tmp_path / "notes.txt").symlink_to(tmp_path / "run.command")
    (tmp_path / "inside").mkdir()
    (tmp_path / "inside" / "real.pdf").write_bytes(b"%PDF")
    (tmp_path / "linked").symlink_to(tmp_path / "inside")
    assert label.open_command(tmp_path / "notes.txt")[:2] == ["open", "-R"]
    assert label.open_command(tmp_path / "linked" / "real.pdf")[:2] == ["open", "--"]  # a linked folder, a real pdf
    (tmp_path / "inside" / "x.pdf").symlink_to(tmp_path / "run.command")
    assert label.open_command(tmp_path / "linked" / "x.pdf")[:2] == ["open", "-R"]
