"""Traces for redaction runs, through TraceAct, so a run can be looked at later to see why it gave the result it did:
which rules made each placeholder, and which kept or skipped a name.

A trace holds no text from the input, no file name, and no `source` (each can name a merchant or a person): only sizes,
short hashes, counts by category, placeholder names such as [PERSON-3] with the rule that made each, and counts of the
rules' decisions. Traces are written only when the app using the redactor has set TraceAct up with a sink (PACT does,
in pact.tracing); without that, or without TraceAct installed, starting one does nothing.
"""

from __future__ import annotations

import contextlib
import hashlib
from collections import Counter


class _Off:
    """Stands in for a trace when tracing is off."""

    def step(self, *args, **kwargs):
        pass

    def input(self, *args, **kwargs):
        pass

    def output(self, *args, **kwargs):
        pass

    def set_meta(self, *args, **kwargs):
        pass

    def event(self, *args, **kwargs):
        pass


OFF = _Off()


def start(action: str, kind: str = "app"):
    """A context manager giving a TraceAct trace for `action`, or a stand-in that records nothing."""
    try:
        import traceact
        from traceact.config import get_package_sinks
    except ImportError:
        return contextlib.nullcontext(OFF)
    if not get_package_sinks():  # the app hasn't asked for traces, so none go to the console either
        return contextlib.nullcontext(OFF)
    return traceact.ActionTrace.start(action=action, kind=kind, actor="oe_redact")


KINDS = frozenset({"text", "spreadsheet", "pdf", "email", "word", "zip", "image"})


def kind(name: str) -> str:
    """A document's kind for a trace: one of the reader's own kinds, or "other". A skipped file's kind is its
    suffix, which can be part of a person's name ("Kemi.Okafor"), so it's never traced as it is."""
    return name if name in KINDS else "other"


class Failed(Exception):
    """Raised inside a trace so TraceAct marks it failed, carrying only the failure's type ("refused",
    "OSError"); the error itself is raised again once the trace has closed, so its message is never recorded."""


def short_hash(data: bytes | str) -> str:
    """The first 16 characters of a SHA-256, to match a trace to its input without holding the input."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()[:16]


def since(now: Counter, before: Counter) -> dict[str, int]:
    """What a counter gained between two points, with nothing at zero."""
    return {k: n - before.get(k, 0) for k, n in sorted(now.items()) if n - before.get(k, 0)}
