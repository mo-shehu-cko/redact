"""Redaction of people's names, contact details, addresses, references and merchant names before text goes to a
model. `Redactor().case().redact(text)` is the usual entry point; see `oe_redact.redactor`."""

from oe_redact.engine import PUBLIC_BODIES, PUBLIC_ENDINGS, PUBLIC_NAMES
from oe_redact.redactor import (
    CaseRedactor,
    Redacted,
    RedactedDocument,
    RedactionRefused,
    Redactor,
    Report,
)

__all__ = [
    "PUBLIC_BODIES",
    "PUBLIC_ENDINGS",
    "PUBLIC_NAMES",
    "CaseRedactor",
    "Redacted",
    "RedactedDocument",
    "RedactionRefused",
    "Redactor",
    "Report",
]
