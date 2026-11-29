# Changelog

## 29 Nov 2026

- A spreadsheet cell formatted as a date but holding a number too large for a date (often a phone or account number) is read as that number. It used to read as "#VALUE!", so the number never reached the redactor or the model; it now reaches the redactor like any other cell. In the same row, later cells' question text (`Segment.label`) includes the number. `Document.numbers_from_dates` lists the segments this changes.
- `files.read_bytes(name, data)` reads a file held in memory, such as an upload, with the same readers as `files.read`, which now calls it.
- Plain-text files decode as UTF-8 in every locale, with line endings made "\n", as `Path.read_text` gives on a Mac.
- openpyxl's warning for such a cell, and pypdf's note that it skipped a cross-reference pointing at the wrong place, no longer print. Every other pypdf message still reaches the app's logs.
- New `oe_redact.labels`: reading a file for labelling (`read_for_labels`), the text hash, label types, label checks, and the label record and export format for recall labelling, shared by the labelling page on a Mac, PACT's /labelling page, and the scoring script.
