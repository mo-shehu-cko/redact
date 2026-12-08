"""Score the redactor against Redaction labels: recall, precision and false positives, by label type. Counts only.

    python score.py --folder "/path/to/golden cases" --labels "~/Library/Application Support/oe-redact-labels"

`--folder` holds the labelled files, one subfolder per case (or one case's files). With `--map`, the cases come from the
folder's own map instead, read in memory by the app's function (PACT's `pact.judge.golden:_cases` by default), and are
reported under the map's labels ("Case 03") only. Without it, cases are reported by position ("folder 2"), never by
name, because a folder's name may be a merchant's. `--labels` takes reviewer folders,
single label files, or exported labels-<name>-<date>.json files, in any mix. Files are matched to labels by their
SHA-256, so names and paths don't matter. It runs whichever redact is on the path, so run it once per redactor
version (PYTHONPATH=/path/to/redact/src) and compare. It prints the version it loaded.

A label counts as found only when every character of it is replaced in the redactor's output. A redaction counts as a
false positive when it touches no label. Both reviewers' labels are scored separately, and where two reviewers labelled
the same file, their agreement is reported too.

`--redactor module:function` names a function that takes a case folder and returns a `CaseRedactor`, so the score can
use the settings an app uses (its merchant names and word lists). Without it, `Redactor().case()` is used.
"""

from __future__ import annotations

import argparse
import difflib
import importlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402

TOKEN = "\x00"
# every placeholder the redactor writes, with or without a number: "[PERSON-1]", "[PHONE]", "[SIGNATURE REMOVED]"
PLACEHOLDER_RE = re.compile(r"\[[A-Z][A-Z ]*(?:-\d+)?\]")


def _equal_map(a: str, b: str):
    """Opcodes aligning a to b, as (tag, a_start, a_end, b_start, b_end)."""
    return difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()


def alignment(raw: str, normalised: str, output: str, token_re):
    """For one segment: which characters of `raw` survive into `output`, and the spans of `raw` each redaction
    replaced. Placeholders in the output are masked first, so a letter inside "[PERSON-1]" can't line up with the
    original text."""
    masked = token_re.sub(TOKEN, output)
    # raw -> normalised: each raw character's position in the normalised text (a changed character maps to its block)
    to_norm = [0] * (len(raw) + 1)
    for tag, a0, a1, b0, b1 in _equal_map(raw, normalised):
        for k in range(a0, a1):
            to_norm[k] = b0 + (k - a0) if tag == "equal" else b0
        to_norm[a1] = b1
    to_norm_end = list(to_norm)
    for tag, a0, a1, _b0, b1 in _equal_map(raw, normalised):
        if tag != "equal":
            for k in range(a0, a1):
                to_norm_end[k + 1] = max(to_norm_end[k + 1], b1)
    kept = [False] * len(normalised)
    redactions = []  # spans of the normalised text that a placeholder replaced
    for tag, a0, a1, b0, b1 in _equal_map(normalised, masked):
        if tag == "equal":
            for k in range(a0, a1):
                kept[k] = True
        elif TOKEN in masked[b0:b1] and a1 > a0:
            redactions.append((a0, a1))

    def survives(start: int, end: int) -> bool:
        a, b = to_norm[start], max(to_norm_end[end], to_norm[start] + 1)
        return any(kept[a:b])

    def norm_span(start: int, end: int) -> tuple[int, int]:
        return to_norm[start], max(to_norm_end[end], to_norm[start] + 1)

    return survives, norm_span, redactions


def load_factory(spec: str | None):
    if not spec:
        from redact import Redactor

        return lambda folder: Redactor().case()
    module, _, name = spec.partition(":")
    return getattr(importlib.import_module(module), name)


def folder_cases(folder: Path) -> list[tuple[str, Path, list[Path]]]:
    """One case per top-level subfolder, plus one for files directly in the folder. Cases are labelled by position
    ("folder 1"), never by name, because a folder's name may be a merchant's."""
    out = []
    loose = [p for p in sorted(folder.iterdir()) if p.is_file() and not p.name.startswith(".")]
    if loose:
        out.append(("top level", folder, loose))
    subs = [d for d in sorted(folder.iterdir()) if d.is_dir() and not d.name.startswith(".")]
    for n, d in enumerate(subs, start=1):
        out.append((f"folder {n}", d, common.case_files(d)))
    return out


map_cases = common.map_cases


def score(
    cases: list[tuple[str, Path, list[Path]]], label_paths: list[Path], factory, hide=(), case_names=None
) -> dict:
    """With `hide` (`redact.hide`), each case hides those types too, and a label of a hidden keep type counts as one
    to find, not one to keep. `case_names` maps a case's label to the names it knows by type
    ({"Case 03": {"institution": [...]}}), given to the case before any file is read."""
    import redact
    from redact.engine import normalise
    from redact.hide import hide_types
    from redact.redactor import RedactionRefused

    hide = hide_types(hide)
    keep = common.KEEP - hide

    records = common.all_label_records(label_paths)
    by_sha = defaultdict(list)
    for r in records:
        by_sha[r["file_sha256"]].append(r)

    by_case = {}
    seen = set()
    unlabelled = 0
    not_on_disk = 0
    for label, case_folder, files in cases:
        items = []
        for path in files:
            if not path.is_file():
                not_on_disk += 1
                continue
            sha = common.sha256_bytes(path.read_bytes())
            if sha in seen:
                continue  # a copy of a file already counted, in this case or another
            if sha in by_sha:
                items.append((sha, path))
                seen.add(sha)
            else:
                unlabelled += 1
        by_case[label] = (case_folder, items)

    out = {
        "redactor": str(Path(redact.__file__).resolve().parent),
        "label_records": len(records),
        "files_found": len(seen),
        "files_missing": len(set(by_sha) - seen),
        "files_unlabelled": unlabelled,
        "files_not_on_disk": not_on_disk,
        "text_mismatch": 0,
        "old_pdf_reading": 0,
        "refused_files": 0,
        "failed_files": {},
        "not_marked_done": 0,
        "reviewers": {},
        "cases": {},
        "agreement": {},
        "hide": sorted(hide),
        "hidden": {},
    }
    hidden = Counter()
    asked, capped = [], 0
    stats = defaultdict(
        lambda: {
            "labels": Counter(),
            "found": Counter(),
            "kept": Counter(),
            "hit": Counter(),
            "redactions": 0,
            "on_label": 0,
        }
    )
    per_case = defaultdict(lambda: defaultdict(Counter))  # case -> reviewer -> labels, found, redactions, on_label
    pair_spans = defaultdict(dict)  # file sha -> reviewer -> [(segment, norm start, norm end, type)]

    for case, (case_folder, items) in by_case.items():
        if not items:
            continue
        try:
            cr = factory(case_folder)
            if hide:
                cr.hide = hide
            if case_names and case in case_names:
                cr.give_names(**case_names[case])
            if hasattr(cr, "prepare_documents"):
                cr.prepare_documents([path for _, path in items])
        except Exception as exc:  # noqa: BLE001
            kind = type(exc).__name__
            out["failed_files"][kind] = out["failed_files"].get(kind, 0) + len(items)
            continue
        for sha, path in sorted(items, key=lambda x: str(x[1])):
            ft = common.read_file(path)
            texts = [t for _, t in ft.segments]
            usable = {id(r): common.usable_labels(r, ft) for r in by_sha[sha]}
            current = [r for r in by_sha[sha] if usable[id(r)] is not None]
            old = [r for r in by_sha[sha] if usable[id(r)] is None and common.on_old_pdf_reading(r, ft, path)]
            out["old_pdf_reading"] += len(old)
            out["text_mismatch"] += len(by_sha[sha]) - len(current) - len(old)
            if not current:
                continue
            try:
                red = cr.document(path)
            except RedactionRefused:
                out["refused_files"] += len(current)
                continue
            except Exception as exc:  # noqa: BLE001
                # an error from an app's redactor may quote the document, so only its type is kept
                kind = type(exc).__name__
                out["failed_files"][kind] = out["failed_files"].get(kind, 0) + 1
                continue
            for report in red.reports:
                hidden.update(getattr(report, "hidden", {}))
            outputs = [t for _, t in red.segments]
            aligned = [
                alignment(raw, normalise(raw), outputs[i], PLACEHOLDER_RE) if i < len(outputs) else None
                for i, raw in enumerate(texts)
            ]
            for record in current:
                if not record.get("done"):
                    out["not_marked_done"] += 1
                reviewer = record["reviewer"]
                s = stats[reviewer]
                c = per_case[case][reviewer]
                labels = common.check_labels({"labels": usable[id(record)]}, texts)
                spans_by_seg = defaultdict(list)
                for lab in labels:
                    al = aligned[lab["segment"]]
                    if lab["type"] in keep:
                        # a name to leave as it is: any redaction touching it is over-redaction
                        s["kept"][lab["type"]] += 1
                        if al is not None:
                            x, y = al[1](lab["start"], lab["end"])
                            s["hit"][lab["type"]] += any(a < y and x < b for a, b in al[2])
                        continue
                    s["labels"][lab["type"]] += 1
                    c["labels"] += 1
                    if al is None:
                        continue
                    survives, norm_span, _ = al
                    if not survives(lab["start"], lab["end"]):
                        s["found"][lab["type"]] += 1
                        c["found"] += 1
                    spans_by_seg[lab["segment"]].append(norm_span(lab["start"], lab["end"]))
                    pair_spans[sha].setdefault(reviewer, []).append(
                        (lab["segment"], *norm_span(lab["start"], lab["end"]), lab["type"])
                    )
                for i, al in enumerate(aligned):
                    if al is None:
                        continue
                    for a, b in al[2]:
                        s["redactions"] += 1
                        c["redactions"] += 1
                        if any(a < y and x < b for x, y in spans_by_seg.get(i, [])):
                            s["on_label"] += 1
                            c["on_label"] += 1
        run = getattr(cr, "_run", None)
        if run is not None:  # judge calls this case made, for the time a judge costs
            asked.append(run.why["judge.asked"])
            capped += bool(run.why["judge.capped"])

    for reviewer, s in sorted(stats.items()):
        by_type = {}
        for kind in (k for k in common.TYPES if k not in keep):
            n, f = s["labels"][kind], s["found"][kind]
            by_type[kind] = {"labels": n, "found": f, "missed": n - f, "recall": round(f / n, 3) if n else None}
        total, found = sum(s["labels"].values()), sum(s["found"].values())
        out["reviewers"][reviewer] = {
            "by_type": by_type,
            "labels": total,
            "found": found,
            "recall": round(found / total, 3) if total else None,
            "redactions": s["redactions"],
            "false_positives": s["redactions"] - s["on_label"],
            "precision": round(s["on_label"] / s["redactions"], 3) if s["redactions"] else None,
            "keep": {k: {"labels": s["kept"][k], "redacted": s["hit"][k]} for k in sorted(keep)},
        }

    for case, reviewers in per_case.items():
        for reviewer, c in sorted(reviewers.items()):
            out["cases"].setdefault(case, {})[reviewer] = {
                "labels": c["labels"],
                "found": c["found"],
                "recall": round(c["found"] / c["labels"], 3) if c["labels"] else None,
                "redactions": c["redactions"],
                "false_positives": c["redactions"] - c["on_label"],
                "precision": round(c["on_label"] / c["redactions"], 3) if c["redactions"] else None,
            }

    agree = Counter()
    for spans in pair_spans.values():
        names = sorted(spans)
        for i, a in enumerate(names):
            for b in names[i + 1 :]:
                key = f"{a} / {b}"
                for mine, theirs, side in ((spans[a], spans[b], "a_matched"), (spans[b], spans[a], "b_matched")):
                    for seg, x, y, kind in mine:
                        hit = any(s2 == seg and k2 == kind and x < y2 and x2 < y for s2, x2, y2, k2 in theirs)
                        agree[(key, side)] += hit
                        agree[(key, side.replace("matched", "labels"))] += 1
                agree[(key, "files")] += 1
    for (key, field), n in agree.items():
        out["agreement"].setdefault(key, {})[field] = n
    out["hidden"] = dict(sorted(hidden.items()))
    if any(asked):
        ordered = sorted(asked)
        out["judge_asked"] = {"cases": len(ordered), "median": ordered[len(ordered) // 2], "max": ordered[-1]}
        out["judge_capped_cases"] = capped
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description="Score the redactor against Redaction labels. Counts only.")
    parser.add_argument("--folder", required=True, help="the folder of case files that were labelled")
    parser.add_argument(
        "--map",
        nargs="?",
        const=common.PACT_MAP,
        help="read the cases from the folder's own map with this module:function (default pact.judge.golden:_cases)",
    )
    parser.add_argument(
        "--cases", help='with --map, these map cases instead of the golden ones, by number: "01-08,13,15-21"'
    )
    parser.add_argument("--labels", required=True, nargs="+", help="label folders or exported label files")
    parser.add_argument("--redactor", help="module:function returning a CaseRedactor for a case folder")
    parser.add_argument(
        "--hide",
        nargs="+",
        default=(),
        help="also hide these types: regulator, institution, provider, currency, checkout, date, or all",
    )
    parser.add_argument(
        "--case-names",
        help='a JSON file, kept outside the repo, of names each case knows: {"Case 03": {"institution": [...]}}',
    )
    parser.add_argument("--json", action="store_true", help="print JSON only")
    args = parser.parse_args(argv)
    folder = Path(args.folder).expanduser()
    cases = (
        map_cases(folder, args.map, only=common.case_numbers(args.cases) if args.cases else None)
        if args.map
        else folder_cases(folder)
    )
    case_names = json.loads(Path(args.case_names).expanduser().read_text()) if args.case_names else None
    result = score(
        cases, [Path(p).expanduser() for p in args.labels], load_factory(args.redactor), args.hide, case_names
    )
    if args.json:
        print(json.dumps(result, indent=1))
        return
    print(f"Redactor: {result['redactor']}")
    print(
        f"Files scored: {result['files_found']}, not found: {result['files_missing']}, "
        f"text changed since labelling: {result['text_mismatch']}, "
        f"made on the old PDF reading, label again: {result['old_pdf_reading']}, "
        f"refused by the redactor: {result['refused_files']}, "
        f"not marked done: {result['not_marked_done']}, files with no labels: {result['files_unlabelled']}, "
        f"in the map, not on disk: {result['files_not_on_disk']}"
    )
    if result["hide"]:
        print(
            f"Hiding: {', '.join(result['hide'])}; hidden: "
            + (", ".join(f"{k} {n}" for k, n in result["hidden"].items()) or "none")
        )
    if result["failed_files"]:
        print(
            "Files the redactor failed on, by error type: "
            + ", ".join(f"{k} {n}" for k, n in sorted(result["failed_files"].items()))
        )
    for reviewer, r in result["reviewers"].items():
        print(
            f"\n{reviewer}: recall {r['recall']} ({r['found']} of {r['labels']}), precision {r['precision']}, "
            f"false positives {r['false_positives']} of {r['redactions']} redactions"
        )
        print(f"  {'type':<10}{'labels':>8}{'found':>8}{'missed':>8}{'recall':>8}")
        for kind, t in r["by_type"].items():
            if t["labels"]:
                print(f"  {kind:<10}{t['labels']:>8}{t['found']:>8}{t['missed']:>8}{t['recall']:>8}")
        if any(k["labels"] for k in r["keep"].values()):
            print(f"  {'to keep':<12}{'labels':>8}{'redacted':>10}")
            for kind, k in r["keep"].items():
                if k["labels"]:
                    print(f"  {kind:<12}{k['labels']:>8}{k['redacted']:>10}")
    if result["cases"]:
        print(f"\n  {'case':<12}{'reviewer':<22}{'labels':>8}{'found':>8}{'recall':>8}{'false pos':>11}")
        for case, reviewers in result["cases"].items():
            for reviewer, c in reviewers.items():
                print(
                    f"  {case:<12}{reviewer[:21]:<22}{c['labels']:>8}{c['found']:>8}{str(c['recall']):>8}"
                    f"{c['false_positives']:>11}"
                )
    for key, a in result["agreement"].items():
        print(
            f"\nAgreement {key} on {a.get('files', 0)} files: {a.get('a_matched', 0)} of {a.get('a_labels', 0)} "
            f"and {a.get('b_matched', 0)} of {a.get('b_labels', 0)} labels match the other reviewer's"
        )


if __name__ == "__main__":
    main()
