"""A second opinion on person names: Strands Decider, a local model that reads a phrase in its sentence and answers
which type it is (person, merchant, regulator, institution, provider, and others) with a confidence.

The engine asks it twice. Before a detected phrase becomes a new person, a keep type (regulator, institution,
provider, currency) at `KEEP_AT` or above leaves it readable: "Goldman Sachs settles our funds". When the cue was
strong (a confident name-model hit or a title), the keep type needs `KEEP_AT_STRONG`. After a text is
redacted, a leftover name-like phrase it calls a person at `PERSON_AT` or above is redacted as one: a name no other
rule found. A listed person is never asked about.

The Decider runs on torch, which the app's own environment doesn't have, so `StrandsJudge` starts
`strands_worker.py` under the Python that has `strands_decider` installed and talks to it in JSON lines. Any callable
`(phrase, context) -> (type, confidence)` can stand in for it, as the tests do."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Protocol

KEEP_TYPES = frozenset({"regulator", "institution", "provider", "currency"})
# On Mo's 3,768 labelled spans no person got a keep type at any confidence, and a keep type at 0.5 or above leaves
# 56 of the 99 keep names the engine took for people readable
KEEP_AT = 0.5
# a phrase the name model was sure of, or one after a title, needs more to be kept: the veto then overrules two cues
KEEP_AT_STRONG = 0.8
# Wrong "person" answers on those labels reached 0.64; on an invented set, a firm named after people
# ("Moore Kingston Smith") reached 0.94. 0.8 adds names the rules missed without guessing at most of those.
PERSON_AT = 0.8
CONTEXT_CHARS = 300

WORKER = Path(__file__).with_name("strands_worker.py")
DEFAULT_PYTHON = Path.home() / "Dev/strands-decider-spike/.venv/bin/python"
DEFAULT_CHECKPOINT = Path.home() / "Dev/strands-decider-spike/models/decider"


class Judge(Protocol):
    def __call__(self, phrase: str, context: str) -> tuple[str, float]: ...


class JudgeMissing(RuntimeError):
    """`judge="strands"` was asked for, but its Python or checkpoint isn't there."""


def window(phrase: str, context: str) -> tuple[str, str]:
    """The text before and after the first copy of `phrase` in `context`, `CONTEXT_CHARS` each side."""
    i = context.lower().find(phrase.lower())
    if i < 0:
        return "", ""
    return context[max(0, i - CONTEXT_CHARS) : i], context[i + len(phrase) : i + len(phrase) + CONTEXT_CHARS]


class StrandsJudge:
    """Strands Decider in a worker process, started on the first question. `python` is the interpreter with
    `strands_decider` installed (`OE_STRANDS_PYTHON`), `checkpoint` the Decider's folder (`OE_STRANDS_CHECKPOINT`)."""

    _proc: subprocess.Popen | None = None

    def __init__(self, python: str | None = None, checkpoint: str | None = None, device: str | None = None):
        self.python = Path(python or os.environ.get("OE_STRANDS_PYTHON") or DEFAULT_PYTHON)
        self.checkpoint = Path(checkpoint or os.environ.get("OE_STRANDS_CHECKPOINT") or DEFAULT_CHECKPOINT)
        self.device = device or os.environ.get("OE_STRANDS_DEVICE") or "mps"
        if not self.python.is_file():
            raise JudgeMissing(f"no Python for Strands Decider at {self.python}; set OE_STRANDS_PYTHON")
        if not self.checkpoint.is_dir():
            raise JudgeMissing(f"no Strands Decider checkpoint at {self.checkpoint}; set OE_STRANDS_CHECKPOINT")

    def _start(self) -> subprocess.Popen:
        env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
        proc = subprocess.Popen(
            [str(self.python), "-I", str(WORKER), "--checkpoint", str(self.checkpoint), "--device", self.device],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            env=env,
        )
        ready = proc.stdout.readline()
        if json.loads(ready or "{}").get("ready") is not True:
            proc.kill()
            raise RuntimeError("Strands Decider didn't start")
        return proc

    def __call__(self, phrase: str, context: str) -> tuple[str, float]:
        if self._proc is None or self._proc.poll() is not None:
            self._proc = self._start()
        before, after = window(phrase, context)
        self._proc.stdin.write(json.dumps({"phrase": phrase, "before": before, "after": after}) + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline()
        if not line:
            raise RuntimeError("Strands Decider stopped")
        ans = json.loads(line)
        return str(ans["choice"]), float(ans["confidence"])

    def close(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.stdin.close()
            try:
                self._proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None

    def __del__(self):
        self.close()


def make_judge(judge) -> Judge | None:
    """None stays None, "strands" starts Strands Decider, a callable is used as it is."""
    if judge is None or callable(judge):
        return judge
    if judge == "strands":
        return StrandsJudge()
    raise ValueError(f"judge is None, 'strands', or a callable, not {judge!r}")
