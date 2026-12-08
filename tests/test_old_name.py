"""`oe_redact`, the old name, is `redact`."""

from __future__ import annotations

import subprocess
import sys


def test_the_old_name_gives_the_same_modules():
    import oe_redact.engine
    from oe_redact.files import read_bytes

    import oe_redact
    import redact
    import redact.engine
    import redact.files

    assert oe_redact.Redactor is redact.Redactor
    assert oe_redact.engine is redact.engine and read_bytes is redact.files.read_bytes


def test_the_old_name_runs_as_a_module():
    out = subprocess.run([sys.executable, "-m", "oe_redact.ner"], capture_output=True, text=True)
    assert out.returncode == 2 and "python -m redact.ner setup" in out.stderr
