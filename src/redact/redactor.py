"""Redaction before text goes to a model.

One `Redactor` holds what every case shares: the merchant index, the names and leave-alone lists, the vocabulary and
strict mode. For each case it hands out a `CaseRedactor` with `case()`, which is only the case's token map, so it costs
almost nothing. Every document of the case (an email thread, an export, a pasted note, an SOP) goes through that case's
`redact()`, and the same person or reference gets the same token in all of them, so a model reading two documents can
still tell they mention the same person. Tokens never carry from one case to the next. The token map lives in memory
for the life of the object and is never written anywhere.

`redact()` fails closed: if the read-back finds something the engine knows it should have replaced, it raises
`RedactionRefused` and returns nothing. Name-like phrases the engine can't classify are not a refusal; they are
reported in `Redacted.report.suspected`, and `strict=True` turns them into one.

An app adds its own layer by subclassing: PACT's `pact.redact.intake` sets `Redactor.case_class` to a `CaseRedactor`
that also redacts its judge evidence, and builds its default redactor with its own vocabulary."""

from __future__ import annotations

import inspect
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

from redact import tracing
from redact.engine import (
    _ACRONYM_BODIES,
    _ANY_DATE_RE,
    _NAME_BEFORE_FORM_RE,
    CITIES,
    CITY_EXONYMS,
    COMPANY_ENDINGS,
    COUNTRIES,
    DOB_HEADER_RE,
    DOB_LABEL_RE,
    DOB_RE,
    GENERIC_COMPANY_WORDS,
    JOB_TITLE_RE,
    LEGAL_ONLY,
    ORG_ENDINGS,
    POSTCODE_RE,
    PUBLIC_BODIES,
    TEAM_WORDS,
    TOKEN_RE,
    Result,
    Run,
    _known_acronym,
    after_kept_lead,
    ascii_fold,
    common_words,
    kept_lead,
    kept_word,
    name_words,
    names_from_lines,
    normalise,
    not_person,
    parse_date,
    read_back,
    redact_text,
    residual_candidates,
    site_brand_source,
)
from redact.engine import known_word as engine_known
from redact.hide import Hider, covered, hide_types
from redact.judge import KEEP_AT, KEEP_TYPES, PERSON_AT, make_judge


def _name_like(word: str, keep, vocabulary, ordinary_ok: bool = False) -> bool:
    """A word that could be part of a person's name: capitalised ("Arvelo") or in capitals of four letters or more
    ("ARVELO"), and no company, team, place, legal, or kept word, nor an ordinary one unless `ordinary_ok` (a name
    with a particle, where "Ana" of "Ana dos Santos" is a first name)."""
    w = word.strip(",.;:()'’\"")
    low = w.lower()
    if len(w) < 2 or not w[:1].isalpha():
        return False
    if not ((w[0].isupper() and any(c.islower() for c in w[1:])) or (w.isupper() and len(w) >= 4 and w.isalpha())):
        return False
    return not (
        (not ordinary_ok and (engine_known(low) or low in vocabulary))
        or low in keep
        or low in ORG_ENDINGS
        or low in TEAM_WORDS
        or low in GENERIC_COMPANY_WORDS
        or low in LEGAL_ONLY
        or low in CITIES
        or low in COUNTRIES
    )


# lower-case words inside a name ("Maria de Souza", "Pieter van der Berg")
_NAME_PARTICLES = {
    "de",
    "da",
    "do",
    "dos",
    "das",
    "van",
    "der",
    "den",
    "von",
    "bin",
    "binti",
    "al",
    "el",
    "di",
    "du",
    "la",
    "le",
}


_COIN_WORD_RE = re.compile(r"(?i)\b(?:coin|token|protocol|chain|network|finance|swap|dao|cash|classic)\b")


def _failure(exc: Exception) -> dict:
    """How a failed run shows in its trace: a refusal's problem counts, or another error's type, never its message."""
    if isinstance(exc, RedactionRefused):
        return {"refused": dict(exc.problems)}
    return {"error": type(exc).__name__}


def _failure_type(exc: Exception) -> str:
    return "refused" if isinstance(exc, RedactionRefused) else type(exc).__name__


def _trace_body(run, why: Counter, made: set, **fields) -> dict:
    """A trace's output: what the run decided since `why` was taken and the placeholders it made since `made`, with
    the rule behind each. No text from the input."""
    body = {k: v for k, v in fields.items() if v not in (None, {}, 0)}
    body["decisions"] = tracing.since(run.why, why)
    new = {tok: rule for tok, rule in run.made_by.items() if tok not in made}
    if new:
        body["new_placeholders"] = new
    return body


_TICKER_RE = re.compile(r"\s*\(([A-Z0-9]{3,10})\)")


def _ticker_follows(name: str, text: str, end: int) -> bool:
    """Whether a ticker made from the name's own letters follows it: three or more capitals, starting with the
    name's first letter and spelled from its letters in order ("Shiba Inu (SHIB)", "Bitcoin (BTC)"). A role
    ("Kemi Arvelo (MLRO)"), a person's initials ("(KA)"), or a user name holding a word of the name isn't one."""
    m = _TICKER_RE.match(text, end)
    if not m:
        return False
    letters, ticker = re.sub(r"[^A-Z0-9]", "", name.upper()), m.group(1)
    if not letters or ticker[0] != letters[0]:
        return False
    words = re.findall(r"[A-Z0-9]{3,}", name.upper())
    if len(words) > 1 and any(w in ticker for w in words):
        return False  # a user name made from a person's name ("Grace Mensah (GMENSAH)")
    if len(name.split()) > 1 and not _COIN_WORD_RE.search(name):
        # a name of two or more words needs the ticker to be its first letters ("Shiba Inu (SHIB)"), so a person's
        # initials in a sign-off ("Kemi Arvelo (KAR)") never count
        return letters.startswith(ticker)
    rest = iter(letters)
    return all(ch in rest for ch in ticker)


def _lone_word_tagged(phrase: str) -> str:
    """A model span's text as one lower-case word, without a possessive ("Fabrikam's" -> "fabrikam"), or "" when
    it's more than one word."""
    words = phrase.split()
    if len(words) != 1:
        return ""
    return re.sub(r"['’]s$", "", words[0]).lower()


# a full stop after a word of two or more letters that isn't a title, then a space: a sentence ends there
_TITLES = "mr|mrs|ms|dr|prof|st|jr|sr|jnr|snr|rev|hon|sra|srta|capt|col|gen|sgt|lt|fr|mme|mlle|sig|esq"
_SENTENCE_END_RE = re.compile(r"(?<![^\W\d_])(?!(?:" + _TITLES + r")\.)([^\W\d_]{2,})[.!?]\s+(?=[^\W\d_])", re.I)


def _not_a_name_word(word, vocabulary):
    """A word no one is named, before a body word in a span the model called a person: a place, a public body, a team,
    company or organisation word. An ordinary word isn't enough: "Rose", "Hunter" and "Baker" are names too."""
    low = word.lower().strip(".,'’")
    if low in COUNTRIES or low in CITIES or low in PUBLIC_BODIES or low in TEAM_WORDS or low in ORG_ENDINGS:
        return True
    return low in GENERIC_COMPANY_WORDS


# words that end a body or a company named after a person: "Kemi Okafor FIU", "Okafor Holdings Group"
_BODY_ENDINGS = ORG_ENDINGS | COMPANY_ENDINGS


def _leading_title(words) -> int:
    """How many words at the start of a model person span are a job title, with a name after them: 2 for "Account
    Manager Kemi Okafor", 3 for "Head of Compliance Kemi Okafor", 0 for "Grace Partner Okafor". Every title word is an
    ordinary word that's no one's first name, so a name is never taken for a title."""
    for k in range(len(words) - 1, 0, -1):
        head = [w.lower().strip(".,'’") for w in words[:k]]
        if any(w not in ("of", "and", "&") and (w in name_words() or not engine_known(w)) for w in head):
            continue
        if JOB_TITLE_RE.fullmatch(" ".join(head)):
            return k
    return 0


def _split_at_sentence_ends(spans, text):
    """A person span that runs across the end of a sentence ("Kemi Zorbalek. Science ...") is two spans, so the
    word starting the next sentence isn't taken for part of the name. The later part is never a strong hit, so an
    ordinary word alone there ("Science") stays readable. Initials ("J. Smith") and titles ("Dr. Banerjee") don't end
    a sentence."""
    out = []
    for sp in spans:
        if sp.kind != "person":
            out.append(sp)
            continue
        start, weak = sp.start, min(sp.score, STRONG_MODEL_SCORE - 0.01)
        for m in _SENTENCE_END_RE.finditer(text, sp.start, sp.end):
            out.append(replace(sp, start=start, end=m.end(1), score=sp.score if start == sp.start else weak))
            start = m.end()
        out.append(replace(sp, start=start, score=weak) if start != sp.start else sp)
    return out


def _names_tagged_as_orgs(spans, text, keep, vocabulary):
    """The model often tags a name it doesn't know as an organisation. An organisation right after a person, with only
    a space between ("Kemi" then "Arvelo"), joins that person. One of two to four words that could each be part of a
    name, with no legal ending after it ("Kemi Arvelo is the MLRO"), is taken for a person. Every other organisation is
    dropped: they aren't redacted here."""
    # people tagged in pieces with only spaces between ("Pieter", then "van der Berg") are one name
    people = []
    for p in sorted((s for s in spans if s.kind == "person"), key=lambda s: s.start):
        if people and 0 <= p.start - people[-1].end <= 2 and not text[people[-1].end : p.start].strip(" \t"):
            people[-1] = replace(people[-1], end=max(p.end, people[-1].end), score=min(p.score, people[-1].score))
        else:
            people.append(p)
    out = [s for s in spans if s.kind not in ("person", "org")]
    for o in sorted((s for s in spans if s.kind == "org"), key=lambda s: s.start):
        # a kept word in front ("Visa Ifeoma Adeyemi-Clarke") is split off, and the rest is judged as a name alone
        lead = kept_lead(text[o.start : o.end], keep)[0]
        if lead and len(text[o.start : o.end].split()) >= 2:
            # found with any spaces or line break between its words ("Visa  Direct", "Visa\nDirect")
            at = re.compile(r"\s+".join(map(re.escape, lead.split())) + r"\s+").match(text, o.start)
            o = replace(o, start=at.end()) if at else o
        words = text[o.start : o.end].split()
        # every word could be part of a name, a particle allowed between two that are ("de" in "Maria de Souza"); a
        # particle also lets an ordinary word in ("Ana dos Santos")
        inner = any(0 < i < len(words) - 1 and w in _NAME_PARTICLES for i, w in enumerate(words))
        if not words or not all(
            _name_like(w, keep, vocabulary, ordinary_ok=inner) or (0 < i < len(words) - 1 and w in _NAME_PARTICLES)
            for i, w in enumerate(words)
        ):
            continue
        before = next((p for p in people if 0 <= o.start - p.end <= 2 and not text[p.end : o.start].strip(" \t")), None)
        if before is not None and len(words) <= 2:
            people[people.index(before)] = replace(before, end=o.end, score=min(before.score, o.score))
        # one word is a name only with a kept word split off before it ("Stripe Owusu"), never alone ("Kessit")
        elif (len(words) >= 2 or lead) and len(words) <= 4 and not _COMPANY_AFTER_RE.match(text, o.end):
            people.append(replace(o, kind="person"))
    return out + people


# a public body written out, with any spaces or line break between its words: a model hit on part of one ("Task
# Force" of "Financial Action Task Force") is never a person
_PUBLIC_BODY_RE = re.compile(
    r"(?<!\w)(?:"
    + "|".join(r"\s+".join(map(re.escape, b.split())) for b in sorted(PUBLIC_BODIES, key=len, reverse=True) if " " in b)
    + r")(?!\w)",
    re.I,
)

# a model hit this sure is a person even when it's one ordinary word ("Smith" alone)
STRONG_MODEL_SCORE = 0.9

# letters written one at a time, "O L U W A S E U N  A D E L E K E", as in a scan's text layer
SPACED_LETTERS_RE = re.compile(r"(?<![^\W\d_])[^\W\d_](?: {1,2}[^\W\d_]){4,}(?![^\W\d_])")


_COMPANY_AFTER_RE = re.compile(
    r"[ \t,]*(?:\n(?:[ \t]*>)*[ \t]*)?(?:co|ltd|limited|llc|inc|plc|gmbh|corp|corporation|pty|llp)\b\.?", re.I
)


class RedactionRefused(Exception):
    """The read-back found text that should have been replaced. Nothing is returned."""

    def __init__(self, source: str, problems: dict[str, int]):
        self.source = source
        self.problems = problems
        kinds = ", ".join(f"{k}: {n}" for k, n in sorted(problems.items()))
        super().__init__(f"Redaction of {source or 'the text'} failed its read-back ({kinds}); nothing was released.")


@dataclass(frozen=True)
class Report:
    """What happened to one document. Counts only, never the original text."""

    source: str
    counts: dict[str, int]
    suspected: dict[str, int] = field(default_factory=dict)  # phrase -> occurrences, left in the text
    hidden: dict[str, int] = field(default_factory=dict)  # type -> names hidden at the case's level (`redact.hide`)

    @property
    def clean(self) -> bool:
        return not self.suspected


class Redacted(str):
    """Text that went through `CaseRedactor.redact`. The only way to make one is that method."""

    report: Report

    def __new__(cls, text: str, report: Report):
        obj = super().__new__(cls, text)
        obj.report = report
        return obj


NAME_FIELD_RE = re.compile(
    r"(?i)\b(?:full name|first name|last name|surname|given name|name of (?:the )?(?:mlro|director|owner|ubo|"
    r"signatory|contact|person|officer|individual|employee|representative)|contact (?:name|person)|"
    r"(?:mlro|director|ubo|signatory|representative|officer)(?:'s)? name)\b"
)


@dataclass(frozen=True)
class RedactedDocument:
    name: str
    kind: str
    segments: list[tuple[str, str]]  # (location, text), both redacted
    reports: list[Report]
    skipped: str = ""

    @property
    def text(self) -> str:
        return "\n\n".join(f"[{where}]\n{text}" if where else text for where, text in self.segments)


class Redactor:
    """The shared settings every case goes through. Make one and call `case()` for each case.

    `names`, `keep`: one per line, for every case (a plain line is a person, `merchant: Name` a company). `strict`:
    refuse when name-like phrases are left. `global_index`: a `NameIndex` of every known merchant (`redact.names`),
    or None. `places`: also redact city names. `name_model`: "required" runs the local multilingual name model
    (`redact.ner`) on every text and refuses to redact without it; "off" skips it (tests, and PACT's localhost
    /redact page). `vocabulary`: words the app itself uses, such as PACT's `master_vocabulary()`; a capitalised phrase
    of two or more words that no other layer explained and that isn't made of these words is redacted as a person. None
    turns that rule off. `hide`: what to hide beyond people and merchants (`redact.hide`): "regulator",
    "institution", "provider", "currency", "checkout", any set of them, or "all"; none by default."""

    case_class: type[CaseRedactor]  # CaseRedactor, set below; an app's subclass can set its own

    def __init__(
        self,
        *,
        names: str = "",
        keep: str = "",
        strict: bool = False,
        global_index=None,
        places: bool = False,
        name_model: str = "required",
        vocabulary: frozenset[str] | None = None,
        judge=None,
        hide=(),
    ):
        if name_model not in ("required", "off"):
            raise ValueError(f"name_model is required or off, not {name_model!r}")
        self.names, self.keep, self.strict, self.global_index = names, keep, strict, global_index
        self.places, self.name_model, self.vocabulary = places, name_model, vocabulary
        self.judge = make_judge(judge)  # one judge for every case, so its model loads once
        self.hide = hide_types(hide)

    def case(
        self,
        *,
        merchant: str = "",
        aliases=(),
        people: str = "",
        hide=None,
        institutions=(),
        providers=(),
        regulators=(),
        sites=(),
    ) -> CaseRedactor:
        """A fresh token map for one case, on these shared settings. `merchant` is the case's own merchant, as the
        case record names it (Salesforce account, folder), so it's always redacted. `aliases` are its other names
        (trading name, DBA, brands): redacted as it, and a company the model finds with one of their words is taken
        for it too. `people` adds names the record holds; a `merchant: Name` line there is redacted as a company, but
        its words never make a found company the merchant, since such a line can name another company.
        `institutions`, `providers`, and `regulators` are names the case knows to be of that type: hidden as it when
        the level hides it, readable otherwise, and never taken for a person. `hide`, when given, replaces the shared
        level for this case. `sites` are the merchant's own websites and contact emails from the record ("wrenly.ee",
        "ops@wrenly.ee"): their main label is hidden as the merchant's brand. Tokens never carry from one case to
        another."""
        aliases = [a.strip() for a in ([aliases] if isinstance(aliases, str) else aliases) if a and a.strip()]
        own = "\n".join(f"merchant: {m}" for m in ([merchant] if merchant else []) + aliases)
        names = "\n".join(x for x in (self.names, own, people) if x)
        case = self.case_class(
            names=names,
            keep=self.keep,
            strict=self.strict,
            global_index=self.global_index,
            places=self.places,
            name_model=self.name_model,
            vocabulary=self.vocabulary,
            judge=self.judge,
            hide=self.hide if hide is None else hide,
        )
        for name in ([merchant] if merchant else []) + aliases:
            case._run.case_merchant(name)
        case.give_names(institution=institutions, provider=providers, regulator=regulators)
        for site in [sites] if isinstance(sites, str) else sites:
            if site and site.strip():
                # on a platform's domain, the shop's own label or path ("wrenly.myshopify.com", "instagram.com/wrenly")
                case._run.learn_brand(site_brand_source(site))
        return case


# the types a case can name for itself, as `case(institutions=..., providers=..., regulators=...)`
GIVEN_TYPES = frozenset({"institution", "provider", "regulator"})

# a spreadsheet cell's location, "'Sheet'!B3": the sheet, then the column letters
_CELL_RE = re.compile(r"('[^']*'!)([A-Z]{1,3})\d+$")


class CaseRedactor:
    """One case's token map. Get one from `Redactor.case()`; building one directly is for tests."""

    def __init__(
        self,
        *,
        names: str = "",
        keep: str = "",
        strict: bool = False,
        global_index=None,
        places: bool = False,
        name_model: str = "off",
        vocabulary: frozenset[str] | None = None,
        judge=None,
        hide=(),
    ):
        """`names`: one per line; a plain line is a person and `merchant: Name` a company. `keep`: phrases to leave
        alone. `global_index`: a `NameIndex` of every known merchant, from `redact.names`, or None. `hide`: see
        `Redactor`; set `case.hide` later with `redact.hide.hide_types`."""
        self._run = Run(names_from_lines(names), names_from_lines(keep), global_index, places=places)
        for n in self._run.pending_people:
            self._run.person("name:" + n.lower(), [n], explicit=True)
        self._run.pending_people = []
        self._run.vocabulary = vocabulary or frozenset()
        self._run.judge = make_judge(judge)
        self.strict = strict
        self.vocabulary = vocabulary
        self.hide = hide_types(hide)
        self._hider = Hider(self._run.judge_kept)
        self._model = None
        self._read: set[int] = set()  # hashes of texts `_detect` has read, so `prepare` then `redact` reads once
        self._in_document = False  # inside `document`, whose one trace covers every text it redacts
        self._prepared: dict = {}  # path -> (mtime and size, the reading `prepare_documents` made), until `document`
        if name_model == "required":
            from redact.ner import NameModel

            self._model = NameModel.load()  # raises NameModelMissing: no redaction without it

    def _detect(self, text: str) -> None:
        """Names and addresses the patterns can't see: the model's, then unexplained capitalised phrases."""
        run = self._run
        key = hash(text)
        if key in self._read:
            return
        self._read.add(key)
        # placeholders from an earlier redaction, such as [PERSON] or [MERCHANT], are blanked so no layer reads them
        text = TOKEN_RE.sub(lambda m: " " * len(m.group(0)), text)
        run.context = text
        for m in SPACED_LETTERS_RE.finditer(text):
            for piece in re.split(r" {2,}", m.group(0)):
                word = piece.replace(" ", "")
                low = word.lower()
                if len(word) >= 5 and word.isalpha() and not engine_known(low) and low not in (self.vocabulary or ()):
                    if not run.merchant_spans(word) and low not in run.keep:
                        run.rule = "spaced_letters"
                        try:
                            run.person("name:" + low, [piece])
                        finally:
                            run.rule = "pattern"
        # person labels first, so what a label leaves readable holds against the model too ("Director: Vacant")
        run.read_labels(text)
        if self._model is not None:
            self._model_names(text)
        if self.vocabulary is not None:
            run.harvest(text)
            kept = {w for phrase in run.keep for w in phrase.split()} | LEGAL_ONLY | {"pte"}
            for phrase in residual_candidates(text, run):
                words = phrase.split()
                # a first name that is also a word ("Win", "Rose") counts as a word after the first position, so
                # "Lucky Reel Bingo" is a brand while "Will Smith" is still checked
                # a short word in capitals after one in title case counts as a word only if it's an acronym the
                # engine knows, so "Zed OBI" is checked while "New ATM" isn't
                mixed = any(not w.isupper() for w in words)
                ok = [
                    (
                        _known_acronym(w, run.keep)
                        if mixed and re.fullmatch(r"[A-Z]{2,4}", w)
                        else w.lower() in kept
                        or known_word(w, self.vocabulary)
                        or (i > 0 and w.lower() in name_words())
                    )
                    for i, w in enumerate(words)
                ]
                # one word counts after a kept lead ("Northwind Pay Owusu"), never alone
                # a double-barrelled surname alone counts as two words ("ADEYEMI-CLARKE")
                barrelled = len(words) == 1 and re.fullmatch(
                    r"[A-Z]{3,}(?:-[A-Z]{3,})+|[A-Z][a-z]{2,}(?:-[A-Z][a-z]{2,})+", phrase
                )
                # a first name before a legal ending was checked when found, and is hidden without the ending ("Zed
                # Ltd")
                form = _NAME_BEFORE_FORM_RE.fullmatch(phrase)
                if form:
                    run.person("name:" + form.group(1).lower(), [form.group(1)], strong=True)
                elif (
                    len(words) >= 2 or barrelled or after_kept_lead(phrase, text, run.keep, self.vocabulary or None)
                ) and not all(ok):
                    # a double-barrelled surname goes with the name ("Ifeoma Adeyemi-Clarke")
                    barrel = re.search(
                        rf"(?<![^\W\d_]){re.escape(phrase)}(?:-(?:[A-Z][a-z]{{2,}}|[A-Z]{{3,}}))+(?![^\W\d_])", text
                    )
                    phrase = barrel.group(0) if barrel else phrase
                    if run.person("name:" + phrase.lower(), [phrase]):
                        run.weak_names.add(phrase)

    def _model_names(self, text: str) -> None:
        """The model reads a copy the same length as the text, with three changes. Letters joined by "/" or "_"
        ("Tunde/Adeyemi", "tunde_adeyemi") and table cells ("| Ngozi | Okonkwo-Eze |") are split by a space. A
        lower-case word in no word list is capitalised ("ask kemi" reads as "ask Kemi"): the model goes by capitals. A
        line in capitals is read in title case ("ZED QUILLFEATHER" reads as "Zed Quillfeather")."""
        run = self._run
        vocabulary = self.vocabulary or frozenset()
        split = re.sub(r"(?<=[^\W\d_])[/_](?=[^\W\d_])|[|\t]", " ", text)
        coined = set()

        def cap(m):
            w = m.group(0)
            if len(w) >= 3 and not engine_known(w) and w not in vocabulary and w not in name_words():
                coined.add(m.start())
                return w[0].upper() + w[1:]
            return w

        cased = re.sub(r"(?<![^\W\d_])[a-z][a-z'’\-]*[a-z](?![^\W\d_])", cap, split)

        # a line in capitals ("SIGNED BY ZED QUILLFEATHER", a form or a heading) is read in title case, where its
        # lower-case form is the same length so every span maps back
        def title_word(m):
            low = m.group(0).lower()
            return m.group(0)[0] + low[1:] if len(low) == len(m.group(0)) else m.group(0)

        def title_line(m):
            line = m.group(0)
            if re.search(r"[^\W\d_]{2}", line) and not re.search(r"[a-zß-ÿ]", line):
                return re.sub(r"(?<![^\W\d_])[^\W\d_]{2,}", title_word, line)
            return line

        cased = re.sub(r"[^\n]+", title_line, cased)
        titled = re.sub(r"[^\n]+", title_line, text)
        # a model that takes `orgs` gives organisations too, so names it tags as one are still found
        with_orgs = "orgs" in inspect.signature(self._model.spans).parameters
        spans = list(self._model.spans(cased, orgs=True) if with_orgs else self._model.spans(cased))
        for span in spans:
            word = _lone_word_tagged(text[span.start : span.end])
            if word:
                run.model_tags[(word, span.kind)] += 1
        for span in spans:
            run.why[f"model.span.{span.kind}"] += 1
        # an organisation with one of the merchant's words in it is the merchant, at the start of a sentence too,
        # where a merchant word that's also an ordinary word is otherwise left ("Kestrel Wren Payments sent it.")
        for span in spans:
            value = text[span.start : span.end].strip(" ,.;:()_/")
            if span.kind == "org" and run._holds_merchant_word(value) and value not in run.merchant_terms:
                run.why["model.org_to_merchant"] += 1
                run.add_merchant(value)
        people_before = sum(sp.kind == "person" for sp in spans)
        # read as title case too, so a name in a line in capitals passes the same checks
        spans = _names_tagged_as_orgs(spans, titled, run.keep, vocabulary)
        spans = _split_at_sentence_ends(spans, text)
        run.why["model.org_to_person"] += max(0, sum(sp.kind == "person" for sp in spans) - people_before)
        # on the copy the model read, so "Financial_Conduct_Authority" in a sheet name counts too
        bodies = [(m.start(), m.end()) for m in _PUBLIC_BODY_RE.finditer(split)]
        for span in spans:
            if span.kind == "person" and any(a <= span.start and span.end <= b for a, b in bodies):
                run.why["model.skip.public_body"] += 1
                continue
            value = text[span.start : span.end].strip(" ,.;:()_/")
            if len(value) < 2 or kept_word(value, run.keep) or re.fullmatch(r"(?:[A-Za-z]\.){2,}[A-Za-z]?\.?", value):
                continue
            if span.kind != "person":
                rest = re.sub(r"^[\d\s,.\-/]+", "", value).strip().lower()
                if rest and (rest in CITIES or rest in COUNTRIES or rest in CITY_EXONYMS or ascii_fold(rest) in CITIES):
                    continue  # "80331 München", "09,Abu Dhabi": a place, which stays readable
                run.addresses.add(_with_postcode(text, value, span.start))
                continue
            # a bracket inside a name isn't part of it: the name is the words around it ("Kemi (Kay) Okafor" is Kemi
            # Okafor), and the capitalised words in the brackets are other spellings of the same person unless
            # they're kept ("Kemi Okafor (Ada)" hides both, "Kemi Okafor (MAS)" keeps MAS, "(née Price)" hides Price)
            aside: list[str] = []
            base = text.index(value, span.start)
            shown = value
            bracket = re.search(r"[(\[]", value)
            if bracket and len(value[: bracket.start()].strip(" ,.;:_/")) >= 2:
                close = value.find(")" if bracket.group(0) == "(" else "]", bracket.end())
                end = len(value) if close < 0 else close + 1
                inner = value[bracket.end() : end].strip(" ,.;:_/)]")
                words_inside = [w for w in re.findall(r"[^\s,;:/]+", inner) if w[:1].isupper()]
                aside = [w for w in words_inside if not kept_word(w, run.keep)]
                if len(words_inside) > 1 and aside == words_inside:
                    aside.insert(0, " ".join(words_inside))
                shown = value[: bracket.start()] + " " * (end - bracket.start()) + value[end:]
                # a bracket inside the name: the whole span as written too, for a name of ordinary words, which is only
                # hidden as written ("Grace (née Price) Baker")
                if value[end:].strip(" ,.;:_/"):
                    aside.append(value)
            # keep the words that read as a name: capitalised in the text, written in another script, or coined
            # words this pass capitalised; drop the rest ("mlro" in "the mlro is tunde adeyemi")
            found = list(re.finditer(r"[^\s/_,;:()\[\]]+", shown))
            words = [
                m.group(0)
                for k, m in enumerate(found)
                if m.group(0)[:1].isupper()
                or not m.group(0)[:1].isascii()
                or base + m.start() in coined
                # a particle inside the name stays in it, so the whole name is replaced ("Maria de Souza")
                or (0 < k < len(found) - 1 and m.group(0) in _NAME_PARTICLES)
            ]
            # a kept word leaves the name, but a body's acronym inside a longer name is part of it ("PRA OKAFOR")
            # and a given name's first word is a surname inside one ("Ama Owusu" with Owusu Payments Ltd given); in
            # front of one it was split off already ("Barclays Zed Quillfeather")
            many = len(words) > 1
            words = [
                w
                for w in words
                if not kept_word(w, run.keep) or (many and w.lower() in _ACRONYM_BODIES) or run.name_part(w)
            ]
            # a role or body led by an article ("The BSA Officer", "Your Account Manager") is no one's name
            if len(words) >= 2 and words[0].lower() in ("the", "our", "your") and not_person(" ".join(words)):
                run.why["model.skip.role"] += 1
                continue
            # an article the model took into the name ("The Kemi Okafor case") isn't part of it
            while len(words) > 1 and words[0].lower() in ("the", "our", "your"):
                words = words[1:]
            # a job title the model took into the name ("Account Manager Kemi Okafor") isn't part of it
            title = _leading_title(words)
            if title:
                run.why["model.trim.title"] += 1
                words = words[title:]
            # a person span ending in organisation or company words ("Kemi Okafor FIU", "Okafor Holdings Group") is a
            # person beside a body, unless the words before them are no one's name ("Italian FIU", "Payments Team")
            ending = False
            while len(words) >= 2 and words[-1].lower().strip(".,") in _BODY_ENDINGS:
                words = words[:-1]
                ending = True
            if ending and all(_not_a_name_word(w, vocabulary) for w in words):
                run.why["model.skip.body_ending"] += 1
                continue
            if not words:
                continue
            whole = " ".join(words)
            # a lone word the model calls an organisation more often than a person, in this case so far, is one: a
            # payment firm's own policy names it a hundred times as a firm, and once ("X provides ...") as a person
            lone = _lone_word_tagged(whole)
            if lone and run.model_tags[(lone, "org")] > run.model_tags[(lone, "person")]:
                run.why["model.skip.mostly_org"] += 1
                continue
            # a coin or token with its ticker after it ("Shiba Inu (SHIB)") is a product, never a person
            if _ticker_follows(whole, text, span.end):
                run.why["model.skip.ticker"] += 1
                continue
            # a "person" followed by a legal ending is a company: "Zorbalek Technology Quintavelle Co. Ltd."
            if _COMPANY_AFTER_RE.match(text, span.end):
                run.why["model.to_merchant.legal_ending"] += 1
                run.add_merchant(whole)
                continue
            run.rule = "model.strong" if span.score >= STRONG_MODEL_SCORE else "model"
            try:
                run.person(
                    "name:" + whole.lower(),
                    [value if len(words) == len(value.split()) else whole] + aside,
                    strong=span.score >= STRONG_MODEL_SCORE,
                )
            finally:
                run.rule = "pattern"

    def _judge_leftovers(self, text: str, output: str) -> str:
        """Name-like phrases no rule explained, put to the judge: one it calls a person at `PERSON_AT` or above is
        redacted as one, and the text is redacted again."""
        run = self._run
        if run.judge is None:
            return output
        run.context = text
        added = False
        for phrase in residual_candidates(output, run):
            if self.hide and covered(phrase):
                continue  # hidden by its type anyway ("Checkout Frames"), so not worth a call
            verdict = run.ask_judge(phrase)
            if verdict and verdict[0] == "person" and verdict[1] >= PERSON_AT:
                run.rule = "judge"
                try:
                    added = bool(run.person("name:" + phrase.lower(), [phrase], strong=True)) or added
                finally:
                    run.rule = "pattern"
        return redact_text(text, run) if added else output

    def _judge_kept_names(self, text: str) -> None:
        """At a level that hides a keep type, a leftover name-like phrase the judge gives that type at `KEEP_AT` or
        above is hidden as it ("Zorvane" as [INSTITUTION-1]), here and in every other text of the case."""
        run = self._run
        kinds = KEEP_TYPES & self.hide
        if run.judge is None or not kinds:
            return
        for phrase in _hide_candidates(text, self.vocabulary or common_words()):
            if phrase in run.judge_kept or self._known_name(phrase) or covered(phrase):
                continue
            verdict = run.ask_judge(phrase, "hide")
            if verdict and verdict[0] in kinds and verdict[1] >= KEEP_AT:
                run.judge_kept[phrase] = verdict[0]
                run.why[f"judge.hide.{verdict[0]}"] += 1

    def give_names(self, **names) -> None:
        """Names the case knows by type (`institution=[...]`, `provider=[...]`, `regulator=[...]`): hidden as that
        type when the level hides it, matched in any case and across a line break, readable otherwise, and never
        taken for a person. A name that is, or shares a word with, the case's merchant or one of its people is left
        out."""
        unknown = set(names) - GIVEN_TYPES
        if unknown:
            raise ValueError(
                f"names can be given as {', '.join(sorted(GIVEN_TYPES))}, not {', '.join(sorted(unknown))}"
            )
        for kind, given in names.items():
            given = [n.strip() for n in ([given] if isinstance(given, str) else given) if n and n.strip()]
            # the case's merchant or one of its people stays redacted as that, never readable or a second placeholder
            given = [n for n in given if not self._redacted_name(n)]
            if given:
                self._hider.listed.setdefault(kind, []).extend(given)
                self._run.keep |= {" ".join(n.lower().split()) for n in given}
                # its first word alone too when that word is distinctive: "Barclays" of "Barclays Bank UK PLC" is the
                # bank, never a person ("First" of "First Direct" is an ordinary word, so it isn't)
                first = {
                    n.split()[0].lower().strip(".,")
                    for n in given
                    if len(n.split()) >= 2 and len(n.split()[0]) >= 3 and not engine_known(n.split()[0].lower())
                }
                # never a word of a listed person's name ("Adeyemi" with Kemi Adeyemi listed): the person wins
                people = {
                    p
                    for names in self._run.person_names.values()
                    for n in names
                    for p in re.split(r"[\s\-–]+", n.lower().strip(".,"))
                }
                first -= people
                self._run.first_words |= first - self._run.keep
                self._run.keep |= first
                # and hidden as that name where the level hides its type ("Barclays" as [INSTITUTION-1])
                for n in given:
                    word = n.split()[0].lower().strip(".,")
                    if word in self._run.first_words:
                        self._hider.aliases.setdefault(word, (kind, n))

    def _known_name(self, phrase: str) -> bool:
        """A phrase the case has already placed: its merchant, a kept or given name, or a person."""
        return phrase.lower() in self._run.keep or self._redacted_name(phrase)

    def _redacted_name(self, phrase: str) -> bool:
        """A phrase that names the case's merchant or one of its people, or shares a word with either."""
        run, low = self._run, phrase.lower()
        if run._merchant_named([phrase]):
            return True
        merchant = {t.lower() for t in run.merchant_terms} | {w.lower() for w in run.listed_words}
        people = {n.lower() for names in run.person_names.values() for n in names}
        return low in merchant or low in people or any(w in merchant for w in low.split())

    def _gather(self, text: str) -> None:
        """At a hiding level, the names a text holds, recorded before any text is hidden, so a name hidden in one text
        is hidden in every other ("Stripe refunded it." at the start of a sentence), whatever their order."""
        if not self.hide:
            return
        self._run.context = text
        self._judge_kept_names(text)
        self._hider.hide(text, self.hide, Counter())

    def prepare(self, texts) -> None:
        """Read every text of a case before any is redacted, so a name spotted in one document (an MLRO field) is
        also replaced where another document mentions it first and less clearly ("ask kemi to resend")."""
        for t in texts:
            if t and t.strip():
                t = normalise(t)
                self._detect(t)
                self._run.harvest(t)
                self._gather(t)

    def redact(self, text: str, *, source: str = "") -> Redacted:
        """`text` with every personal and merchant detail replaced by a placeholder. Raises `RedactionRefused` when
        the read-back finds something left. Traced as "redact.text", unless it's part of a `document`, whose trace
        covers it."""
        if self._in_document:
            return self._redact(text, source)
        run = self._run
        why, made, failed = Counter(run.why), set(run.made_by), None
        # an error is raised again after the trace closes, so its message (which can name the file) isn't recorded
        try:
            with tracing.start("redact.text") as trace:
                trace.input({"chars": len(text), "sha256": tracing.short_hash(text)})
                try:
                    out = self._redact(text, source)
                except Exception as exc:  # noqa: BLE001 - recorded by type only, then raised below
                    failed = exc
                    trace.output(_trace_body(run, why, made, **_failure(exc)))
                    raise tracing.Failed(_failure_type(exc)) from None
                r = out.report
                trace.output(_trace_body(run, why, made, counts=r.counts, hidden=r.hidden, suspected=len(r.suspected)))
        except tracing.Failed:
            raise failed from None
        if failed is not None:  # tracing was off, so nothing stood in for the error
            raise failed
        return out

    def _redact(self, text: str, source: str) -> Redacted:
        run = self._run
        before = Counter(run.counts)
        text = normalise(text)
        self._detect(text)
        run.harvest(text)
        self._gather(text)
        output = self._judge_leftovers(text, redact_text(text, run))
        output, hidden = self._hider.hide(output, self.hide, run.why)
        run.emitted |= self._hider.made
        problems = read_back(output, run)
        if problems:
            raise RedactionRefused(source, dict(problems))
        suspected = {c["phrase"]: c["count"] for c in map(dict, _candidates(output, run))}
        if suspected and self.strict:
            raise RedactionRefused(source, {"suspected_name": sum(suspected.values())})
        counts = {k: n - before.get(k, 0) for k, n in run.counts.items() if n - before.get(k, 0)}
        return Redacted(output, Report(source=source, counts=counts, suspected=suspected, hidden=dict(hidden)))

    def preview(self, text: str) -> Result:
        """What `redact` would release, with the detail the /redact page shows: every replacement with its original,
        the read-back problems and the leftover name-like phrases. Doesn't raise on a failed read-back: the page
        shows the problems instead. For developers testing the redactor; never send its output to a model."""
        run = self._run
        text = normalise(text)
        self._detect(text)
        run.harvest(text)
        start = len(run.trace)
        self._gather(text)
        output = self._judge_leftovers(text, redact_text(text, run))
        output, hidden = self._hider.hide(output, self.hide, run.why)
        run.emitted |= self._hider.made
        candidates = residual_candidates(output, run)
        return Result(
            output=output,
            counts={k: v for k, v in (Counter(c for c, _, _ in run.trace[start:]) + hidden).items() if v},
            replaced=[{"category": c, "original": o, "token": t} for c, o, t in run.trace[start:]],
            # a team or department word alone ("Finance" in a kept job title) isn't worth asking about
            candidates=[
                {"phrase": p, "count": n}
                for p, n in candidates.most_common()
                if not all(w.lower() in TEAM_WORDS for w in p.split())
            ],
            problems=dict(read_back(output, run)),
            people=len(run.person_names),
        )

    def name_field(self, label: str, value: str) -> None:
        """A short answer to a field that asks for a person (as in "Name of MLRO", "Full name") is that person."""
        value = value.strip()
        if label and NAME_FIELD_RE.search(label[-160:]) and 2 <= len(value) <= 80 and not re.search(r"\d|@", value):
            words = value.split()
            if 1 <= len(words) <= 5 and value.lower() not in self._run.keep:
                self._run.rule = "name_field"
                try:
                    self._run.person("name:" + value.lower(), [value])
                finally:
                    self._run.rule = "pattern"

    def dob_field(self, label: str, value: str, date_cell: bool = False) -> None:
        """A date given as the answer to a date-of-birth label (a spreadsheet's "Date of birth" cell, then the date
        cell) is a date of birth wherever it's written in the case, in any of the usual date forms."""
        if label and DOB_LABEL_RE.search(label[-160:]):
            self._dob(value, date_cell)

    def _dob(self, value: str, date_cell: bool) -> None:
        """A cell given as a date of birth: a date cell whatever its format, a cell that reads as a date, or a number
        that's an Excel date serial (a date cell formatted "General")."""
        value = value.strip()
        when = parse_date(value, serial=True)
        if when is not None:
            self._run.dob_values.add(when)
        if date_cell or when is not None or _ANY_DATE_RE.match(value):
            self._run.dob_values.add(value)  # as written too, for a format `parse_date` doesn't read

    def document(self, path: Path) -> RedactedDocument:
        """Any file, read by `redact.files` and redacted segment by segment, with this case's token map.
        Raises `RedactionRefused` if any segment fails; a file with no text comes back with `skipped` set."""
        from redact.files import read

        run = self._run
        why, made, counts, failed = Counter(run.why), set(run.made_by), Counter(run.counts), None
        try:
            with tracing.start("redact.document") as trace:
                try:
                    size = path.stat().st_size
                except OSError:
                    size = None
                self._in_document = True
                try:
                    doc = self._cached_reading(Path(path)) or read(path)
                    trace.input({"kind": tracing.kind(doc.kind), "bytes": size, "segments": len(doc.segments)})
                    result = self._document(doc)
                except Exception as exc:  # noqa: BLE001 - recorded by type only, then raised below
                    failed = exc
                    trace.output(_trace_body(run, why, made, **_failure(exc)))
                    raise tracing.Failed(_failure_type(exc)) from None
                finally:
                    self._in_document = False
                trace.output(
                    _trace_body(
                        run,
                        why,
                        made,
                        counts=tracing.since(run.counts, counts),
                        skipped=doc.skipped or None,
                        skipped_parts=len(doc.skipped_parts),
                    )
                )
        except tracing.Failed:
            raise failed from None
        if failed is not None:  # tracing was off, so nothing stood in for the error
            raise failed
        return result

    def prepare_documents(self, paths) -> None:
        """Read every file of a case before any is redacted, as `prepare` does for texts: a person in a name field or
        a date of birth in a spreadsheet is then also hidden in the files redacted before it, in any of its forms."""
        from redact.files import read

        for path in paths:
            doc = read(Path(path))
            self._scan(doc)
            # `document` redacts this reading, so a file is read once, unless it changed since
            self._prepared[str(Path(path))] = (_file_stamp(Path(path)), doc)

    def _cached_reading(self, path: Path):
        stamp, doc = self._prepared.pop(str(path), (None, None))
        return doc if stamp is not None and stamp == _file_stamp(path) else None

    def _document(self, doc) -> RedactedDocument:
        self._scan(doc)
        name = str(self.redact(doc.name, source=f"{doc.name} name")) if doc.name else ""
        segments, reports = [], []
        for seg in doc.segments:
            where = str(self.redact(seg.location, source="location")) if seg.location else ""
            out = self.redact(seg.text, source=f"{name} {where}".strip())
            segments.append((where, str(out)))
            reports.append(out.report)
        return RedactedDocument(name=name, kind=doc.kind, segments=segments, reports=reports, skipped=doc.skipped)

    def _scan(self, doc) -> None:
        """A document's name fields, date-of-birth cells and columns, and texts, read before any is redacted."""
        dob_columns: set[tuple[str, str]] = set()  # (sheet, column) under a date-of-birth header
        date_cells = set(getattr(doc, "dates_as_text", ()))
        for i, seg in enumerate(doc.segments):
            self.name_field(seg.label, seg.text)
            self.dob_field(seg.label, seg.text, i in date_cells)
            for m in DOB_RE.finditer(seg.text):
                when = parse_date(m.group(2))
                if when is not None:
                    self._run.dob_values.add(when)
            cell = _CELL_RE.search(seg.location)
            if cell is None:
                continue
            column = (seg.location[: cell.start()] + cell.group(1), cell.group(2))
            if len(seg.text) <= 60 and (DOB_HEADER_RE.match(seg.text) or DOB_LABEL_RE.search(seg.text)):
                dob_columns.add(column)
            elif column in dob_columns:
                self._dob(seg.text, i in date_cells)
        self.prepare([doc.name, *(t for seg in doc.segments for t in (seg.location, seg.text))])


Redactor.case_class = CaseRedactor


_CAP_RUN_RE = re.compile(r"(?<![\w\-.@])[A-Z][\w&'’\-]*(?:[ \t]+[A-Z][\w&'’\-]*){0,3}(?![\w\-@])")
_LEADING_RE = re.compile(
    r"^(?:(?:The|This|That|These|Our|Your|Their|A|An|Each|Every|Any|Its|Dear|Hi|Mr|Mrs|Ms|Dr)\b[ \t]*)+"
)


def _hide_candidates(text: str, vocabulary) -> list[str]:
    """Phrases a hiding level may ask the judge about: a run of up to four capitalised words with at least one that
    isn't an ordinary word ("Kessit Pay", "ZORVANE"), never a place or a placeholder, each once."""
    out: dict[str, None] = {}
    for m in _CAP_RUN_RE.finditer(TOKEN_RE.sub(" ", text)):
        phrase = _LEADING_RE.sub("", m.group(0)).strip()
        words = phrase.split()
        if not words or phrase.lower() in COUNTRIES or phrase.lower() in CITIES:
            continue
        if all(known_word(w, vocabulary) for w in words) or (len(words) == 1 and len(phrase) < 3):
            continue
        out.setdefault(phrase, None)
    return list(out)


def _file_stamp(path: Path):
    """A file's modification time and size, to tell whether it changed since it was read; None when it's gone."""
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


_ENDINGS = ("s", "es", "ed", "d", "ing", "ly", "er", "ers", "al")


def _with_postcode(text: str, value: str, near: int) -> str:
    """An address the model found, widened to the whole UK postcode it's part of, so "2AB" of "BS1 2AB" doesn't
    leave "BS1" behind."""
    at = text.find(value, max(0, near - 2))
    if at < 0:
        return value
    start, end = at, at + len(value)
    for m in POSTCODE_RE.finditer(text, max(0, start - 10), min(len(text), end + 10)):
        if m.start() < end and start < m.end():
            start, end = min(start, m.start()), max(end, m.end())
    return text[start:end]


def known_word(word: str, vocabulary: frozenset[str]) -> bool:
    """The word, or its stem without a common English ending ("acquiring" from "acquire")."""
    w = word.lower().strip("'’.-")
    if w in vocabulary:
        return True
    for end in _ENDINGS:
        if w.endswith(end) and len(w) - len(end) >= 3:
            stem = w[: -len(end)]
            if (
                stem in vocabulary
                or stem + "e" in vocabulary
                or (len(stem) > 3 and stem[-1] == stem[-2] and stem[:-1] in vocabulary)
            ):
                return True
    return False


def _candidates(output: str, run: Run) -> list[dict]:
    return [{"phrase": p, "count": n} for p, n in residual_candidates(output, run).most_common()]
