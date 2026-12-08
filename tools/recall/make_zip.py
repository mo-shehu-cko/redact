"""Build the zip a second reviewer installs: the labelling page, the redactor's file reader, and pinned copies of pypdf,
openpyxl and et_xmlfile, so their Mac reads each file the way the scoring does. No redactor and no case data.

    python make_zip.py --out ~/Desktop/redaction-labels.zip
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import sys
import zipfile
from pathlib import Path

if sys.version_info < (3, 10):  # noqa: UP036
    sys.exit(f"This needs Python 3.10 or later, and this is {sys.version.split()[0]}.")

HERE = Path(__file__).resolve().parent
READER = HERE.parent.parent / "src" / "redact" / "files.py"
# pypdfium2 comes as three packages, with pdfium's library built for this Mac's chip (Apple silicon here), so the zip
# runs on a Mac with the same chip
VENDOR = ("pypdf", "pypdfium2", "pypdfium2_raw", "pypdfium2_cfg", "openpyxl", "et_xmlfile")
DIST = {"pypdfium2_raw": "pypdfium2", "pypdfium2_cfg": "pypdfium2"}

INSTRUCTIONS = """Redaction labels: setup for a second reviewer

1. Unzip this folder anywhere, for example on your Desktop.
2. Put the case's attachments in one folder, exactly as Salesforce downloaded them. Don't open and re-save them.
3. Open Terminal and check your Python with: python3 --version
   It needs 3.10 or later, on a Mac with Apple silicon (Apple menu > About This Mac shows an M chip).
   If it shows 3.9, install Python 3.13 from https://www.python.org/downloads/macos/
   (or ask IT), and use python3.13 in place of python3 below.
4. Run (with your own name and the folder's path):

   python3 ~/Desktop/redaction-labels/label.py --reviewer "Your Name" --folder ~/Downloads/case-files

5. Your browser opens the page. For each file, select every personal detail and press its number key:
   1 person, 2 merchant or brand, 3 email, 4 phone, 5 address, 6 postcode, 7 account or card number,
   8 website or handle.
   Label Checkout staff names as people. Don't label cities or countries on their own, and leave the town out
   of an address label. To remove a label, put the caret inside it and press Delete, or double-click it.
   Without a mouse: Tab into the text, move with the arrow keys, and hold Shift to select.
6. Click "Mark file done" when a file is finished. Labels save as you go.
7. When every file is done, click "Export labels" and email the file it saves to Mo.

The export holds your name, file fingerprints, positions and label types: no names or text from the files,
and no file names.
Nothing leaves your Mac until you email the export.

Pinned readers: {versions}
"""


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build the reviewer zip.")
    parser.add_argument("--out", required=True, help="where to write the zip")
    args = parser.parse_args(argv)
    out = Path(args.out).expanduser()
    versions = []
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name in ("label.py", "common.py", "page.html"):
            z.write(HERE / name, f"redaction-labels/{name}")
        z.write(READER, "redaction-labels/oe_files.py")
        z.write(READER.with_name("labels.py"), "redaction-labels/oe_labels.py")
        for package in VENDOR:
            root = Path(importlib.util.find_spec(package).origin).parent
            if package not in DIST:
                dist = importlib.metadata.distribution(package)
                versions.append(f"{package} {dist.version}")
                # each package's licence files go with its code
                for f in dist.files or []:
                    if f.parts[0].endswith(".dist-info") and any(
                        part.upper().startswith(("LICEN", "COPYING", "BUILD_LICEN")) for part in f.parts[1:]
                    ):
                        rel = "/".join(f.parts[1:])
                        z.write(f.locate(), f"redaction-labels/vendor/licences/{package}/{rel}")
            for f in sorted(root.rglob("*")):
                if f.is_file() and "__pycache__" not in f.parts and f.suffix != ".pyc":
                    z.write(f, f"redaction-labels/vendor/{package}/{f.relative_to(root)}")
        dylib = Path(importlib.util.find_spec("pypdfium2_raw").origin).parent / "libpdfium.dylib"
        versions.append(f"libpdfium.dylib sha256 {hashlib.sha256(dylib.read_bytes()).hexdigest()}")
        z.writestr("redaction-labels/README.txt", INSTRUCTIONS.format(versions=", ".join(versions)))
    print(f"Wrote {out} with {sys.executable}'s packages ({', '.join(versions)})")


if __name__ == "__main__":
    main()
