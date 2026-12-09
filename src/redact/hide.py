"""Redaction levels: names the redactor leaves readable by default, hidden on request with their own placeholders.

`hide` is a set of types, or "all" for every one:

- "regulator": public bodies, regulators, financial intelligence units, and sanctions bodies ("FCA", "Malta Gaming
  Authority", "Central Bank of Ireland"), as [REGULATOR-n].
- "institution": card schemes and payment networks ("Visa", "SWIFT"), and banks ("Banco Santander", "Bank of
  Ireland"), as [INSTITUTION-n].
- "provider": payments, fraud, and screening companies a merchant names ("Stripe", "Sumsub", "onfido.com"), as
  [PROVIDER-n].
- "currency": currency codes in capitals ("EUR"), currency names ("pound sterling"), and major cryptocurrencies
  ("Bitcoin", "USDT"), as [CURRENCY-n]. Symbols (€, $, £) stay.
- "checkout": Checkout.com itself, as [CHECKOUT]: its domain, CKO, and "Checkout" as a company or before one of its
  products. A merchant's own "Checkout page" stays.
- "date": every date that exists, in any format ("2024-03-14", "14/03/24", "14 March 2024", "March 14th, 2024",
  "20240314"), as [DATE]. A date of birth stays [DOB].

Standards and laws (PCI DSS, KYC, AML, the Bank Secrecy Act) and countries stay readable at every level. A phrase the
judge kept as one of these types is hidden as that type too. Numbers count per case, as people's do: the same name
gets the same placeholder in every document of a case."""

from __future__ import annotations

import re
from collections import Counter

from redact.engine import (
    _MONTH,
    COUNTRIES,
    PUBLIC_BODIES,
    VENDOR_DOMAINS,
    common_words,
    name_regex,
    parse_date,
    written_as_acronym,
)

TYPES = ("regulator", "institution", "provider", "currency", "checkout", "date")
_FIXED = {"checkout": "[CHECKOUT]", "date": "[DATE]"}  # one placeholder for every name of these types
PLACEHOLDERS = {
    "regulator": "REGULATOR",
    "institution": "INSTITUTION",
    "provider": "PROVIDER",
    "currency": "CURRENCY",
    "checkout": "CHECKOUT",
    "date": "DATE",
}


def hide_types(hide) -> frozenset[str]:
    """`hide` as a set of types: "all", a type, or any iterable of them. Raises ValueError on an unknown type."""
    if not hide:
        return frozenset()
    items = {hide} if isinstance(hide, str) else set(hide)
    if "all" in items:
        return frozenset(TYPES)
    unknown = items - set(TYPES)
    if unknown:
        raise ValueError(f"hide takes {', '.join(TYPES)} or all, not {', '.join(sorted(unknown))}")
    return frozenset(items)


# laws, standards, systems, and places among the public bodies: readable at every level
_NOT_BODIES = {"bsa", "bank secrecy act", "goaml", "eu", "european union", "atol"}
_REGULATORS = sorted((b for b in PUBLIC_BODIES if b not in _NOT_BODIES), key=lambda b: (-len(b), b))
_SCHEMES = ["american express", "mastercard", "unionpay", "discover", "amex", "visa", "jcb", "swift", "sepa"]
_PROVIDERS = sorted(
    {
        "dwolla",
        "plaid",
        "pathward",
        "stripe",
        "adyen",
        "paypal",
        "marqeta",
        "sift science",
        "sift",
        "sumsub",
        "scorechain",
        "forter",
        "ipinfo",
        "onfido",
        "jumio",
        "veriff",
        "trulioo",
        "complyadvantage",
        "chainalysis",
        "elliptic",
        "seon",
        "sardine",
        "unit21",
        "refinitiv",
        "lexisnexis",
        "dow jones",
        "alloy",
        "persona",
        "maxmind",
        "google drive",
    },
    key=lambda p: (-len(p), p),
)
_SCHEME_DOMAINS = {"visa.com", "mastercard.com"}
_PROVIDER_DOMAINS = sorted(VENDOR_DOMAINS - _SCHEME_DOMAINS, key=lambda d: (-len(d), d))

_CAP = r"[A-Z][\w'’&\-]*"
# a capitalised word that isn't one of the words a name ends on, so "Student Council and Parent Council" is two names
_ENDS = r"Authority|Authorities|Commission|Regulator|Ministry|Agency|Council|Board|Treasury|FIU|Ombudsman|Supervisor"
# a name word, capitalised or with one lower-case letter before its capital ("iGaming", "eCommerce")
_WORD_CAP = r"(?:[a-z](?=[A-Z]))?[A-Z][\w'’&\-]*"
_LEAD_CAP = rf"(?!(?:{_ENDS})\b){_WORD_CAP}"
# a capitalised word before a legal form, never its first letter: "Banco do Brasil S.A."
_NAME_CAP = r"[A-Z][\w'’&\-]*+(?!\.[A-Za-z])"
_REGULATOR_LIST_RE = re.compile(r"(?i)(?<![\w.\-])(?:" + "|".join(re.escape(b) for b in _REGULATORS) + r")(?![\w\-])")
# "Malta Gaming Authority", "Kent Council", "Ministry of Finance", "Central Bank of Ireland"
_ENDINGS = _ENDS
_REGULATOR_NAME_RE = re.compile(
    rf"(?<![\w\-])(?:{_LEAD_CAP}[ \t]+(?:(?:of|for|and|on|de|des|du|di)[ \t]+(?:the[ \t]+)?)?){{1,5}}(?:{_ENDINGS})\b"
    rf"(?:[ \t]+of[ \t]+(?:the[ \t]+)?{_CAP}(?:[ \t]+{_CAP})?)?"
    rf"|\b(?:Ministry|Department)[ \t]+(?:of|for)[ \t]+(?:the[ \t]+)?{_CAP}(?:[ \t]+(?:and[ \t]+)?{_CAP}){{0,3}}"
    rf"|\bCentral[ \t]+Bank[ \t]+of[ \t]+(?:the[ \t]+)?{_CAP}(?:[ \t]+{_CAP}){{0,2}}"
    rf"|\b{_CAP}[ \t]+Central[ \t]+Bank\b"
)
_SCHEME_RE = re.compile(r"(?i)(?<![\w.\-])(?:" + "|".join(re.escape(s) for s in _SCHEMES) + r")(?![\w\-])")
_BANK_WORDS = r"Bank|Banque|Banco|Bancorp|Bankhaus|Sparkasse|Credit[ \t]+Union|Building[ \t]+Society"
_LEGAL = r"(?:[ \t]+(?:plc|PLC|Ltd\.?|Limited|AG|SA|S\.A\.|N\.A\.|NA|Inc\.?|GmbH))?"
# a bank: one to four capitalised words before a bank word ("Barclays Bank", "HSBC Bank plc"), or a bank word before
# "of" and a name ("Bank of Ireland"), or a bank word before a name ("Banco Santander", "Bank Negara Malaysia")
_BANK_RE = re.compile(
    rf"(?<![\w\-])(?:{_CAP}[ \t]+){{1,4}}(?:{_BANK_WORDS})\b"
    rf"(?:[ \t]+(?:of|de|do|del|di)[ \t]+(?:the[ \t]+)?{_NAME_CAP})?{_LEGAL}"
    rf"|\b(?:{_BANK_WORDS})[ \t]+(?:of|de|do|del|di)[ \t]+(?:the[ \t]+)?{_NAME_CAP}(?:[ \t]+{_NAME_CAP}){{0,2}}{_LEGAL}"
    rf"|\b(?:Banco|Banque|Bankhaus|Bank)[ \t]+{_NAME_CAP}(?:[ \t]+{_NAME_CAP}){{0,2}}{_LEGAL}"
)
_PROVIDER_RE = re.compile(
    r"(?i)(?<![\w.\-@])(?:"
    + "|".join(re.escape(d) for d in _PROVIDER_DOMAINS)
    + "|"
    + "|".join(re.escape(p) for p in _PROVIDERS)
    + r")(?![\w\-]|\.[a-z])"
)
_SCHEME_DOMAIN_RE = re.compile(r"(?i)(?<![\w.\-@])(?:visa\.com|mastercard\.com)(?![\w\-])")
# Checkout.com itself: its domain and subdomains, CKO, and "Checkout" as a company ("Checkout Ltd") or before one of
# its products ("Checkout Frames"). A merchant's own "Checkout page" or "Checkout flow" stays readable.
_CHECKOUT_PRODUCTS = r"Frames|Hub|Intelligent[ \t]+Acceptance|Hosted[ \t]+Payments[ \t]+Page"
_CHECKOUT_RE = re.compile(
    r"(?<![\w.\-@])(?:(?:[a-z0-9\-]+\.)*(?:Checkout\.com|checkout\.com|CHECKOUT\.COM)"
    rf"|(?:Checkout|CHECKOUT)[ \t]+(?:Ltd\.?|LTD\.?|Limited|SAS|Group|(?:{_CHECKOUT_PRODUCTS})\b)"
    r"|CKO)(?![\w\-])"
)

_CODES = (
    "USD EUR GBP JPY CHF CAD AUD NZD CNY CNH RMB HKD SGD SEK NOK DKK PLN CZK HUF RON BGN ISK TRY RUB UAH ILS AED SAR "
    "QAR KWD BHD OMR JOD EGP ZAR NGN KES GHS INR PKR BDT LKR IDR MYR THB VND PHP KRW TWD BRL MXN ARS CLP COP UYU"
).split()
_CRYPTO_CODES = "BTC ETH USDT USDC LTC XRP BNB XMR TRX DOGE SHIB SOL".split()
_CURRENCY_NAMES = [
    r"(?:US|U\.S\.|American|Canadian|Australian|New[ \t]+Zealand|Hong[ \t]+Kong|Singapore|Taiwan)[ \t]+dollars?",
    r"Swiss[ \t]+francs?",
    r"Japanese[ \t]+yen",
    r"Brazilian[ \t]+reais|Brazilian[ \t]+real",
    r"South[ \t]+African[ \t]+rand",
    r"(?:South[ \t]+)?Korean[ \t]+won",
    r"Mexican[ \t]+pesos?",
    r"pounds?[ \t]+sterling",
    r"sterling",
    r"euros?",
    r"dollars?",
    r"pounds?",
    r"yen",
    r"yuan",
    r"renminbi",
    r"rupees?",
    r"francs?",
    r"kron(?:a|e|or|er)",
    r"zlot(?:y|ys|ych)",
    r"forints?",
    r"dirhams?",
    r"riyals?",
    r"pesos?",
    r"liras?",
    r"lira",
    r"shekels?",
    r"nairas?",
    r"r[o]?ubles?",
    r"baht",
    r"ringgits?",
    r"rupiahs?",
    r"dinars?",
    r"hryvnias?",
    r"bitcoins?",
    r"ethereum",
    r"litecoin",
    r"dogecoin",
    r"stablecoins?",
]
_CURRENCY_RE = re.compile(
    r"(?<![\w.\-])(?:"
    + "|".join(_CODES + _CRYPTO_CODES)
    + r"|USD[ \t]+Coin|Tether|Ether|Solana|Cardano|Monero|Shiba[ \t]+Inu|(?i:"
    + "|".join(_CURRENCY_NAMES)
    + r"))(?![\w\-])"
)
# a date in running text, in the forms people and spreadsheets write; `Hider._date` keeps only one that exists
_ORDINAL = r"(?:st|nd|rd|th)?"
_DATE_RE = re.compile(
    r"(?i)(?<![\w.\-:])(?:(?<!/)|(?<=\d/))(?:"
    r"\d{4}([/.\-])\d{1,2}\1\d{1,2}"
    r"|\d{1,2}([/.\-])\d{1,2}\2(?:\d{4}|\d{2})"
    r"|\d{1,2}[ \t]\d{1,2}[ \t]\d{4}"
    r"|\d{8}"
    rf"|\d{{1,2}}{_ORDINAL}(?:[ \t]+of)?[ \t\-]+{_MONTH},?[ \t\-]+\d{{4}}"
    rf"|{_MONTH}[ \t]+\d{{1,2}}{_ORDINAL},?[ \t]+\d{{4}}"
    r")(?!(?!T\d)\w|/(?!\d{4}-\d)|-|[.:]\d)"  # a timestamp's time ("T10:00") and a range ("/2024-03-20") may follow
)
# a placeholder already in the text: never looked into
_TOKEN_RE = re.compile(r"\[[A-Z][A-Z ]*(?:-\d+)?\]")
_LEAD_RE = re.compile(r"^(?:(?:The|This|That|These|Our|Your|Their|A|An|Each|Every|Any|Its|Local)[ \t]+)+")


def _ordinary(phrase: str) -> bool:
    return phrase.lower() in common_words()


def _ordinary_word(word: str) -> bool:
    """An ordinary word, one with a plural "s" ("Sales", "Pensions"), or a day or month ("Bank Holiday Monday")."""
    low = word.lower()
    return low in common_words() or (low.endswith("s") and low[:-1] in common_words()) or low in _CALENDAR


def _in_heading(text, m) -> bool:
    """A word between capitalised ordinary words, as in a title-case heading."""
    before = re.search(r"([A-Z][a-z]+)[ \t]+$", text[: m.start()])
    after = re.match(r"[ \t]+([A-Z][a-z]+)", text[m.end() :])
    return any(x and _ordinary(x.group(1)) for x in (before, after))


def _sentence_start(text: str, at: int) -> bool:
    before = text[:at].rstrip(" \t\"'“‘(")
    return not before or before[-1] in ".!?\n•-*"


class Hider:
    """One case's hidden names and their placeholders."""

    def __init__(self, judged: dict[str, str] | None = None):
        self.tokens: dict[tuple[str, str], str] = {}
        self.numbers: Counter = Counter()
        self.made: set[str] = set()  # every placeholder it wrote
        self.judged = {} if judged is None else judged  # phrase -> keep type the judge gave it
        self.listed: dict[str, list[str]] = {}  # type -> names the case gave as that type
        # a given name's distinctive first word -> (type, the name): "barclays" -> ("institution", "Barclays Bank UK
        # PLC"), hidden as the name's placeholder
        self.aliases: dict[str, tuple[str, str]] = {}
        self._kind = ""  # the type being hidden now

    def token(self, kind: str, phrase: str) -> str:
        tok = self._token(kind, phrase)
        self.made.add(tok)
        return tok

    def _token(self, kind: str, phrase: str) -> str:
        if kind in _FIXED:
            return _FIXED[kind]
        alias = self.aliases.get(phrase.lower())
        key = (kind, _key(kind, alias[1] if alias and alias[0] == kind else phrase))
        if key not in self.tokens:
            self.numbers[kind] += 1
            self.tokens[key] = f"[{PLACEHOLDERS[kind]}-{self.numbers[kind]}]"
        return self.tokens[key]

    def hide(self, text: str, types: frozenset[str], why: Counter) -> tuple[str, Counter]:
        """`text` with every name of the `types` replaced, and how many of each type were."""
        counts: Counter = Counter()
        if not types:
            return text, counts
        # names the case gave, longest first, before the patterns, so each is hidden whole as its type
        given = sorted(((n, k) for k, names in self.listed.items() for n in names), key=lambda x: (-len(x[0]), x[0]))
        passes = [
            ("date", _DATE_RE, self._date),
            *((kind, name_regex(name), None) for name, kind in given),
            # then each one's first word alone, never inside an address ("ops@barclays.co.uk")
            *((kind, name_regex(word), self._alias) for word, (kind, _) in sorted(self.aliases.items())),
            ("checkout", _CHECKOUT_RE, None),  # before bodies, so "Checkout Frames and the X Board" isn't one body
            ("regulator", _REGULATOR_LIST_RE, self._listed_body),
            ("regulator", _REGULATOR_NAME_RE, self._body_name),
            ("institution", _SCHEME_DOMAIN_RE, None),
            ("institution", _BANK_RE, self._bank),
            ("institution", _SCHEME_RE, self._named),
            ("provider", _PROVIDER_RE, self._named),
            ("currency", _CURRENCY_RE, self._currency),
        ]
        judged = sorted(((p, k) for p, k in self.judged.items() if k in types), key=lambda x: (-len(x[0]), x[0]))
        if judged:
            for phrase, kind in judged:
                passes.append((kind, re.compile(rf"(?<![\w\-]){re.escape(phrase)}(?![\w\-])"), None))
        for kind, pattern, check in passes:
            if kind not in types:
                continue
            self._kind = kind
            text = self._sub(text, kind, pattern, check, counts)
        for kind, n in counts.items():
            why[f"hide.{kind}"] += n
        return text, counts

    def _sub(self, text, kind, pattern, check, counts):
        tokens = [(m.start(), m.end()) for m in _TOKEN_RE.finditer(text)]
        out, pos = [], 0
        for m in pattern.finditer(text):
            if any(a < m.end() and m.start() < b for a, b in tokens):
                continue
            span = check(text, m) if check else (m.start(), m.end())
            if not span:
                continue
            start, end = span
            out.append(text[pos:start])
            out.append(self.token(kind, text[start:end]))
            counts[kind] += 1
            pos = end
        out.append(text[pos:])
        return "".join(out)

    @staticmethod
    def _alias(text, m):
        if text[m.start() - 1 : m.start()] in ("@", ".") or re.match(r"[.@][^\W_]", text[m.end() : m.end() + 2]):
            return None
        return m.start(), m.end()

    @staticmethod
    def _listed_body(text, m):
        word = m.group(0)
        if word.lower().startswith("the "):
            return m.start() + 4, m.end()  # "The Gambling Commission" keeps its "The"
        # a short acronym body only in capitals: "MAS", never "Mas" or "mas"
        if word.lower() in _SHORT_BODIES and not written_as_acronym(word):
            return None
        if word.islower() and _ordinary(word):
            return None
        return m.start(), m.end()

    @staticmethod
    def _body_name(text, m):
        lead = _LEAD_RE.match(m.group(0))
        start = m.start() + (lead.end() if lead else 0)
        phrase = text[start : m.end()]
        if len(phrase.split()) < 2 and not phrase.isupper():
            return None  # "Authority" or "Bank" on its own
        words = re.findall(r"[\w'’&\-]+", phrase)
        if words[-1] in _TRADE_ENDINGS:
            # an ending with a meaning in trade too counts with a word that isn't an ordinary one, often a place:
            # "Kent Council", never "Sales Commission" or "Travel Agency"
            name = [w for w in words if w not in _ENDS_SET and w not in ("of", "for", "and", "the")]
            if all(_ordinary_word(w) and w.lower() not in COUNTRIES for w in name):
                return None
        return start, m.end()

    @staticmethod
    def _bank(text, m):
        """A bank: a name before or after a bank word that isn't only ordinary words or a country ("Barclays Bank",
        "Bank Negara Malaysia"), never "Food Bank", "Your Bank", "UK Bank Holiday", or "the West Bank"."""
        lead = _LEAD_RE.match(m.group(0))
        start = m.start() + (lead.end() if lead else 0)
        phrase = text[start : m.end()]
        if _LEGAL_END_RE.search(phrase):
            return start, m.end()  # "HSBC Bank plc", "Banco do Brasil S.A."
        words = re.findall(r"[\w'’&\-]+", phrase)
        at = next(i for i, w in enumerate(words) if re.fullmatch(_BANK_WORD_RE, w))
        before = words[:at]
        after = [w for w in words[at + 1 :] if w.lower() not in _BANK_GLUE and w not in ("Union", "Society")]
        # a place names a bank after the bank word ("Bank of Ireland"), never before it ("UK Bank Holiday")
        if any(not _ordinary_word(w) and w.lower() not in COUNTRIES for w in before):
            return start, m.end()
        if any(not _ordinary_word(w) or w.lower() in COUNTRIES for w in after):
            return start, m.end()
        return None

    def _named(self, text, m):
        """A scheme or provider name as a name: a domain, in capitals, or capitalised. A name that's also an ordinary
        word counts at the start of a sentence only once the case has hidden it elsewhere ("Stripe refunded")."""
        word = m.group(0)
        if "." in word or word.isupper():
            return m.start(), m.end()
        if not word[:1].isupper():
            return None  # "sift through", "a visa application" stay
        known = (self._kind, _key(self._kind, word)) in self.tokens
        if _ordinary(word) and _sentence_start(text, m.start()) and not known:
            return None  # "Discover more", "Swift action" at the start of a sentence
        if _ordinary(word) and not known and _in_heading(text, m):
            return None  # "Customer Persona Overview": a heading of ordinary words
        return m.start(), m.end()

    @staticmethod
    def _date(text, m):
        if re.search(r"(?i)\b(?:version|ver|v|release|build)\.?[ \t]*$", text[max(0, m.start() - 12) : m.start()]):
            return None  # "Version 1.2.2024"
        return (m.start(), m.end()) if parse_date(m.group(0)) else None  # "31/02/2024" and "99999999" stay

    @staticmethod
    def _currency(text, m):
        word = m.group(0)
        # "Euro 2024", the football tournament
        if word.lower() == "euro" and re.match(r"[ \t]+(?:19|20)\d{2}(?!\d)", text[m.end() :]):
            return None
        # a code or name with another meaning ("a SAR", "PHP code", "a pound of", "sterling work") counts only next
        # to an amount: "SAR 500", "300 pounds", "pounds 30"
        if word.lower() not in _AMBIGUOUS_CURRENCY and word not in _AMBIGUOUS_CODES:
            return m.start(), m.end()
        before, after = text[max(0, m.start() - 12) : m.start()], text[m.end() : m.end() + 12]
        # an amount ends in a digit, so a section number ("1.2.5. SAR following") isn't one
        if re.search(r"\d(?:[\d,.]*\d)?[kKmM]?[ \t]*$", before) or re.match(r"[ \t]*[\d.,]*\d", after):
            return m.start(), m.end()
        return None


def covered(phrase: str) -> bool:
    """Whether a hiding pattern already hides part of `phrase` ("Checkout Frames", "Malta Gaming Board")."""
    return Hider().hide(phrase, frozenset(TYPES) - {"date"}, Counter())[0] != phrase


_AMBIGUOUS_CURRENCY = frozenset({"pound", "pounds", "sterling", "yen", "franc", "francs"})
# codes that are also words or acronyms in the cases: a suspicious activity report, a language, a drawing, "TRY AGAIN"
_AMBIGUOUS_CODES = frozenset({"SAR", "PHP", "CAD", "TRY"})
_ENDS_SET = frozenset(_ENDS.split("|"))
_TRADE_ENDINGS = frozenset({"Commission", "Agency", "Council", "Board"})
_CALENDAR = frozenset(
    "monday tuesday wednesday thursday friday saturday sunday january february march april may june july august "
    "september october november december".split()
)
_BANK_WORD_RE = r"Bank|Banque|Banco|Bancorp|Bankhaus|Sparkasse|Credit|Building"
_BANK_GLUE = frozenset({"of", "de", "do", "del", "di", "the"})
_LEGAL_END_RE = re.compile(r"[ \t](?:plc|PLC|Ltd\.?|Limited|AG|SA|S\.A\.|N\.A\.|NA|Inc\.?|GmbH)$")
_SHORT_BODIES = frozenset(b for b in PUBLIC_BODIES if b.isalpha() and len(b) <= 5)


def _key(kind: str, phrase: str) -> str:
    low = " ".join(phrase.lower().split())
    low = re.sub(r"[ \t]+(?:plc|ltd\.?|limited|ag|sa|s\.a\.|n\.a\.|na|inc\.?|gmbh)$", "", low)
    if kind == "currency":
        low = re.sub(r"(?<=[a-z])s$", "", low)
    if kind == "provider":
        low = re.sub(r"\.(?:com|io|ai|co)$", "", low)
    return low
