"""Merchant names for the redactor: a lookup-set matcher, and a snapshot of the merchant list kept on this machine.

The matcher splits text into words and looks up each run of one to six words in a hash set, so a run costs the length
of the text, not the length of the list: 20,000 names cost the same as 20.

The snapshot is one JSON file outside the repo and outside any synced folder (default
`~/Library/Application Support/pact-redact/merchants.json`, or `PACT_REDACT_NAMES`), written owner-only by
`python -m oe_redact.names build <export.csv>`. It holds the names, or, with `--hash`, keyed hashes of them
(HMAC-SHA256, with a key in the macOS Keychain), so the file can't be read as a list of merchants. Guessable names
can still be confirmed by someone who has the key, so treat a hashed file as sensitive too. The file's age is
reported, and an old one is flagged.
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

WORD_RE = re.compile(r"[A-Za-z0-9&]+")


def _fold_char(c: str) -> str:
    """A Latin letter without its accent ("é" -> "e", "Ø" -> "O"), when that is one plain letter; else as it is."""
    if c.isascii():
        return c
    base = "".join(x for x in unicodedata.normalize("NFKD", c.replace("ø", "o").replace("Ø", "O")) if x.isascii())
    return base if len(base) == 1 and base.isalpha() else c


# what may come between two words of a name: spaces, hyphens, underscores, or a line break inside a quoted reply
# ("Zorbalek Technology\n> Quintavelle")
GAP_OK = re.compile(r"^(?:[\s\-_]+|[ \t]*\n(?:[ \t]*>)+[ \t]*)$")
MAX_WORDS = 6
STALE_DAYS = 3
KEYCHAIN_SERVICE = "pact-redact"
SECURITY = "/usr/bin/security"
LEGAL_SUFFIX = re.compile(r"[ ,]+(?:inc|ltd|limited|llc|plc|gmbh|corp|corporation|co|sa|ag|bv|nv|pty|lp|llp)\.?$", re.I)
NAME_COLUMNS = ("name", "dba", "legal", "trading", "parent")


def tokens(text: str) -> list[str]:
    return [w.lower() for w in WORD_RE.findall(text)]


class NameIndex:
    """A set of names, matched in text by hash lookup.

    `cased_singles`: a one-word name matches only when the text word starts with a capital, so "Square" in a snapshot
    doesn't redact "a square table". A one-word name that's also an ordinary dictionary word (`common_singles`) is
    further skipped at the start of a sentence."""

    def __init__(self, key: bytes | None = None, cased_singles: bool = True):
        self.key = key
        self.cased_singles = cased_singles
        self.singles: set[str] = set()
        self.common_singles: set[str] = set()
        self.multi: set[str] = set()
        self.max_words = 1

    def _h(self, text: str) -> str:
        if self.key is None:
            return text
        return hmac.new(self.key, text.encode(), hashlib.sha256).hexdigest()[:32]

    def __len__(self) -> int:
        return len(self.singles) + len(self.common_singles) + len(self.multi)

    def add(self, term: str, common: bool = False) -> None:
        words = tokens(term)
        if not words or sum(len(w) for w in words) < 3:
            return
        if len(words) == 1:
            (self.common_singles if common else self.singles).add(self._h(words[0]))
            return
        self.multi.add(self._h(" ".join(words)))
        self.max_words = max(self.max_words, min(len(words), MAX_WORDS))
        joined = "".join(words)
        if len(joined) >= 5:
            self.singles.add(self._h(joined))

    def find(self, text: str) -> list[tuple[int, int]]:
        """Spans of text that are names in the index, longest first, never overlapping."""
        if not self:
            return []
        # read accented letters as plain ones, one for one so the spans still fit the text: "Wrén" is "Wren"
        folded = "".join(_fold_char(c) for c in text)
        words = [(m.start(), m.end(), m.group(0)) for m in WORD_RE.finditer(folded)]
        spans: list[tuple[int, int]] = []
        i = 0
        while i < len(words):
            hit = 0
            for n in range(min(self.max_words, len(words) - i), 0, -1):
                seg = words[i : i + n]
                if any(not GAP_OK.match(text[seg[j][1] : seg[j + 1][0]]) for j in range(n - 1)):
                    continue
                if n == 1 and self._single(text, seg[0]):
                    hit = 1
                elif n > 1 and self._h(" ".join(w[2].lower() for w in seg)) in self.multi:
                    hit = n
                if hit:
                    spans.append((seg[0][0], seg[-1][1]))
                    break
            i += hit or 1
        return spans

    def _single(self, text: str, word: tuple[int, int, str]) -> bool:
        start, _, raw = word
        low = self._h(raw.lower())
        if low not in self.singles and low not in self.common_singles:
            return False
        if self.cased_singles and not raw[:1].isupper():
            return False
        if low in self.common_singles:
            before = text[:start].rstrip(" \t")
            if not before or before[-1] in ".!?:\n\"'(":
                return False
        return True


def _legal_free(name: str) -> str:
    return LEGAL_SUFFIX.sub("", name.strip(" .,;")).strip()


def variants(name: str) -> list[str]:
    """A merchant name as written, without its legal ending, and its first word when that's distinctive."""
    name = name.strip(" .,;")
    short = _legal_free(name)
    out = [name]
    if short and short != name:
        out.append(short)
    if short and len(short.split()) > 1 and len(short.split()[0]) >= 6:
        out.append(short.split()[0])
    return out


def _dictionary() -> set[str]:
    path = Path("/usr/share/dict/words")
    try:
        return {w.strip().lower() for w in path.read_text(errors="ignore").splitlines() if w.strip().islower()}
    except OSError:
        return set()


def default_path() -> Path:
    env = os.environ.get("PACT_REDACT_NAMES")
    return Path(env) if env else Path.home() / "Library/Application Support/pact-redact/merchants.json"


def keychain_key(create: bool = False) -> bytes | None:
    """The HMAC key for hashed snapshots: `PACT_REDACT_HMAC_KEY` (hex), else the macOS Keychain."""
    env = os.environ.get("PACT_REDACT_HMAC_KEY")
    if env:
        return bytes.fromhex(env)
    found = subprocess.run(
        [SECURITY, "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", "hmac", "-w"],
        capture_output=True,
        text=True,
        check=False,
    )
    if found.returncode == 0 and found.stdout.strip():
        return bytes.fromhex(found.stdout.strip())
    if not create:
        return None
    key = secrets.token_hex(32)
    subprocess.run(
        [SECURITY, "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE, "-a", "hmac", "-w", key],
        check=True,
        capture_output=True,
    )
    return bytes.fromhex(key)


def build_index(names: list[str], key: bytes | None = None) -> NameIndex:
    """An index from merchant names, with their variants. One-word names that are ordinary words are kept apart."""
    words = _dictionary()
    index = NameIndex(key)
    for name in names:
        for term in variants(name):
            parts = tokens(term)
            index.add(term, common=len(parts) == 1 and parts[0] in words)
    return index


def _inside_package(path: Path) -> bool:
    """True for a path under a project's src/ folder (one with a pyproject.toml beside it), such as PACT's or this
    package's, where a build would pack it into the image."""
    return any(p.name == "src" and (p.parent / "pyproject.toml").is_file() for p in path.resolve().parents)


def write_snapshot(names: list[str], path: Path, hashed: bool, source: str) -> dict:
    if _inside_package(path):
        raise ValueError("The merchant list can't be written inside src/, because a build would ship it.")
    key = keychain_key(create=True) if hashed else None
    index = build_index(names, key)
    data = {
        "version": 1,
        "built": datetime.now(UTC).isoformat(timespec="seconds"),
        "source": source,
        "hashed": hashed,
        "max_words": index.max_words,
        "singles": sorted(index.singles),
        "common_singles": sorted(index.common_singles),
        "multi": sorted(index.multi),
    }
    if not hashed:
        data["note"] = "Plain merchant names. Keep this file private."
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.chmod(stat.S_IRUSR | stat.S_IWUSR)
    tmp.replace(path)
    return {"names": len(names), "entries": len(index), "hashed": hashed, "path": str(path)}


_cache: dict[tuple[str, float], tuple[NameIndex | None, dict]] = {}


def load_snapshot(path: Path | None = None) -> tuple[NameIndex | None, dict]:
    """The snapshot as an index plus a status for the page. Absent file: no index, and the status says so."""
    path = path or default_path()
    if _inside_package(path):
        return None, {"loaded": False, "message": "The merchant list can't be read from inside src/."}
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None, {"loaded": False, "message": "No merchant list on this machine."}
    cached = _cache.get((str(path), mtime))
    if cached:
        return cached
    try:
        data = json.loads(path.read_text())
        key = keychain_key() if data.get("hashed") else None
        if data.get("hashed") and key is None:
            raise ValueError("the merchant list is hashed and its key isn't in the Keychain")
        index = NameIndex(key)
        index.singles, index.common_singles, index.multi = (
            set(data[k]) for k in ("singles", "common_singles", "multi")
        )
        index.max_words = int(data.get("max_words", 1))
        built = datetime.fromisoformat(data["built"])
        age = (datetime.now(UTC) - built).total_seconds() / 86400
        status = {
            "loaded": True,
            "entries": len(index),
            "built": data["built"],
            "age_days": round(age, 1),
            "stale": age > STALE_DAYS,
            "hashed": bool(data.get("hashed")),
            "shared": bool(path.stat().st_mode & 0o077),
        }
        status["message"] = (
            f"Merchant list: {len(index):,} entries, {age:.0f} day{'s' if round(age) != 1 else ''} old"
            + (". Refresh it." if status["stale"] else ".")
            + (" The file is readable by other users." if status["shared"] else "")
        )
        result: tuple[NameIndex | None, dict] = (index, status)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result = (None, {"loaded": False, "message": f"The merchant list couldn't be read: {type(exc).__name__}."})
    _cache.clear()
    _cache[(str(path), mtime)] = result
    return result


def names_from_csv(path: Path, columns: list[str] | None = None) -> list[str]:
    """Names from a Salesforce report export: the chosen columns, or every column that looks like a name."""
    with path.open(newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        return []
    heads = columns or [h for h in rows[0] if h and any(k in h.lower() for k in NAME_COLUMNS)]
    out: set[str] = set()
    for row in rows:
        for head in heads:
            for part in re.split(r"[;|]", row.get(head, "") or ""):
                if part.strip():
                    out.add(part.strip())
    return sorted(out)


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Build or inspect the merchant list used by /redact.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build the snapshot from a Salesforce report export (CSV)")
    b.add_argument("csv", type=Path)
    b.add_argument("--column", action="append", help="a column to read; default: every column that looks like a name")
    b.add_argument("--hash", action="store_true", help="store keyed hashes instead of the names")
    b.add_argument("--out", type=Path, default=None)
    sub.add_parser("status", help="say whether a snapshot exists, how old it is and how many entries it has")
    args = ap.parse_args(argv)
    if args.cmd == "status":
        print(json.dumps(load_snapshot()[1]))
        return 0
    names = names_from_csv(args.csv, args.column)
    if not names:
        print(json.dumps({"error": "No names found. Pass --column for each name column."}))
        return 2
    print(json.dumps(write_snapshot(names, args.out or default_path(), args.hash, args.csv.name)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
