"""Redaction traces through TraceAct: written only when the app sets TraceAct up, and never holding input text."""

import json

import pytest

from oe_redact import Redactor
from oe_redact.redactor import RedactionRefused

traceact = pytest.importorskip("traceact")

SECRET = "Kemi Arvelo"
TEXT = f"Signed by {SECRET}, MLRO. Email kemi.arvelo@quokkawren.example."


@pytest.fixture
def sink(tmp_path):
    path = tmp_path / "traces.jsonl"
    traceact.configure(project="oe-redact-test", sinks=[traceact.JsonlSink(str(path))])
    yield path
    traceact.reset_config()


def _records(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_a_text_run_is_traced_with_its_decisions_and_no_text(sink):
    out = str(Redactor(name_model="off").case(people=SECRET).redact(TEXT, source="Quokka Wren policy.pdf"))
    assert SECRET not in out
    (rec,) = _records(sink)
    assert rec["action"] == "redact.text" and rec["status"] == "completed"
    raw = json.dumps(rec)
    for leaked in (SECRET, "Kemi", "quokkawren", "Quokka Wren"):
        assert leaked not in raw
    assert rec["inputs"]["chars"] == len(TEXT)
    assert rec["outputs"]["counts"]["email"] == 1


def test_a_document_is_one_trace_that_says_which_rule_made_each_placeholder(sink, tmp_path):
    f = tmp_path / "Quokka Wren form.txt"
    f.write_text(f"Name of MLRO: {SECRET}\nAsk Tunde Adeyemi to sign.")
    case = Redactor(name_model="off").case(people="Tunde Adeyemi")
    case.document(f)
    recs = _records(sink)
    assert [r["action"] for r in recs] == ["redact.document"]
    out = recs[0]["outputs"]
    assert set(out["new_placeholders"].values()) <= {"listed", "name_field", "pattern"}
    assert "listed" not in out["new_placeholders"].values()  # Tunde was listed when the case began, before the trace
    raw = json.dumps(recs[0])
    assert SECRET not in raw and "Quokka" not in raw and "Tunde" not in raw
    assert recs[0]["inputs"]["kind"] == "text"


def test_a_refusal_is_traced_by_its_counts_never_its_message(sink, monkeypatch):
    import oe_redact.redactor as r

    monkeypatch.setattr(r, "read_back", lambda output, run: [("person", 1)])
    with pytest.raises(RedactionRefused):
        Redactor(name_model="off").case().redact(TEXT, source="Quokka Wren policy.pdf")
    (rec,) = _records(sink)
    assert rec["status"] == "failed" and rec["outputs"]["refused"] == {"person": 1}
    assert "Quokka" not in json.dumps(rec)


def test_nothing_is_traced_until_the_app_sets_traceact_up(tmp_path, capsys):
    traceact.reset_config()
    Redactor(name_model="off").case().redact(TEXT)
    assert capsys.readouterr().out == ""  # no console fallback


def test_a_skipped_files_suffix_is_never_traced_as_its_kind(sink, tmp_path):
    f = tmp_path / "Kemi.Okafor"
    f.write_bytes(b"\x00\x01binary")
    doc = Redactor(name_model="off").case().document(f)
    assert doc.skipped
    (rec,) = _records(sink)
    assert rec["inputs"]["kind"] == "other" and "okafor" not in json.dumps(rec).lower()


def test_a_reader_error_fails_the_trace_by_its_type_and_is_raised_as_it_was(sink, tmp_path, monkeypatch):
    import oe_redact.files as files

    def boom(path):
        raise OSError(f"can't read {path.name} for Kemi Okafor")

    monkeypatch.setattr(files, "read", boom)
    f = tmp_path / "Quokka Wren.pdf"
    f.write_bytes(b"%PDF")
    with pytest.raises(OSError, match="Kemi Okafor"):
        Redactor(name_model="off").case().document(f)
    (rec,) = _records(sink)
    raw = json.dumps(rec)
    assert rec["status"] == "failed" and rec["outputs"]["error"] == "OSError"
    assert "Kemi" not in raw and "Quokka" not in raw
