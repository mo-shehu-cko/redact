"""The redaction labelling page: mark every personal detail in a case's files, on your own Mac.

    python3 label.py --reviewer "Your Name" --folder "/path/to/case folder"

It opens a page in your browser at 127.0.0.1. The page shows each file's text the way the redactor reads it. Select
some text and press a number key (or click a type) to label it. Labels are saved as you go, to
~/Library/Application Support/oe-redact-labels/<your name>/, as hashes, offsets and types only. "Export" writes one
file of your labels to email. Nothing leaves your Mac, and the page only listens on this computer.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402

COOKIE = "oe_labels"
LINK_SECONDS = 120  # how long a one-time link from the launcher works
COOKIE_DAYS = 7  # the cookie lasts a week, and the secret it's made from is replaced after a week
NO_ACCESS = (
    b"<!doctype html><meta charset=utf-8><title>Redaction labels</title>"
    b"<p style='font:16px system-ui;margin:2em'>This page needs a fresh link. Double-click "
    b"<b>Redaction labels.command</b> on your Desktop, or run label.py again.</p>"
)


def page_token(reviewer: str, renew: bool = True) -> str:
    """The page's secret, kept in the reviewer's labels folder (mode 600), so a restart keeps an open tab saving and
    the browser's cookie working. It's never in a link: links carry a one-time code made from it. A link (symlink) at
    its place is removed, never followed. (Before 2 Dec 2026 the secret sat in the link as ?t=, under .page-token;
    that file is removed, so a link in browser history stops working.)"""
    folder = common.reviewer_dir(reviewer)
    legacy = folder / ".page-token"
    if legacy.is_symlink() or legacy.is_file():
        legacy.unlink()
    path = folder / ".page-secret"
    if path.is_dir() and not path.is_symlink():
        sys.exit(f"{path} is a folder. Remove it, then start the page again.")
    if path.is_symlink():
        path.unlink()
    if path.is_file():
        path.chmod(0o600)
        token = path.read_text().strip()
        # --link passes renew=False: the running page holds the secret it started with, even if it's a week old
        if len(token) >= 32 and (not renew or time.time() - path.stat().st_mtime < COOKIE_DAYS * 86400):
            return token
        path.unlink()  # too short, or a week old: a new secret, so old cookies and tabs stop working
    token = secrets.token_urlsafe(24)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)
    return token


def one_time_code(secret: str, now: float | None = None) -> str:
    """A code for the page's link: the time and a MAC of it under the secret. It works once, for LINK_SECONDS."""
    stamp = str(int(time.time() if now is None else now))
    mac = hmac.new(secret.encode(), f"link:{stamp}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"{stamp}.{mac}"


def code_ok(secret: str, code: str, used: set, now: float | None = None) -> bool:
    stamp, _, mac = code.partition(".")
    if not stamp.isascii() or not stamp.isdigit() or code in used:
        return False
    now = time.time() if now is None else now
    if not 0 <= now - int(stamp) <= LINK_SECONDS:
        return False
    want = hmac.new(secret.encode(), f"link:{stamp}".encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(mac.encode(), want.encode()):
        return False
    used.add(code)
    return True


HEALTH = b"oe-labels ok"


def cookie_value(secret: str) -> str:
    """The cookie's value: a MAC of the secret, never the secret itself. Browsers send a 127.0.0.1 cookie to every port
    there, so another local server could log it; a logged cookie can't make links, and it stops working when the
    secret changes."""
    return hmac.new(secret.encode(), b"cookie", hashlib.sha256).hexdigest()


def link(port: int, secret: str) -> str:
    return f"http://127.0.0.1:{port}/?c={one_time_code(secret)}"


# what "Open the file" opens: only the kinds the reader reads. A merchant's attachment could be a script (.command,
# .sh), an installer (.pkg) or a web page or link (.html, .webloc), which `open` would run or load.
OPENABLE = {".pdf", ".docx", ".xlsx", ".txt", ".md", ".csv", ".json", ".log", ".tsv"}
# shown in Finder, not opened: an email would load remote images in Mail, a zip would unpack, and a workbook with
# macros could run them in Excel
REVEALED = {".zip", ".xlsm"}


def open_command(path: Path) -> list[str]:
    """The `open` command for a file. An email opens in TextEdit, so Mail doesn't load its remote images; a zip, a
    workbook with macros, or a kind the page doesn't know (a file with no extension) is shown in Finder, selected."""
    suffix = path.suffix.lower()
    if path.is_symlink() or path.resolve().suffix.lower() != suffix:
        # a link opens what it points to, so "notes.txt" pointing at a script would run it: show it in Finder only
        return ["open", "-R", "--", str(path)]
    if suffix == ".eml":
        return ["open", "-e", "--", str(path)]
    if suffix in REVEALED:
        return ["open", "-R", "--", str(path)]
    if suffix in OPENABLE:
        return ["open", "--", str(path)]
    return ["open", "-R", "--", str(path)]


def master_text(path: Path) -> set[str]:
    """Every question, section title, and guidance cell in PACT's pinned questionnaire master
    (rules/questionnaire-master.json), lower-cased with whitespace collapsed. It's Checkout's own template text, so it
    holds no merchant details."""
    pin = json.loads(path.read_text(encoding="utf-8"))
    out = set()
    for rows in pin.get("tabs", {}).values():
        for row in rows:
            texts = [row.get("question"), row.get("section"), *(row.get("template") or {}).values()]
            out.update(" ".join(t.split()).lower() for t in texts if isinstance(t, str) and t.strip())
    return out


class State:
    def __init__(self, folder: Path, reviewer: str, cases=None, master: set[str] | None = None):
        """`cases`: (label, source folder, files) per case, from an app's map. Without it, every file under `folder`.
        `master`: the questionnaire master's own text (questions, section titles, guidance), from master_text()."""
        self.folder = folder
        self.master = master or set()
        self.reviewer = reviewer
        self.token = page_token(reviewer)
        if cases is None:
            self.files = common.case_files(folder)
            self.names = [str(p.relative_to(folder)) for p in self.files]
            self.cases = [Path(n).parts[0] if len(Path(n).parts) > 1 else "" for n in self.names]
        else:
            # a case's folder name may be a merchant's, so the list shows the map's label and the file's own name
            rows = [(label, p) for label, _, files in cases for p in files if p.is_file()]
            self.names = [f"{label} · {p.name}" for label, p in rows]
            self.files = [p for _, p in rows]
            self.cases = [label for label, _ in rows]
        # a file saved more than once (the same bytes under another name) is listed once; its labels are the same
        first: dict[str, int] = {}
        keep, self.copies = [], {}
        for i, path in enumerate(self.files):
            sha = common.sha256_bytes(path.read_bytes())
            if sha in first:
                self.copies.setdefault(first[sha], []).append(self.names[i])
            else:
                first[sha] = len(keep)
                keep.append(i)
        self.files, self.names, self.cases = (
            [self.files[i] for i in keep],
            [self.names[i] for i in keep],
            [self.cases[i] for i in keep],
        )
        self.used_codes: set[str] = set()
        self._seen_in: dict[str, set[str]] = {}  # a segment's words -> the cases they appear in
        self._cache: dict[int, tuple] = {}
        self._lock = threading.Lock()
        # one writer at a time: a save, a label-all, or an undo reads a file's labels, changes them, and writes them
        self.write_lock = threading.RLock()

    def read(self, i: int):
        with self._lock:
            if i not in self._cache:
                self._cache[i] = common.read_file_with_context(self.files[i])
            return self._cache[i][0]

    def context(self, i: int) -> list[str]:
        self.read(i)
        return self._cache[i][1]

    # a cell that's only a tick box value or a question number, such as "FALSE", "iii.", "iii.1.g", or "3.1.2"; a plain
    # number, an amount ("250.000", "12.05"), a sort code ("12.34.56"), or a name or initial ("Vi", "V") never matches
    _ROMAN = r"(?=[ivx])x{0,3}(?:ix|iv|v?i{0,3})"
    FORM_ONLY = re.compile(
        rf"(?i:true|false)|{_ROMAN}(?:\.[0-9a-z]{{1,3}})*\.|{_ROMAN}(?:\.[0-9a-z]{{1,3}})+"
        r"|(?!\d\d\.\d\d\.\d\d\.?$)[1-9]\d?(?:\.[1-9]\d?){1,2}\.?"
    )
    TEMPLATE_CASES = 3  # other cases a cell's words must appear in; a parent company shared by two cases still shows

    def template(self, i: int) -> list[bool]:
        """For each of file i's segments, whether it's template text: a question, section title, or guidance cell from
        the questionnaire master, the same words in files from at least three other cases (a heading, an answer
        option), the same words as a cell earlier in the file, or only a tick box value or question number. The page can
        hide these; they're still read, redacted, and scored."""
        if not self._seen_in:  # built once, from every file, the first time the page asks for it
            seen: dict[str, set[str]] = {}
            for k in range(len(self.files)):
                for _, text in self.read(k).segments:
                    seen.setdefault(" ".join(text.split()).lower(), set()).add(self.cases[k])
            self._seen_in = seen
        mine = self.cases[i]
        out = []
        earlier: set[str] = set()  # a combined questionnaire repeats each answer on every tab: show the first only
        for _, text in self.read(i).segments:
            words = " ".join(text.split())
            low = words.lower()
            others = self._seen_in.get(low, set()) - {mine}
            out.append(
                len(others) >= self.TEMPLATE_CASES
                or low in self.master
                or low in earlier
                or bool(self.FORM_ONLY.fullmatch(words))
            )
            earlier.add(low)
        return out

    def revision(self, i: int) -> str:
        """A short hash of file i's labels and done mark as the page gets them. A save carries the revision its page
        drew, so a save from a page that's out of date (a label-all ran since) is refused, never written over it."""
        ft = self.read(i)
        record = common.load_labels(self.reviewer, ft.file_sha) or {}
        usable = common.usable_labels(record, ft) if record else None
        body = {"labels": usable or [], "done": bool(record.get("done")) if usable is not None else False}
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]

    def labels(self, i: int) -> list[dict]:
        """File i's saved labels that still fit its text, [] when none do."""
        ft = self.read(i)
        record = common.load_labels(self.reviewer, ft.file_sha) or {}
        return (common.usable_labels(record, ft) or []) if record else []

    def all_labels(self) -> list[dict]:
        """Every saved label with the text it covers, for the page's list of labels. The text comes from the file as
        read for this page and is never written anywhere."""
        out = []
        for i in range(len(self.files)):
            segments = self.read(i).segments
            for lab in self.labels(i):
                loc, text = segments[lab["segment"]]
                out.append({**lab, "file": i, "location": loc, "text": text[lab["start"] : lab["end"]][:200]})
        return out

    def scope(self, scope: str, i: int | None) -> list[int]:
        """The files a label-all covers: the open file, the files in its case, or every file."""
        if scope == "all":
            return list(range(len(self.files)))
        if i is None:
            return []
        if scope == "case":
            return [k for k, c in enumerate(self.cases) if c == self.cases[i]]
        return [i]

    def matches(self, phrase: str, ids: list[int], kind: str | None = None) -> list[dict]:
        """Every place `phrase` appears in the files, as a whole word or words, any case, with any space or line
        break between its words, that a label of type `kind` doesn't already cover exactly. Each carries `overlaps`:
        the labels it would replace, such as "Acme" inside "Acme Ltd". A file whose labels no longer fit its text is
        left out, so labelling it again starts from the page, never from a bulk action."""
        words = phrase.split()
        if not words or len(" ".join(words)) < 2:
            return []
        # for a person, a hyphen joins a name ("Kemi" isn't half of "Kemi-Arvelo"); for a brand it often doesn't
        # ("Wallester-issued"), so there a hyphen ends the word
        edge = r"[\w-]" if kind == "person" else r"\w"
        rx = re.compile(rf"(?<!{edge})" + r"\s+".join(map(re.escape, words)) + rf"(?!{edge})", re.I)
        return self._found(rx, ids, kind)

    def labelled(self, phrase: str, ids: list[int]) -> list[dict]:
        """Every label in the files whose text is `phrase`, any case, with any space or line break between its words,
        of any type: what "Remove every label" takes off."""
        want = " ".join(phrase.split()).lower()
        if len(want) < 2:
            return []
        out = []
        for i in ids:
            texts = [t for _, t in self.read(i).segments]
            for lab in self.labels(i):
                if " ".join(texts[lab["segment"]][lab["start"] : lab["end"]].split()).lower() == want:
                    out.append({"file": i, **lab})
        return out

    # a web address: http:// or https:// and everything up to a space or a bracket, less a sentence's last mark
    # (greedy, then the trailing marks cut in code: a lazy match with a look-ahead is slow on a long run of dots)
    WEB_RE = re.compile(r"https?://[^\s<>\"'()\[\]{}]+", re.I)

    def web_addresses(self, ids: list[int]) -> list[dict]:
        """Every web address (starting http:// or https://) in the files that isn't labelled as one already, with
        `overlaps` as `matches` gives them, for the reviewer to check before labelling them all."""
        return self._found(self.WEB_RE, ids, "url")

    def currencies(self, ids: list[int]) -> list[dict]:
        """Every currency or token the redactor's "currency" hide type finds (ISO codes, names, crypto names and
        tickers) that isn't labelled as one already, for the reviewer to check before labelling them all."""
        from redact import hide

        return self._found(hide._CURRENCY_RE, ids, "currency", hide.Hider._currency)

    def _found(self, rx: re.Pattern, ids: list[int], kind: str | None, check=None) -> list[dict]:
        web = rx is self.WEB_RE
        out = []
        for i in ids:
            ft = self.read(i)
            record = common.load_labels(self.reviewer, ft.file_sha) or {}
            if record and common.usable_labels(record, ft) is None:
                continue
            have = self.labels(i)
            for seg, (_, text) in enumerate(ft.segments):
                for m in rx.finditer(text):
                    start, end = m.start(), m.end()
                    if check is not None:
                        span = check(text, m)
                        if span is None:
                            continue
                        start, end = span
                    if web:
                        end = start + len(m.group(0).rstrip(".,;:!?"))
                        if end - start <= len("https://"):
                            continue  # only a scheme and punctuation
                    over = [x for x in have if x["segment"] == seg and start < x["end"] and x["start"] < end]
                    if any(x["start"] == start and x["end"] == end and x["type"] == kind for x in over):
                        continue  # labelled already, this span exactly, as this type
                    out.append({"file": i, "segment": seg, "start": start, "end": end, "overlaps": over})
        return out

    def add_labels(self, found: list[dict], kind: str, replace: bool = False) -> tuple[list[dict], list[dict]]:
        """Saves a label of `kind` on each place found, file by file, keeping each file's other labels and its done
        mark. A place that overlaps a label is skipped, or with `replace` the old label goes. Returns (added,
        removed), so an undo can put back what was removed."""
        if kind not in common.TYPES:
            raise ValueError(f"unknown label type {kind!r}")
        added, removed = [], []
        with self.write_lock:
            return self._add_labels(found, kind, replace, added, removed)

    def _add_labels(self, found, kind, replace, added, removed):
        for i in sorted({f["file"] for f in found}):
            ft = self.read(i)
            record = common.load_labels(self.reviewer, ft.file_sha) or {}
            here = [f for f in found if f["file"] == i and (replace or not f["overlaps"])]
            if not here:
                continue
            new = [{"segment": f["segment"], "start": f["start"], "end": f["end"], "type": kind} for f in here]
            have = self.labels(i)
            gone = [x for x in have if any(x in f["overlaps"] for f in here)]
            keep = [x for x in have if x not in gone]
            common.save_labels(
                self.reviewer, ft.file_sha, ft.text_sha, [t for _, t in ft.segments], keep + new, record.get("done")
            )
            added += [{"file": i, **lab} for lab in new]
            removed += [{"file": i, **lab} for lab in gone]
        return added, removed

    def remove_labels(self, items: list[dict], restore: list[dict] | None = None) -> int:
        """Undoes a label-all: removes the labels it added and puts back the ones it replaced, where nothing else
        has been labelled there since. Every other label stays as it is. Returns how many were removed."""
        with self.write_lock:
            return self._remove_labels(items, restore or [])

    def _remove_labels(self, items, restore):
        gone = 0
        for i in sorted({int(x["file"]) for x in [*items, *restore]}):
            if not 0 <= i < len(self.files):
                continue
            key = lambda x: (int(x["segment"]), int(x["start"]), int(x["end"]), str(x["type"]))  # noqa: E731
            drop = {key(x) for x in items if int(x["file"]) == i}
            ft = self.read(i)
            record = common.load_labels(self.reviewer, ft.file_sha) or {}
            have = self.labels(i)
            keep = [x for x in have if key(x) not in drop]
            back = []
            for x in restore:
                if int(x["file"]) != i:
                    continue
                lab = dict(zip(("segment", "start", "end", "type"), key(x), strict=True))
                if not any(
                    y["segment"] == lab["segment"] and lab["start"] < y["end"] and y["start"] < lab["end"]
                    for y in keep + back
                ):
                    back.append(lab)
            if len(keep) < len(have) or back:
                common.save_labels(
                    self.reviewer,
                    ft.file_sha,
                    ft.text_sha,
                    [t for _, t in ft.segments],
                    keep + back,
                    record.get("done"),
                )
                gone += len(have) - len(keep)
        return gone

    def summary(self) -> list[dict]:
        out = []
        for i, _path in enumerate(self.files):
            ft = self.read(i)
            file_sha, segments, skipped = ft.file_sha, ft.segments, ft.skipped
            record = common.load_labels(self.reviewer, file_sha) or {}
            if record and common.usable_labels(record, ft) is None:
                record = {}  # labels that no longer fit count as none
            out.append(
                {
                    "id": i,
                    "key": file_sha[:16],  # the page keeps its place in a file under this, never the file's name
                    "name": self.names[i],
                    "case": self.cases[i],
                    "copies": self.copies.get(i, []),
                    "segments": len(segments),
                    "skipped": skipped,
                    "labels": len(record.get("labels", [])),
                    "done": bool(record.get("done")),
                }
            )
        return out


def make_handler(state: State):
    page = (Path(__file__).resolve().parent / "page.html").read_text()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # the terminal shows nothing about the files
            pass

        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'",
            )
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, code: int = 200):
            self._send(code, json.dumps(data).encode(), "application/json")

        def _host_ok(self) -> bool:
            return self.headers.get("Host", "").split(":")[0] in ("127.0.0.1", "localhost")

        def _cookie_ok(self) -> bool:
            for part in self.headers.get("Cookie", "").split(";"):
                name, _, value = part.strip().partition("=")
                if name == COOKIE and secrets.compare_digest(value.encode(), cookie_value(state.token).encode()):
                    return True
            return False

        def _allowed(self) -> bool:
            host = self.headers.get("Host", "")
            return host.split(":")[0] in ("127.0.0.1", "localhost") and secrets.compare_digest(
                self.headers.get("X-Token", "").encode(), state.token.encode()
            )

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/health":  # for the launcher: says only that the page is running
                if not self._host_ok():
                    return self._send(403, b"forbidden", "text/plain")
                return self._send(200, HEALTH, "text/plain")
            if url.path == "/" or FILE_LINK.fullmatch(url.path):  # the page, or the page opened at one file
                if not self._host_ok():
                    return self._send(403, b"forbidden", "text/plain")
                code = parse_qs(url.query).get("c", [""])[0]
                if code:
                    # a one-time link: swap it for a cookie, and drop the code from the address bar
                    if not code_ok(state.token, code, state.used_codes):
                        return self._send(403, NO_ACCESS, "text/html; charset=utf-8")
                    cookie = (
                        f"{COOKIE}={cookie_value(state.token)}; Path=/; HttpOnly; SameSite=Strict; "
                        f"Max-Age={COOKIE_DAYS * 86400}"
                    )
                    return self._send(303, b"", "text/plain", {"Location": url.path, "Set-Cookie": cookie})
                if not self._cookie_ok():
                    return self._send(403, NO_ACCESS, "text/html; charset=utf-8")
                body = page.replace("__TOKEN__", state.token).replace("__REVIEWER__", _html(state.reviewer))
                return self._send(200, body.encode(), "text/html; charset=utf-8")
            if not self._allowed():
                return self._send(403, b"forbidden", "text/plain")
            if url.path == "/api/files":
                return self._json({"reviewer": state.reviewer, "types": common.TYPES, "files": state.summary()})
            if url.path == "/api/labels":
                return self._json({"labels": state.all_labels()})
            if url.path.startswith("/api/template/"):
                # asked for only when "Hide template text" is on: the first ask reads every file, scans included
                i = _index(url.path, state)
                if i is None:
                    return self._json({"error": "no such file"}, 404)
                return self._json({"template": state.template(i)})
            if url.path.startswith("/api/file/"):
                i = _index(url.path, state)
                if i is None:
                    return self._json({"error": "no such file"}, 404)
                ft = state.read(i)
                file_sha, segments, skipped = ft.file_sha, ft.segments, ft.skipped
                record = common.load_labels(state.reviewer, file_sha) or {}
                usable = common.usable_labels(record, ft)
                stale = ""
                if usable is not None:
                    record = {**record, "labels": usable}
                elif record:
                    # never drawn on text they weren't made on; saving labels for this file replaces them
                    stale = (
                        common.OLD_PDF_READING
                        if common.on_old_pdf_reading(record, ft, state.files[i])
                        else common.CHANGED_TEXT
                    )
                    record = {}
                return self._json(
                    {
                        "segments": [
                            {"location": loc, "text": text, "context": ctx, "hidden": n in ft.hidden}
                            for n, ((loc, text), ctx) in enumerate(zip(segments, state.context(i), strict=True))
                        ],
                        "skipped": skipped,
                        "stale": stale,
                        "labels": record.get("labels", []),
                        "done": bool(record.get("done")),
                        "rev": state.revision(i),
                    }
                )
            if url.path == "/api/export":
                name, body = common.export(state.reviewer)
                return self._send(
                    200, body, "application/json", {"Content-Disposition": f'attachment; filename="{name}"'}
                )
            return self._send(404, b"not found", "text/plain")

        def _body(self) -> dict | None:
            """The request's JSON object, or None once an error has been sent."""
            length = int(self.headers.get("Content-Length", "0"))
            if length > 20_000_000:
                self._json({"error": "too large"}, 413)
                return None
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                self._json({"error": "the request wasn't valid JSON"}, 400)
                return None
            if not isinstance(data, dict):
                self._json({"error": "the request wasn't a JSON object"}, 400)
                return None
            return data

        def do_POST(self):
            url = urlparse(self.path)
            if not self._allowed() or not url.path.startswith(
                ("/api/file/", "/api/open/", "/api/labelall", "/api/unlabel", "/api/unlabelall", "/api/find")
            ):
                return self._send(403, b"forbidden", "text/plain")
            if url.path in ("/api/labelall", "/api/unlabel", "/api/unlabelall", "/api/find"):
                # "urls": every web address in the scope, labelled as a website, in place of a phrase
                data = self._body()
                if data is None:
                    return None
                try:
                    if url.path == "/api/unlabel":
                        removed = state.remove_labels(list(data.get("labels", [])), list(data.get("restore", [])))
                        return self._json({"removed": removed})
                    file = data.get("file")
                    ids = state.scope(
                        str(data.get("scope", "file")),
                        file if isinstance(file, int) and 0 <= file < len(state.files) else None,
                    )
                    money = data.get("currencies") is True
                    urls = data.get("urls") is True or money  # both are listed for review the same way
                    kind = "currency" if money else "url" if urls else str(data.get("type", ""))

                    # "only": the places the reviewer left ticked, as [file, segment, start]; the rest aren't labelled
                    only = data.get("only")
                    keep = None
                    if urls and isinstance(only, list):
                        keep = {tuple(x) for x in only if isinstance(x, list) and len(x) == 3}

                    def find(ids):
                        if urls:
                            found = state.currencies(ids) if money else state.web_addresses(ids)
                            if keep is not None:
                                found = [f for f in found if (f["file"], f["segment"], f["start"]) in keep]
                            return found
                        return state.matches(str(data.get("q", ""))[:200], ids, kind)

                    # the phrase comes in the body, never the address, so it isn't in browser history
                    if url.path == "/api/unlabelall":
                        # the labels taken off come back, so Undo can put them back as they were
                        with state.write_lock:
                            gone = state.labelled(str(data.get("q", ""))[:200], ids)
                            state.remove_labels(gone)
                        return self._json({"added": [], "removed": gone})
                    if url.path == "/api/labelall":
                        # found and saved under one lock, so a second click finds nothing left to add
                        with state.write_lock:
                            found = find(ids)
                            added, removed = state.add_labels(found, kind, bool(data.get("replace")))
                        return self._json({"added": added, "removed": removed})
                    found = find(ids)
                    if url.path == "/api/find":
                        free = [f for f in found if not f["overlaps"]]
                        out = {
                            "matches": len(free),
                            "overlapping": len(found) - len(free),
                            "files": len({f["file"] for f in found}),
                            "labelled": 0 if urls else len(state.labelled(str(data.get("q", ""))[:200], ids)),
                        }
                        if urls:  # listed for review, from the text in memory; nothing is written
                            out["items"] = [
                                {
                                    "file": f["file"],
                                    "segment": f["segment"],
                                    "start": f["start"],
                                    "location": state.read(f["file"]).segments[f["segment"]][0],
                                    "text": state.read(f["file"]).segments[f["segment"]][1][f["start"] : f["end"]][
                                        :300
                                    ],
                                    "overlapping": bool(f["overlaps"]),
                                }
                                for f in found[:500]
                            ]
                        return self._json(out)
                    return self._json({"error": "unknown request"}, 404)
                except (ValueError, KeyError, TypeError) as exc:
                    return self._json({"error": str(exc)}, 400)
            i = _index(url.path, state)
            if i is not None and url.path.startswith("/api/open/"):
                # opens the file in the Mac's own app for it, so a reviewer can check a value; nothing is sent anywhere
                if sys.platform != "darwin":
                    return self._json({"error": "opening files works on a Mac only"}, 400)
                command = open_command(state.files[i])
                subprocess.run(command, check=False, timeout=10)
                return self._json({"opened": True, "finder": "-R" in command})
            if i is None:
                return self._json({"error": "no such file"}, 404)
            data = self._body()
            if data is None:
                return None
            file_sha, txt_sha, segments, *_ = state.read(i)
            with state.write_lock:
                if data.get("rev") != state.revision(i):
                    # the page drew labels the file no longer has (a label-all or another tab saved since)
                    return self._json({"error": "this file changed since the page drew it", "stale": True}, 409)
                try:
                    saved = common.save_labels(
                        state.reviewer,
                        file_sha,
                        txt_sha,
                        [t for _, t in segments],
                        data.get("labels", []),
                        data.get("done"),
                    )
                except (ValueError, KeyError, TypeError) as exc:
                    return self._json({"error": str(exc)}, 400)
                rev = state.revision(i)
            return self._json(
                {"saved": saved["saved"], "labels": len(saved["labels"]), "done": saved["done"], "rev": rev}
            )

    return Handler


# a link to one file: /f/ and the first 16 characters of its hash, never its name, so browser history holds no name
FILE_LINK = re.compile(r"/f/[0-9a-f]{16}")


def _index(path: str, state: State) -> int | None:
    last = path.rsplit("/", 1)[1]
    if not last.isascii() or not last.isdigit() or (len(last) > 1 and last[0] == "0"):
        return None
    i = int(last)
    return i if i < len(state.files) else None


def _html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


PACT_MASTER = Path.home() / "Dev/pact/rules/questionnaire-master.json"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Label personal details in a case's files.")
    parser.add_argument("--reviewer", required=True, help="your name, as it should appear on your labels")
    parser.add_argument("--folder", required=True, help="the folder with the case's files")
    parser.add_argument(
        "--map",
        nargs="?",
        const=common.PACT_MAP,
        help="show only the cases the folder's own map names, by their labels (default pact.judge.golden:_cases)",
    )
    parser.add_argument(
        "--cases", help='with --map, these map cases instead of the golden ones, by number: "01-08,13,15-21"'
    )
    parser.add_argument(
        "--master",
        nargs="?",
        const=str(PACT_MASTER),
        help=f"hide the questionnaire master's own text with template text (default {PACT_MASTER})",
    )
    parser.add_argument("--port", type=int, default=0, help="a port on 127.0.0.1; any free one if left out")
    parser.add_argument("--no-browser", action="store_true", help="print the link without opening it")
    parser.add_argument(
        "--link", action="store_true", help="open a fresh link to a page that's already running on --port, and stop"
    )
    args = parser.parse_args(argv)
    if args.link:
        if not args.port:
            parser.error("--link needs the page's --port")
        if not (common.reviewer_dir(args.reviewer) / ".page-secret").is_file():
            sys.exit(f"No labelling page has run for {args.reviewer}. Start it without --link.")
        url = link(args.port, page_token(args.reviewer, renew=False))
        if args.no_browser:
            print(url)
        else:
            webbrowser.open(url)
        return
    folder = Path(args.folder).expanduser()
    if not folder.is_dir():
        parser.error(f"{folder} isn't a folder")
    state = State(
        folder,
        args.reviewer,
        common.map_cases(folder, args.map, only=common.case_numbers(args.cases) if args.cases else None)
        if args.map
        else None,
        master_text(Path(args.master).expanduser()) if args.master else None,
    )
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(state))
    port = server.server_address[1]
    print(f"{len(state.files)} files. Labels go to {common.reviewer_dir(args.reviewer)}")
    print(
        f"Open {link(port, state.token)}\n(it works once, for two minutes; after that, http://127.0.0.1:{port}/ "
        "works in the same browser)\nPress Ctrl+C here when you're done.",
        flush=True,
    )
    if not args.no_browser:
        webbrowser.open(link(port, state.token))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
