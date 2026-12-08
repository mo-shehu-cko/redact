"""Finds people's names, in any of the model's languages and scripts, with a local name-recognition model.

The model is Davlan/xlm-roberta-base-ner-hrl (AFL-3.0), an XLM-RoBERTa base fine-tuned to tag people, organisations,
places and dates in Arabic, Chinese, Dutch, English, French, German, Italian, Latvian, Portuguese and Spanish; the
underlying XLM-R was trained on about 100 languages, so it often finds names in others too. Its tokenizer is the
XLM-RoBERTa base `tokenizer.json` (MIT).

It runs on this machine only, on CPU, with ONNX Runtime and the `tokenizers` library (ordinary dependencies; no
torch). The files are read from `OE_NER_MODEL`, else `PACT_NER_MODEL`, else `var/models/xlm-roberta-base-ner-hrl` in
the redact/ folder, and every file's SHA-256 is checked before the first use, so a swapped or truncated file stops the
load instead of tagging badly. Nothing is sent anywhere.

`python -m oe_redact.ner setup` puts the files in place, and PACT's launchers run it on every start, so nobody installs
anything by hand. It downloads the published weights from Hugging Face over plain HTTPS (checked against their pinned
SHA-256), then turns them into `model.onnx` with `ner_export.py`, run by uv in a throwaway environment that has torch
and transformers; the app's own environment never gets them. On Arrakis, which has no internet, the files come inside
the image: PACT's `deploy/arrakis/package.sh --ner` copies them in.

Only people (PER) and street addresses (a place tagged LOC that starts with a house number, or right after one) are
returned. Organisations aren't: the case's merchant comes from the case itself, and other organisations are mostly
vendors and schemes that the judge needs to read.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path

# the redact/ folder: src/oe_redact/ner.py is two levels down
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DIR = ROOT / "var" / "models" / "xlm-roberta-base-ner-hrl"
HF = "https://huggingface.co"
# what setup downloads: (file, URL, SHA-256)
SOURCES = (
    (
        "config.json",
        f"{HF}/Davlan/xlm-roberta-base-ner-hrl/resolve/main/config.json",
        "b39f5cdaa31793288077859feb3d4e742b2d5a1226fe3374e97fc0220c02222f",
    ),
    (
        "model.safetensors",
        f"{HF}/Davlan/xlm-roberta-base-ner-hrl/resolve/main/model.safetensors",
        "49530ba99295b5992caafa1f361a658206094d26c74bbe5248cd64a0c4270061",
    ),
    (
        "tokenizer.json",
        f"{HF}/FacebookAI/xlm-roberta-base/resolve/main/tokenizer.json",
        "a898ea75433890f6610f4e470b8ebeb0c21dce5c8dd61f892eb09eb5919d2e2c",
    ),
)
SHA256 = {name: sha for name, _, sha in SOURCES}
# The export is repeatable with these tool versions, so its two files get pinned hashes too: the graph, and the
# weights in their own file (ONNX Runtime maps that file instead of copying it into memory).
ONNX_SHA256 = {
    "model.onnx": "6c2ce22073c655aa5f39e64a3137c9c801344b1ea16be0417caa7bbf96dd253f",
    "model.onnx.data": "0ba8eb97839693c88fecd11558826484404dd79331cf0705e578eea691ca2980",
}
EXPORT_TOOLS = ("torch==2.15.0", "transformers==5.22.2", "onnx==1.23.2", "onnxscript==0.7.2", "numpy==2.5.4")
RUNTIME_FILES = ("config.json", "tokenizer.json", "model.onnx", "model.onnx.data")
MIN_SCORE = 0.5
CHUNK_CHARS = 1200  # about 300 tokens of prose, split at line ends so offsets stay exact
MAX_TOKENS = 500  # the model reads 512 positions with <s> and </s>; a denser chunk (compact JSON, IDs) is cut again
HOUSE_NUMBER_RE = re.compile(r"\b\d{1,5}[A-Za-z]?,?\s*$")


class NameModelMissing(Exception):
    """The model or its dependencies aren't on this machine, or its files don't match the expected hashes."""


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    kind: str  # "person" or "address"; "org" only when `spans` is asked for organisations too
    score: float


def model_dir() -> Path:
    """`OE_NER_MODEL`, else `PACT_NER_MODEL` (what PACT's Arrakis image sets), else `var/models/` in redact/."""
    return Path(os.environ.get("OE_NER_MODEL") or os.environ.get("PACT_NER_MODEL") or DEFAULT_DIR)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()


def _expected(name: str) -> str:
    return ONNX_SHA256.get(name) or SHA256[name]


def ready(path: Path | None = None) -> bool:
    """True when the folder holds every file the runtime reads, each with its pinned SHA-256."""
    path = path or model_dir()
    return all((path / f).is_file() and _sha256(path / f) == _expected(f) for f in RUNTIME_FILES)


class NameModel:
    _lock = threading.Lock()
    _loaded: NameModel | None = None

    def __init__(self, pipe):
        self._pipe = pipe

    @classmethod
    def load(cls) -> NameModel:
        with cls._lock:
            if cls._loaded is None:
                cls._loaded = cls(_build_pipeline(model_dir()))
            return cls._loaded

    def _pieces(self, text: str):
        """`_chunks`, with any chunk longer than MAX_TOKENS for the tokenizer cut again, at the last space or line end
        before the limit (or at the limit itself, in a long run with no spaces)."""
        offsets = getattr(self._pipe, "token_offsets", None)
        for offset, chunk in _chunks(text):
            while chunk:
                toks = offsets(chunk) if offsets else []
                if len(toks) <= MAX_TOKENS:
                    yield offset, chunk
                    break
                limit = toks[MAX_TOKENS][0]
                cut = max(chunk.rfind("\n", 0, limit), chunk.rfind(" ", 0, limit)) + 1
                if cut < limit // 2:
                    cut = limit
                yield offset, chunk[:cut]
                offset, chunk = offset + cut, chunk[cut:]

    def spans(self, text: str, orgs: bool = False) -> list[Span]:
        """People and street addresses; with `orgs`, organisations too, from the same pass, as "org" spans (the
        model often tags a name it doesn't know as one: "Kemi Arvelo is the MLRO")."""
        out: list[Span] = []
        for offset, chunk in self._pieces(text):
            raw = [e for e in self._pipe(chunk) if float(e["score"]) >= MIN_SCORE]
            for e in _merge(raw):
                start, end = offset + e["start"], offset + e["end"]
                while start < end and not text[start].strip():
                    start += 1
                if e["entity_group"] == "PER":
                    out.append(Span(start, end, "person", e["score"]))
                elif e["entity_group"] == "LOC" and _is_street(text, start, end):
                    head = HOUSE_NUMBER_RE.search(text[max(0, start - 8) : start])
                    out.append(Span(start - (len(head.group(0)) if head else 0), end, "address", e["score"]))
                elif orgs and e["entity_group"] == "ORG":
                    out.append(Span(start, end, "org", e["score"]))
        return out

    def orgs(self, text: str) -> list[Span]:
        """The organisation names the model finds, as "org" spans: for guessing whose document it is, never for
        redaction (merchants are redacted from the case records and the merchant list)."""
        out: list[Span] = []
        for offset, chunk in self._pieces(text):
            raw = [e for e in self._pipe(chunk) if float(e["score"]) >= MIN_SCORE]
            for e in _merge(raw):
                if e["entity_group"] == "ORG":
                    out.append(Span(offset + e["start"], offset + e["end"], "org", e["score"]))
        return out


class _OnnxPipe:
    """Token classification with ONNX Runtime: each token's best label, and touching B-/I- tokens of one kind joined
    into one entity whose score is the mean of its tokens' (the "simple" grouping of the transformers pipeline)."""

    def __init__(self, path: Path):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self._np = np
        if hasattr(ort, "disable_telemetry_events"):
            ort.disable_telemetry_events()  # nothing about the model's use leaves the machine
        self._tok = Tokenizer.from_file(str(path / "tokenizer.json"))
        self._tok.no_truncation()
        self._tok.no_padding()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = min(4, os.cpu_count() or 1)
        opts.enable_cpu_mem_arena = False  # with the mapped weights, about 0.5 GB in all
        self._session = ort.InferenceSession(str(path / "model.onnx"), opts, providers=["CPUExecutionProvider"])
        config = json.loads((path / "config.json").read_text())
        self._labels = {int(k): v for k, v in config["id2label"].items()}

    def token_offsets(self, text: str) -> list[tuple[int, int]]:
        """Each token's character span in `text`, without <s> and </s>."""
        return [(a, b) for a, b in self._tok.encode(text).offsets if a != b]

    def __call__(self, text: str) -> list[dict]:
        np = self._np
        enc = self._tok.encode(text)
        ids = np.array([enc.ids], dtype=np.int64)
        logits = self._session.run(None, {"input_ids": ids, "attention_mask": np.ones_like(ids)})[0][0]
        exp = np.exp(logits - logits.max(-1, keepdims=True))
        probs = exp / exp.sum(-1, keepdims=True)
        out: list[dict] = []
        current = None
        for i, (a, b) in enumerate(enc.offsets):
            if a == b:  # <s>, </s>
                continue
            label, score = self._labels[int(probs[i].argmax())], float(probs[i].max())
            if label == "O":
                current = None
                continue
            bio, kind = label.split("-", 1)
            if current and current["entity_group"] == kind and bio == "I":
                current["end"] = b
                current["scores"].append(score)
            else:
                current = {"entity_group": kind, "start": a, "end": b, "scores": [score]}
                out.append(current)
        return [
            {
                "entity_group": e["entity_group"],
                "start": e["start"],
                "end": e["end"],
                "score": sum(e["scores"]) / len(e["scores"]),
            }
            for e in out
        ]


def _build_pipeline(path: Path):
    missing = [f for f in RUNTIME_FILES if not (path / f).is_file()]
    if missing:
        raise NameModelMissing(
            f"The name model isn't at {path} ({', '.join(missing)} missing). Run: python -m oe_redact.ner setup"
        )
    wrong = [f for f in RUNTIME_FILES if _sha256(path / f) != _expected(f)]
    if wrong:
        raise NameModelMissing(f"The name model files at {path} don't match the expected SHA-256: {', '.join(wrong)}.")
    try:
        return _OnnxPipe(path)
    except ImportError as exc:
        raise NameModelMissing("The name model needs onnxruntime and tokenizers: run uv sync.") from exc


def _download(url: str, dest: Path, sha: str, say) -> None:
    """curl first: it trusts the system's certificates, which a company network that inspects TLS relies on (Python's
    own bundle doesn't have them). Python's urllib only where there's no curl."""
    part = dest.with_name(dest.name + ".part")
    say(f"Downloading {dest.name} for the name model (once)...")
    curl = shutil.which("curl")
    if curl:
        done = subprocess.run(  # noqa: S603 (fixed arguments)
            [curl, "-fsSL", "--retry", "3", "-o", str(part), url], capture_output=True, text=True, check=False
        )
        if done.returncode != 0:
            part.unlink(missing_ok=True)
            raise NameModelMissing(f"Couldn't download {url}: {done.stderr.strip()[-300:]}")
    else:
        with urllib.request.urlopen(url, timeout=60) as r, part.open("wb") as f:  # noqa: S310 (a fixed https URL)
            shutil.copyfileobj(r, f, 1 << 22)
    if _sha256(part) != sha:
        part.unlink()
        raise NameModelMissing(f"{url} didn't match its pinned SHA-256, so it wasn't kept.")
    part.replace(dest)


def setup(path: Path | None = None, say=print) -> Path:
    """Put the runtime files in `path` (default `model_dir()`): download what's missing, check each hash, and export
    `model.onnx` if it isn't there. Does nothing when everything is in place. Raises `NameModelMissing`."""
    path = path or model_dir()
    if ready(path):
        for f in RUNTIME_FILES:
            if (path / f).stat().st_mode & 0o444 != 0o444:
                (path / f).chmod(0o644)  # an earlier export left the weights owner-only
        return path
    path.mkdir(parents=True, exist_ok=True)
    onnx_ok = all((path / f).is_file() and _sha256(path / f) == sha for f, sha in ONNX_SHA256.items())
    for name, url, sha in SOURCES:
        if name == "model.safetensors" and onnx_ok:
            continue  # only the export reads it
        target = path / name
        if not (target.is_file() and _sha256(target) == sha):
            _download(url, target, sha, say)
    if not onnx_ok:
        uv = shutil.which("uv")
        if not uv:
            raise NameModelMissing("Making model.onnx needs uv (https://docs.astral.sh/uv/), which runs the export.")
        say("Preparing the name model (once, a few minutes)...")
        cmd = [uv, "run", "--no-project", "--quiet", "--python", f"{sys.version_info.major}.{sys.version_info.minor}"]
        for tool in EXPORT_TOOLS:
            cmd += ["--with", tool]
        cmd += ["python", str(Path(__file__).with_name("ner_export.py")), str(path)]
        done = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603 (fixed arguments)
        if done.returncode != 0:
            raise NameModelMissing(f"The name model export failed: {done.stderr.strip()[-500:]}")
        if any(_sha256(path / f) != sha for f, sha in ONNX_SHA256.items()):
            for f in ONNX_SHA256:
                (path / f).unlink(missing_ok=True)
            raise NameModelMissing("The exported model didn't match its pinned SHA-256, so it wasn't kept.")
    if not ready(path):
        raise NameModelMissing(f"The name model at {path} still isn't complete.")
    for f in RUNTIME_FILES:
        (path / f).chmod(0o644)  # readable by a server running as another user, as PACT does on Arrakis
    return path


def _chunks(text: str):
    start = 0
    while start < len(text):
        end = min(len(text), start + CHUNK_CHARS)
        if end < len(text):
            cut = text.rfind("\n", start, end)
            if cut <= start:
                cut = text.rfind(" ", start, end)
            end = cut + 1 if cut > start else end
        yield start, text[start:end]
        start = end


def _merge(entities: list[dict]) -> list[dict]:
    """The pipeline sometimes splits one name into pieces ("Tu" + "nde Adeyemi"); join touching pieces."""
    out: list[dict] = []
    for e in sorted(entities, key=lambda x: x["start"]):
        if out and out[-1]["entity_group"] == e["entity_group"] and e["start"] - out[-1]["end"] <= 1:
            out[-1] = {**out[-1], "end": e["end"], "score": min(float(out[-1]["score"]), float(e["score"]))}
        else:
            out.append({**e, "score": float(e["score"])})
    return out


def _is_street(text: str, start: int, end: int) -> bool:
    return bool(HOUSE_NUMBER_RE.search(text[max(0, start - 8) : start])) or bool(re.match(r"\d", text[start:end]))


def main(argv: list[str]) -> int:
    if argv[:1] != ["setup"]:
        print("usage: python -m oe_redact.ner setup [--quiet]", file=sys.stderr)
        return 2
    quiet = "--quiet" in argv
    said: list[str] = []

    def say(message: str) -> None:
        said.append(message)
        if not quiet:
            print(message, flush=True)

    try:
        path = setup(say=say)
    except (NameModelMissing, OSError) as exc:
        print(f"Name model: {exc}", file=sys.stderr)
        return 1
    if said and not quiet:  # silent when everything was already in place
        print(f"Name model ready at {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
