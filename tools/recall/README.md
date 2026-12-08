# Redaction recall labels

These tools measure how much personal detail the redactor catches, against labels a person made by hand. It counts recall, precision, and false positives by label type. It doesn't change any redaction rule.

| File | What it does |
|---|---|
| `label.py` and `page.html` | A labelling page on 127.0.0.1. It shows each file's text the way the redactor reads it, and saves labels as you go. |
| `score.py` | Runs the redactor on the labelled files and reports counts only. |
| `make_zip.py` | Builds the zip a second reviewer installs, with pinned copies of the file readers. |
| `common.py` | Reads files and their hashes, and handles where labels are kept. |

## Labelling

```bash
~/Dev/pact/.venv/bin/python tools/recall/label.py --reviewer "Your Name" --folder "/path/to/one case"
```

For the golden set, run it once on the whole folder with `--map`. The page then lists only the 8 golden cases, in map order, as "Case 07 · <file name>", and never shows a case's folder name:

```bash
~/Dev/pact/.venv/bin/python tools/recall/label.py --reviewer "Your Name" --folder "/path/to/golden cases" --map
```

- Select text, then press a number key or click a type: 1 person, 2 merchant or brand, 3 email, 4 phone, 5 address, 6 postcode, 7 account or card number.
- Label Checkout staff names as people. Don't label a city or a country on its own, and leave the town out of an address label.
- Without a mouse, Tab into a block of text, move with the arrow keys, and hold Shift to select. To remove a label, put the caret inside it and press Delete, or double-click it.
- The header's Dark mode switch overrides the system setting, and the page remembers it.
- Labels go to `~/Library/Application Support/oe-redact-labels/<reviewer>/`, one file per labelled file, named by its SHA-256. Each holds the file hash, the text hash, segment offsets, and types. It never holds a file name, a path, or any text. "Export labels" writes them all as one `labels-<name>-<date>.json`.

## Scoring

```bash
PYTHONPATH=/path/to/redact/src ~/Dev/pact/.venv/bin/python tools/recall/score.py \
  --folder "/path/to/golden cases" --map --labels "$HOME/Library/Application Support/oe-redact-labels" labels-ana-2026-12-02.json
```

- Run it once per redactor version, changing `PYTHONPATH`. The first line it prints is the redactor it loaded.
- `--map` reads the cases from the folder's own `_redaction-map.md` through PACT's `pact.judge.golden._cases`, in memory, and reports each case under the map's label ("Case 03") only. Without it, each top-level subfolder is a case, reported by position ("folder 2"), never by name.
- Files are matched to labels by the SHA-256 of their bytes. A file edited after labelling has a new hash, so it shows as "not found" and its new copy as a file with no labels. "Text changed since labelling" counts files with the same bytes whose text now reads differently, such as after a reader upgrade.
- `--map` keeps only the golden cases, picked the way PACT's golden run picks them: the case numbers in PACT's `deploy/arrakis/package.sh` (`GOLDEN_CASES`), each matched to its folder by the `golden_folder` column of the Salesforce case records. `--cases 01-08,13,15-21` picks map cases by number instead. If some golden cases aren't in the map yet, the run keeps the ones it has and says how many are missing; with none, it stops.
- A spreadsheet cell formatted as a date but holding a number too large for a date (often a phone or account number) is read as that number. Labels made before this change still count, except any on such a cell: those cells are left out of the recall figures until someone labels them again.
- With `--map`, a file the map names that isn't on disk is counted as "in the map, not on disk". A map without its map file, a label that isn't "Case NN", a label used twice, or a file in two cases stops the run.
- A label counts as found only when every character of it is replaced. A redaction that touches no label counts as a false positive.
- Where two reviewers labelled the same file, it reports how many of each one's labels overlap a label of the same type from the other.
- `--redactor module:function` uses an app's own case settings (merchant names, word lists). The function takes a case folder and returns a `CaseRedactor`.
- A file the redactor fails on is counted by error type only, so an error message can't print document text.
- `--json` prints the counts as JSON.

## Second reviewer

```bash
~/Dev/pact/.venv/bin/python tools/recall/make_zip.py --out ~/Desktop/redaction-labels.zip
```

The zip holds the page, the redactor's file reader, pypdf, pypdfium2, openpyxl, et_xmlfile, and a README with the steps. It needs Python 3.10 or later, because of pypdf, and a Mac with the same chip as the one that built it, because pypdfium2 carries pdfium's library. A Mac's built-in python3 is 3.9, and the page says so and names the fix.

## Opening the page

`label.py` prints a link and opens it. The link works once, for two minutes: it swaps itself for a cookie in that browser, so after that `http://127.0.0.1:<port>/` opens the page, across restarts, for a week. The secret behind the cookie is replaced when the page starts after a week, so old cookies and open tabs stop working then and the launcher gives a fresh link. To get a fresh link for a page that's already running, run the same command with `--link` (it needs `--port`). A Desktop `.command` file can do both: open a fresh link if the page answers at `/health`, or start it if not.
