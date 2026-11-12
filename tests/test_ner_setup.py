"""Setting up the name model: what counts as ready, and what a missing or bad model says. No network, no model."""

from pathlib import Path

import pytest

from oe_redact import ner


def test_an_empty_folder_is_not_ready_and_the_error_names_the_setup_command(tmp_path: Path):
    assert not ner.ready(tmp_path)
    with pytest.raises(ner.NameModelMissing, match="python -m oe_redact.ner setup"):
        ner._build_pipeline(tmp_path)


def test_a_file_with_the_wrong_hash_is_refused(tmp_path: Path):
    for f in ner.RUNTIME_FILES:
        (tmp_path / f).write_text("not the model")
    assert not ner.ready(tmp_path)
    with pytest.raises(ner.NameModelMissing, match="SHA-256"):
        ner._build_pipeline(tmp_path)


def test_a_download_that_fails_its_hash_is_not_kept(tmp_path: Path, monkeypatch):
    def fake_run(cmd, **_kw):
        Path(cmd[cmd.index("-o") + 1]).write_text("tampered")

        class Done:
            returncode, stderr = 0, ""

        return Done()

    monkeypatch.setattr(ner.subprocess, "run", fake_run)
    monkeypatch.setattr(ner.shutil, "which", lambda name: f"/usr/bin/{name}")
    with pytest.raises(ner.NameModelMissing, match="pinned SHA-256"):
        ner.setup(tmp_path, say=lambda _m: None)
    assert not any(tmp_path.iterdir())


def test_setup_from_the_command_line_reports_a_failure(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.delenv("OE_NER_MODEL", raising=False)
    monkeypatch.setenv("PACT_NER_MODEL", str(tmp_path))

    def refuse(*_a, **_kw):
        raise ner.NameModelMissing("no network")

    monkeypatch.setattr(ner, "_download", refuse)
    assert ner.main(["setup"]) == 1
    assert "no network" in capsys.readouterr().err


def test_setup_makes_owner_only_model_files_readable_by_all(tmp_path: Path, monkeypatch):
    # onnx writes model.onnx.data as 0600; PACT on Arrakis runs as another user and couldn't read it (9 Nov)
    for f in ner.RUNTIME_FILES:
        (tmp_path / f).write_text("x")
        (tmp_path / f).chmod(0o600)
    monkeypatch.setattr(ner, "ready", lambda _path=None: True)
    ner.setup(tmp_path, say=lambda _m: None)
    assert all((tmp_path / f).stat().st_mode & 0o444 == 0o444 for f in ner.RUNTIME_FILES)


def test_the_model_folder_is_oe_ner_model_then_pact_ner_model_then_the_default(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("OE_NER_MODEL", raising=False)
    monkeypatch.delenv("PACT_NER_MODEL", raising=False)
    assert ner.model_dir() == ner.DEFAULT_DIR
    monkeypatch.setenv("PACT_NER_MODEL", str(tmp_path / "pact"))
    assert ner.model_dir() == tmp_path / "pact"
    monkeypatch.setenv("OE_NER_MODEL", str(tmp_path / "oe"))
    assert ner.model_dir() == tmp_path / "oe"


class _CharPipe:
    """Stands in for the ONNX pipeline: one token per character, and no entities."""

    def token_offsets(self, text):
        return [(i, i + 1) for i in range(len(text))]

    def __call__(self, text):
        assert len(text) <= ner.MAX_TOKENS
        return []


def test_a_chunk_with_too_many_tokens_is_cut_again_and_offsets_cover_the_text():
    model = ner.NameModel.__new__(ner.NameModel)
    model._pipe = _CharPipe()
    text = ("word " * 150 + "\n") * 3 + "x" * 1300
    pieces = list(model._pieces(text))
    assert all(len(chunk) <= ner.MAX_TOKENS for _, chunk in pieces)
    assert "".join(chunk for _, chunk in pieces) == text
    assert all(text[o : o + len(c)] == c for o, c in pieces)
    assert model.spans(text) == []
