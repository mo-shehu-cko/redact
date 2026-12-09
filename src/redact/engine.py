"""Email redaction for the /redact page: patterns, people and merchants, signatures, a read-back and a review scan.

Ported from the standalone tool in the Strands spike (`redact_email.py`), which keeps the file and command-line
version. Everything here works on text in memory: nothing is written, stored or logged. The result lists what was
replaced so the page can show it, which makes the result as sensitive as the pasted email. It is never logged."""

from __future__ import annotations

import bisect
import functools
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from redact.judge import KEEP_AT, KEEP_AT_STRONG, KEEP_TYPES
from redact.names import NameIndex, _legal_free, variants

DATA = Path(__file__).resolve().parent / "data"

GENERIC_DOMAINS = {
    "gmail",
    "googlemail",
    "outlook",
    "hotmail",
    "live",
    "yahoo",
    "icloud",
    "me",
    "proton",
    "protonmail",
    "aol",
    "msn",
    "gmx",
    "mail",
    "zoho",
    "yandex",
    "qq",
}
DEFAULT_KEEP = {
    "google drive",
    "google",
    "visa",
    "mastercard",
    "american express",
    "amex",
    "discover",
    "jcb",
    "unionpay",
    "swift",
    "sepa",
    "pci",
    "dss",
    "aml",
    "kyc",
    "kyb",
    "ofac",
    "fca",
    "psp",
    "mcc",
    "rfi",
    "ptc",
    "aft",
    "checkout",
    "checkout.com",
    # infrastructure and payments companies: shown as written unless listed as "merchant: Name"
    "dwolla",
    "plaid",
    "pathward",
    "stripe",
    "adyen",
    "paypal",
    "marqeta",
    # fraud, KYC and screening vendors merchants name in passing
    "sift",
    "sift science",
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
    "pay to card",
    "account to account",
    "united kingdom",
    "united states",
    "european union",
    "hm treasury",
    "united nations",
}
PUBLIC_BODIES = {
    # regulators, financial intelligence units, sanctions bodies, and standard setters: public bodies an analyst needs
    # to read, which the name model sometimes tags as people ("FINTRAC", "HMT", "FinCEN"). Keeping one can only leave a
    # public body's name readable, never a person's. A short acronym is kept only as written in capitals
    # (`_ACRONYM_BODIES`), so "MAS" stays and "Kemi Mas" doesn't. "SEC", "ESMA", and "IRS" are listed only by their
    # long names. All are kept too, so they're never redacted as anything.
    "hmt",
    "his majesty's treasury",
    "her majesty's treasury",
    "us treasury",
    "u.s. treasury",
    "ofsi",
    # laws an analyst needs to read, named like bodies ("BSA Officer")
    "bsa",
    "bank secrecy act",
    "office of financial sanctions implementation",
    "nca",
    "national crime agency",
    "fintrac",
    "fincen",
    "financial crimes enforcement network",
    "fatf",
    "financial action task force",
    "financial conduct authority",
    "prudential regulation authority",
    "tracfin",
    "amf",
    "acpr",
    "bafin",
    "central bank of ireland",
    "mfsa",
    "cssf",
    "uae fiu",
    "monetary authority of singapore",
    "mas",
    "securities and exchange commission",
    "european banking authority",
    "goaml",
    "austrac",
    "finra",
    "cftc",
    "fdic",
    "ffiec",
    "internal revenue service",
    "oecd",
    "jmlsg",
    "joint money laundering steering group",
    "egmont group",
    "europol",
    "interpol",
    "european securities and markets authority",
    "unsc",
    "un security council",
    "united nations security council",
    # Mo's Golden Set labels and the AML and scheme checks (Mo, 7 Dec): sanctions and treasury
    "ofac",
    "office of foreign assets control",
    "office of foreign asset control",
    "his majesty’s treasury",
    "hm treasury",
    "department of the treasury",
    "us department of the treasury",
    "u.s. department of the treasury",
    "united states treasury",
    "dgt",
    "dg tresor",
    "dg trésor",
    "dg treasury",
    "direction générale du trésor",
    "direction generale du tresor",
    "dfat",
    # financial intelligence units and law enforcement
    "fiu",
    "italian fiu",
    "uif",
    "unità di informazione finanziaria",
    "unita di informazione finanziaria",
    "rcmp",
    "fbi",
    "federal bureau of investigation",
    "canadian anti-fraud centre",
    "assets recovery agency",
    # financial, gambling and data regulators
    "fca",
    "pra",
    "autorité de contrôle prudentiel et de résolution",
    "autorite de controle prudentiel et de resolution",
    "autorité des marchés financiers",
    "autorite des marches financiers",
    "l'autorité des marchés financiers",
    "hmrc",
    "hm revenue and customs",
    "his majesty's revenue and customs",
    "gambling commission",
    "the gambling commission",
    "mga",
    "malta gaming authority",
    "ico",
    "information commissioner's office",
    "office of the privacy commissioner",
    "financial ombudsman service",
    "eba",
    "ecb",
    "european central bank",
    "cysec",
    "dnb",
    "cbi",
    # standard setters and international bodies
    "un",
    "united nations",
    "eu",
    "european union",
    "european commission",
    "wolfsberg group",
    "basel committee",
    "organisation for economic co-operation and development",
    "organisation for economic cooperation and development",
    "nacha",
    "pci security standards council",
    "british bankers association",
    "british bankers' association",
    # travel and other sector bodies
    "iata",
    "atol",
    "abta",
    "apst",
    "drsf",
    "deutscher reisesicherungsfonds",
    "mhra",
    "house of commons",
}
DEFAULT_KEEP |= PUBLIC_BODIES
# public bodies known by a short acronym ("PRA", "UN", "ICO"): kept only when written as one, so "Pra Okafor" and
# "Kemi Un" are people's names
_ACRONYM_BODIES = frozenset(b for b in PUBLIC_BODIES if b.isalpha() and len(b) <= 5)


def written_as_acronym(word):
    """Two capitals or more: "PRA", "BaFin", "FinCEN"; never "Pra" or "pra"."""
    return sum(c.isupper() for c in word) >= 2


def kept_word(word, keep):
    """`word` is kept: in `keep`, and a short-acronym public body only as written in capitals."""
    low = " ".join(word.lower().strip(".,'’").split())
    return low in keep and (low not in _ACRONYM_BODIES or written_as_acronym(word))


# A public body's name can end in one of these: "Italian FIU", "Malta Gaming Authority"
PUBLIC_ENDINGS = frozenset(
    {"authority", "commission", "regulator", "ministry", "government", "council", "agency"} | {"treasury", "fiu"}
)
# Every name the AML and scheme checks need readable, for apps that keep their own phrase lists (PACT's
# golden_phrases): the public bodies, the card schemes and payment networks, and Checkout itself
PUBLIC_NAMES = frozenset(
    PUBLIC_BODIES
    | {"visa", "mastercard", "american express", "amex", "discover", "jcb", "unionpay", "swift", "sepa", "pci"}
    | {"pci dss", "checkout", "checkout.com"}
)

OWN_DOMAINS = {"checkout.com"}
# Tools, vendors and payments companies a merchant names in passing ("we screen with sumsub.com"). A bare mention stays
# readable, subdomains included; an email address at one is still a person and is redacted, and so is any full URL.
VENDOR_DOMAINS = {
    "sumsub.com",
    "ipinfo.io",
    "onfido.com",
    "jumio.com",
    "veriff.com",
    "trulioo.com",
    "complyadvantage.com",
    "refinitiv.com",
    "lexisnexis.com",
    "dowjones.com",
    "chainalysis.com",
    "elliptic.co",
    "seon.io",
    "sardine.ai",
    "unit21.ai",
    "alloy.com",
    "withpersona.com",
    "maxmind.com",
    "stripe.com",
    "adyen.com",
    "paypal.com",
    "plaid.com",
    "dwolla.com",
    "marqeta.com",
    "pathward.com",
    "visa.com",
    "mastercard.com",
    "amazonaws.com",
    "aws.amazon.com",
    "github.com",
    "google.com",
    "microsoft.com",
}


# shop builders, social networks and marketplaces a merchant's site can be hosted on: the platform's name is never the
# merchant's, so the brand is the shop's own label or path ("wrenly" of "wrenly.myshopify.com", "instagram.com/wrenly")
PLATFORM_DOMAINS = {
    "shopify.com",
    "myshopify.com",
    "squarespace.com",
    "wix.com",
    "wixsite.com",
    "webflow.io",
    "webflow.com",
    "bigcommerce.com",
    "mybigcommerce.com",
    "wordpress.com",
    "blogspot.com",
    "weebly.com",
    "square.site",
    "godaddysites.com",
    "carrd.co",
    "bigcartel.com",
    "gumroad.com",
    "etsy.com",
    "instagram.com",
    "facebook.com",
    "fb.com",
    "tiktok.com",
    "linkedin.com",
    "youtube.com",
    "amazon.com",
    "ebay.com",
    "linktr.ee",
    "x.com",
    "twitter.com",
    "wa.me",
}
# a label or path part on a platform that names no shop ("www.etsy.com", "etsy.com/shop/…", "linkedin.com/company/…")
_PLATFORM_HOST_WORDS = {"www", "m", "shop", "store", "web", "app", "company", "in", "pages", "c", "channel", "user"}


def site_brand_source(site):
    """The domain a site's brand is read from: the site itself, or, on a platform the merchant's site is hosted on,
    the shop's own label ("wrenly.myshopify.com") or its first path part as a domain ("instagram.com/wrenly" gives
    "wrenly.instagram.com"); "" for the platform alone ("shopify.com")."""
    site = re.sub(r"^[a-z][a-z0-9+.\-]*://", "", site.strip().lower())
    host, _, path = site.partition("/")
    host = host.rpartition("@")[2].split(":")[0].strip(".")
    platform = next((d for d in PLATFORM_DOMAINS if host == d or host.endswith("." + d)), None)
    if platform is None:
        return host
    labels = [x for x in host[: -len(platform)].strip(".").split(".") if x and x not in _PLATFORM_HOST_WORDS]
    if labels:
        return labels[-1] + "." + platform
    parts = [re.sub(r"[^a-z0-9\-]", "", x.lstrip("@")) for x in path.split("/")]
    part = next((x for x in parts if x and x not in _PLATFORM_HOST_WORDS), "")
    return part + "." + platform if part else ""


def readable_domain(domain, keep=()):
    d = domain.lower()
    return any(d == k or d.endswith("." + k) for k in OWN_DOMAINS | VENDOR_DOMAINS) or d in keep


# second-level labels a country's registry sells under ("wrenly.co.uk", "tamm.com.ng"): the brand is the label before
_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu", "ltd", "plc", "me", "biz", "info"}
# a domain written as the merchant's site: "Website: wrenly.ee", "our site is wrenly.ee", "URL wrenly.ee"
_SITE_CUE_RE = re.compile(
    r"(?i)(?<![^\W\d_])(?:web[ \t]?site|site|web|home[ \t]?page|url|domain)s?[ \t]*(?:is|:|-)?[ \t]*$"
)


def domain_brand(domain):
    """The main label of a domain, the part a merchant's brand is: "wrenly" of "mail.wrenly.co.uk"."""
    labels = [x for x in domain.lower().strip(".").split(".") if x]
    if len(labels) < 2:
        return ""
    labels = labels[:-1]
    if len(labels) >= 2 and labels[-1] in _SECOND_LEVEL:
        labels = labels[:-1]
    return labels[-1]


_PLAIN_ENDINGS = ("s", "es", "ed", "d", "ing")


def plain_word(word, vocabulary=None):
    """A dictionary word, or one with a plain ending ("-s", "-ed", "-ing") on one. A brand that only makes a word with
    "-ly", "-er", or "-al" taken off ("Wrenly") isn't one."""
    vocabulary = common_words() if vocabulary is None else vocabulary
    w = word.lower().strip("'’.-")
    if w in vocabulary:
        return True
    for end in _PLAIN_ENDINGS:
        if w.endswith(end) and len(w) - len(end) >= 3:
            stem = w[: -len(end)]
            if (
                stem in vocabulary
                or stem + "e" in vocabulary
                or (len(stem) > 3 and stem[-1] == stem[-2] and stem[:-1] in vocabulary)
            ):
                return True
    return False


def usable_brand(label, vocabulary=None):
    """Whether a domain's main label can be taken for the merchant's brand: 4 letters or more, not a free mailbox
    ("gmail"), and not a plain dictionary word ("policy"), since hiding one of those would blank ordinary text."""
    return len(label) >= 4 and label not in GENERIC_DOMAINS and not plain_word(label, vocabulary)


# Words that are never worth flagging as a suspected name: sentence openers, section labels and
# payments vocabulary. Used only for the suspected-phrase review, never to decide what gets redacted.
SUSPECT_IGNORE = {
    "each",
    "what",
    "me",
    "app",
    "company",
    "record",
    "peer",
    "source",
    "native",
    "year",
    "at",
    "automatically",
    "user",
    "registration",
    "corporation",
    "st",
    "service",
    "providers",
    "provider",
    "as",
    "before",
    "after",
    "list",
    "you",
    "part",
    "regarding",
    "because",
    "screenshot",
    "enablement",
    "communications",
    "questionnaire",
    "non",
    "money",
    "transfer",
    "strategic",
    "partnerships",
    "financial",
    "earned",
    "wage",
    "access",
    "principal",
    "agreement",
    "specially",
    "designated",
    "nationals",
    "processing",
    "channel",
    "client",
    "admin",
    "tool",
    "mastercard",
    "visa",
    "direct",
}
COMMON_TITLE_WORDS = {
    "activation",
    "modified",
    "entity",
    "product",
    "products",
    "schemes",
    "name",
    "cash",
    "advance",
    "manager",
    "analyst",
    "director",
    "officer",
    "head",
    "sales",
    "senior",
    "drive",
    "mon",
    "tue",
    "wed",
    "thu",
    "fri",
    "sat",
    "sun",
    "jan",
    "feb",
    "mar",
    "apr",
    "jun",
    "jul",
    "aug",
    "sep",
    "sept",
    "oct",
    "nov",
    "dec",
    "due",
    "assigned",
    "comments",
    "body",
    "task",
    "additional",
    "the",
    "and",
    "for",
    "our",
    "your",
    "this",
    "that",
    "with",
    "from",
    "please",
    "thank",
    "thanks",
    "dear",
    "kind",
    "best",
    "regards",
    "hello",
    "team",
    "funds",
    "flow",
    "pay",
    "card",
    "account",
    "payout",
    "payouts",
    "customer",
    "customers",
    "merchant",
    "merchants",
    "business",
    "policy",
    "process",
    "transaction",
    "transactions",
    "monitoring",
    "fraud",
    "risk",
    "compliance",
    "review",
    "document",
    "documents",
    "question",
    "questions",
    "answer",
    "answers",
    "below",
    "above",
    "attached",
    "see",
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
    "subject",
    "sent",
    "date",
    "wrote",
    "original",
    "message",
    "scheme",
    "bank",
    "limited",
    "ltd",
    "inc",
    "llc",
    "plc",
    "gmbh",
    "sanctions",
    "screening",
    "onboarding",
    "application",
    "approval",
    "approved",
    "declined",
    "status",
    "update",
    "request",
    "information",
    "details",
}
NOT_NAMES = {"all", "team", "everyone", "both", "there", "sir", "madam", "colleagues", "folks", "support", "n/a"}
SIGNOFF = re.compile(
    r"^\s*(?:kind regards|best regards|warm regards|regards|best wishes|best|thanks|thank you|many thanks|cheers|"
    r"sincerely|yours sincerely|yours faithfully)\s*[,.!]?\s*$",
    re.I,
)
HEADER_LINE = re.compile(r"^\s*(from|to|cc|bcc|sent|date|subject|reply-to)\s*:\s*(.*)$", re.I)
QUOTE_INTRO = re.compile(r"^\s*on .{5,120} wrote:\s*$", re.I)

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
# a social media handle (@name), the whole of it, however long. It needs a letter, and a time or a figure ("@3pm",
# "@100") is kept.
HANDLE_RE = re.compile(
    r"(?<![\w@.])@(?=[A-Za-z0-9_.]*[A-Za-z])(?![0-9]+(?:[aApP][mM])?(?![A-Za-z0-9_]))[A-Za-z0-9_][A-Za-z0-9_.]*(?<!\.)"
)
URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"')\]]+", re.I)
TLDS = "com|net|org|io|co|uk|eu|de|fr|nl|ie|info|biz|app|dev|ae|sa|us|ca|au|in|sg|hk|ch|es|it|pl|se|no|dk|fi|pt|be|at"
# a bare domain: one ending in a generic TLD above, or in any two-letter one, as every country's is ("wrenpay.ee",
# "Tamm-Ehitus.ee", "SHOP.NG"). Its labels take any case, but a two-letter ending only all lower or all upper, so a
# missing space after a full stop ("the end.So we") isn't a domain.
DOMAIN_RE = re.compile(rf"\b(?:(?i:(?:[a-z0-9\-]+\.)+(?:{TLDS}))|(?:[A-Za-z0-9\-]+\.)+(?:[a-z]{{2}}|[A-Z]{{2}}))\b")
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b")
SWIFT_RE = re.compile(r"(?i)\b(swift|bic)\b([\s:#\-]*)([A-Z0-9]{8,11})\b")
CARD_RE = re.compile(r"\b\d(?:[ \-]?\d){12,18}\b")
# a card number split across table cells, tabs or lines ("| 4111 1111 | 1111 1111 |", "4111 1111\n1111 1111"): groups
# of four (or Amex's 4-6-5), with at least one break that isn't a plain space or hyphen. It's a card only when the
# digits pass the Luhn check, as for CARD_RE.
_CARD_BREAK = r"[ \t\-]*(?:[|\t]|\n(?:[ \t]*[>|])*)[ \t|\-]*|[ \-]"
SPLIT_CARD_RE = re.compile(
    rf"(?<![\d.,])(?:[2-6]\d{{3}}(?:(?:{_CARD_BREAK})\d{{4}}){{2,3}}(?:(?:{_CARD_BREAK})\d{{1,3}})?"
    rf"|3\d{{3}}(?:{_CARD_BREAK})\d{{6}}(?:{_CARD_BREAK})\d{{5}})(?![\d.,])"
)
EIN_RE = re.compile(r"\b\d{2}-\d{7}\b")
# spaces and tabs only, never a line break: two figures on consecutive lines are not one phone number
PHONE_RE = re.compile(r"(?<![\w.])(?<![A-Za-z]-)\(?\+?\d[\d \t().\-]{7,}\d(?!\w)")
VAT_RE = re.compile(r"\b[A-Z]{2}\d{8,12}\b")
SORT_RE = re.compile(r"\b\d{2}-\d{2}-\d{2}\b")
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
# a date written as eight digits, YYYYMMDD or DDMMYYYY, with a month and day that can be; only ever read after a
# date-of-birth cue, never on its own
_EIGHT_DIGIT_DATE = (
    r"(?:(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|(?:0[1-9]|[12]\d|3[01])(?:0[1-9]|1[0-2])(?:19|20)\d{2})"
    r"(?!\d)"
)
# a date-of-birth label in the languages the cases are written in
_DOB_WORDS = (
    r"dob|d\.o\.b\.?|date[\s_]+of[\s_]+birth|birth[\s_]*date|birthday|geburtsdatum|date\s+de\s+naissance"
    r"|fecha\s+de\s+nacimiento|data\s+di\s+nascita|geboortedatum|data\s+de\s+nascimento|data\s+urodzenia"
)
DOB_RE = re.compile(
    rf"(?i)\b(born(?:\s+on)?|{_DOB_WORDS})(?![a-z])[\s:.*\-]*("
    r"\d{4}[/.\-]\d{1,2}[/.\-]\d{1,2}"
    r"|\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}"
    r"|\d{1,2}[ \t]\d{1,2}[ \t]\d{4}(?!\d)"
    rf"|{_EIGHT_DIGIT_DATE}"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH},?\s+\d{{2,4}}"
    rf"|{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{2,4}})"
)
# identity documents: a passport number after its label in several languages, a UK National Insurance number, an
# Indian PAN, a US SSN, and any ID after a national-ID label
PASSPORT_RE = re.compile(
    r"(?i)\b(passport|reisepass|passeport|pasaporte|passaporto|paspoort|passaporte)"
    r"((?:\s+(?:no|number|nr|num|n°|#))?\.?[\s:#]*)((?=[A-Z0-9 ]*\d)[A-Z0-9](?: ?[A-Z0-9]){5,11})\b"
)
NINO_RE = re.compile(r"\b[A-Z]{2}\s?\d{2}\s?\d{2}\s?\d{2}\s?[A-D]\b")
PAN_IN_RE = re.compile(r"\b[A-Z]{3}[PCHFATBLJG][A-Z]\d{4}[A-Z]\b")
SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
NATIONAL_ID_RE = re.compile(
    r"(?i)\b(national\s+id(?:entity)?(?:\s+(?:no|number|card))?|id\s+(?:no|number|card)|nric|nin|ssn|"
    r"tax\s+id|tin|personalausweis|dni|nie|cpf|aadhaar|emirates\s+id|bvn)"
    r"([\s.:#]*)((?=[A-Z0-9\-]*\d)[A-Z0-9][A-Z0-9\-]{5,20})\b"
)
# an IBAN in any case, kept only if its check digits are valid, so "gb82west12345698765432" goes and a product code
# that happens to look like one stays
IBAN_CUE_RE = re.compile(r"(?i)\b(iban)([\s:#\-]*)([a-z]{2}\d{2}(?:\s?[a-z0-9]{2,4}){3,8})\b")
IBAN_ANY_RE = re.compile(r"(?i)\b[a-z]{2}\d{2}(?:\s?[a-z0-9]{4}){2,7}(?:\s?[a-z0-9]{1,4})?\b")


def iban_ok(raw):
    s = re.sub(r"\s", "", raw).upper()
    if not 15 <= len(s) <= 34:
        return False
    digits = "".join(str(int(c, 36)) for c in s[4:] + s[:4])
    return int(digits) % 97 == 1


# an email written out to dodge filters: "jane dot doe at example dot com", "jane.doe[at]example[dot]com",
# "tunde (at) quokkawren (dot) com", "tunde @ quokkawren.com"
# Two shapes: a bracketed "at" or a spaced "@", with any dots; or a plain " at ", which only counts with a spelled
# " dot " ("staff at checkout.com" is a sentence, "jane dot doe at example dot com" is an address)
_AT = r"(?:\s*[\[({]\s*at\s*[\])}]\s*|\s+@\s*|\s*@\s+)"
_DOT = r"(?:\s*[\[({]\s*dot\s*[\])}]\s*|\s+dot\s+|\.)"
_SDOT = r"(?:\s*[\[({]\s*dot\s*[\])}]\s*|\s+dot\s+)"
_PART = r"[a-z0-9_%+\-]+"
SPELLED_EMAIL_RE = re.compile(
    rf"(?i)(?<![\w.]){_PART}(?:{_DOT}{_PART})*{_AT}{_PART}(?:{_DOT}{_PART})*{_DOT}[a-z]{{2,24}}\b"
    rf"|(?<![\w.]){_PART}(?:{_DOT}{_PART})*\s+at\s+{_PART}(?:{_DOT}{_PART})*{_SDOT}[a-z]{{2,24}}\b"
)
_DIGIT_WORD = r"(?:zero|oh|nought|one|two|three|four|five|six|seven|eight|nine|double|triple)"
SPELLED_PHONE_RE = re.compile(rf"(?i)\b{_DIGIT_WORD}(?:[\s,\-]+{_DIGIT_WORD}){{6,}}\b")
# a bare domain with a path ("linkedin.com/in/tunde-adeyemi-123", "shop.ng/p/ada-obi"): its path can carry a name.
# On another two-letter ending it stops at a query ("wa.me/<number>?text=hello"), which the other passes still read.
PATH_URL_RE = re.compile(
    rf"(?i)\b(?:(?:[a-z0-9\-]+\.)+(?:{TLDS})/[^\s<>\"')\]]+|(?:[a-z0-9\-]+\.)+[a-z]{{2}}/[^\s<>\"')\]?]+)"
)
TITLE_NAME_RE = re.compile(r"\b(?:Mr|Mrs|Ms|Miss|Dr)\.?\s+([A-Z][a-z'’\-]+)")
TITLE_ACRONYM_RE = re.compile(r"\b(?:Mr|Mrs|Ms|Miss|Dr|MR|MRS|MS|MISS|DR)\.?[ \t]+([A-Z]{2,5})\b")
# a surname in capitals after a title in title case ("Ms OBI", "Mr QUILLFEATHER", "Dr ADEYEMI-CLARKE")
TITLE_CAPS_RE = re.compile(r"\b(?:Mr|Mrs|Ms|Miss|Dr)\.?[ \t]+([A-Z]{2,}(?:-[A-Z]{2,})*)(?![\w-])")
CASEREF_RE = re.compile(r"\b0\d{7}\b")
LONGNUM_RE = re.compile(r"(?<!\d\.)\b\d{7,}\b")  # not the fraction of a decimal
AMOUNT_CUE_RE = re.compile(r"(?:[$€£¥]|\b(?:USD|EUR|GBP|AED|SGD|HKD|AUD|CAD|CHF|JPY|ILS)\b)\s*$", re.I)


COUNT_NOUN_RE = re.compile(
    r"[ \t]+(?:transactions?|txns?|payments?|orders?|customers?|users?|merchants?|items?|units?|records?|"
    r"chargebacks?|disputes?|refunds?|payouts?|sessions?|visits?|downloads?|installs?|subscribers?|members?)\b",
    re.I,
)


def identifier_number(text, start, end):
    """A seven-plus digit run that could be an account or registration number. A round figure (four or more trailing
    zeros, as in 2400000) or one right after a currency (USD 1250500) is an amount and stays."""
    digits = text[start:end]
    if COUNT_NOUN_RE.match(text, end):
        return False
    return not digits.endswith("0000") and not AMOUNT_CUE_RE.search(text[max(0, start - 6) : start])


IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
POSTCODE_RE = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b")
STREET_RE = re.compile(
    r"\b\d{1,5}\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\s+(?:Street|St|Road|Rd|Avenue|Ave|Lane|Ln|Drive|Dr|Way|Square|"
    r"Court|Place|Boulevard|Blvd)\b"
)
# the house number after the street, as in German, Dutch, Nordic and Polish addresses: "Hauptstrasse 17",
# "Keizersgracht 123", "ul. Marszałkowska 10"; and "rue de la Paix 12" / "Calle Mayor 5" forms
STREET_AFTER_RE = re.compile(
    r"\b[A-ZÄÖÜÅØÆ][a-zäöüßåøæéè\-]+(?:strasse|straße|str\.|weg|gasse|platz|allee|ring|damm|ufer|gracht|laan|"
    r"straat|plein|kade|gade|gatan|vägen|veien|vej)\s+\d{1,4}[a-zA-Z]?\b"
    r"|\b(?:ul\.|rue|avenue|calle|carrer|via|viale|rua|avenida|boulevard|piazza|plaza)\s+(?:[A-Za-zÀ-ÿ'’\-]+\s+){1,4}"
    r"\d{1,4}[a-zA-Z]?\b"
)
# local names of cities in CITIES, so an address match that is only a postcode and a city is left alone
CITY_EXONYMS = {
    "münchen",
    "munchen",
    "köln",
    "koln",
    "wien",
    "praha",
    "roma",
    "milano",
    "lisboa",
    "firenze",
    "napoli",
    "torino",
    "genève",
    "geneve",
    "zürich",
    "warszawa",
    "kraków",
    "krakow",
    "bruxelles",
    "brussel",
    "den haag",
    "s-gravenhage",
    "moskva",
    "al qahirah",
    "dubayy",
}
# an email's sender line ("From: Kadri Tamm <kadri@wrenly.ee>"), where the merchant's own address is
SENDER_LINE_RE = re.compile(r"(?im)^[ \t>*]*(?:from|sender|reply-to)[ \t]*:[^\n]*")
DISPLAY_NAME_RE = re.compile(r"([A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){0,3})\s*<[^<>@\s]+@[^<>\s]+>")
GREETING_RE = re.compile(
    r"^\s*(?i:hi|hello|dear|hey)\s+(?:(?i:mr|mrs|ms|dr|miss)\.?\s+)?(?!(?:Mr|Mrs|Ms|Dr|Miss)\b)"
    r"([A-Z][a-z'’\-]+(?:[ \t][A-Z][a-z'’\-]+)?)",
    re.M,
)
TITLE_SEQ_RE = re.compile(r"\b[A-Z][a-z]{2,}(?:[ \t]+[A-Z][a-z]{2,})+\b")
# a run of two words or more in capitals, a word in title case among them, with any part after a hyphen
# ("IFEOMA ADEYEMI-CLARKE", "Ifeoma ADEYEMI-CLARKE"); a run with no word in capitals is TITLE_SEQ_RE's
# capitals with an accent count ("SÁ", "MÜLLER")
_UP = "A-ZÀ-ÖØ-Þ"
# a brand written in camel case counts as one word ("PayPal OWUSU")
_CAPS_WORD = rf"(?:[A-Z][{_UP}]+|[A-Z][a-z]+(?:[A-Z][a-z]+)+|[A-Z][a-z]{{2,}})(?:-(?:[A-Z][{_UP}]+|[A-Z][a-z]{{2,}}))*"
_CAPS_RUN_RE = re.compile(rf"\b{_CAPS_WORD}(?:[ \t]+{_CAPS_WORD})+\b")
# the rest of a double-barrelled surname after a word ("-Hale" of "Rowan-Hale")
_BARREL_AFTER_RE = re.compile(r"(?:-[A-Z][a-z]{2,})+(?![^\W\d_])")
# short words said before a name to address someone ("Ok Quillfeather, thanks")
_INTERJECTIONS = frozenset({"ok", "oh"})
# a first name of two letters before a word in title case or capitals ("Lo Quillfeather", "Jo OKOH"), not at the start
# of a longer phrase ("De Nederlandsche Bank")
_SHORT_FIRST_RE = re.compile(
    r"\b([A-Z][a-z])[ \t]+([A-Z][a-z]{2,}(?:-[A-Z][a-z]{2,})*|[A-Z]{3,}(?:-[A-Z]{3,})*)\b(?![ \t]+[A-Z])"
)
# a double-barrelled surname alone in capitals ("ADEYEMI-CLARKE")
_CAPS_BARREL_RE = re.compile(r"\b[A-Z]{3,}(?:-[A-Z]{3,})+\b")
CITIES = {
    "abu dhabi",
    "abuja",
    "accra",
    "addis ababa",
    "amman",
    "amsterdam",
    "ankara",
    "antwerp",
    "athens",
    "atlanta",
    "auckland",
    "bangalore",
    "bangkok",
    "barcelona",
    "beijing",
    "beirut",
    "belfast",
    "berlin",
    "birmingham",
    "bogota",
    "boston",
    "brisbane",
    "bristol",
    "brussels",
    "bucharest",
    "budapest",
    "buenos aires",
    "cairo",
    "calgary",
    "cape town",
    "cardiff",
    "casablanca",
    "chennai",
    "chicago",
    "cologne",
    "colombo",
    "copenhagen",
    "cork",
    "dakar",
    "dallas",
    "delhi",
    "den haag",
    "denver",
    "dhaka",
    "doha",
    "dubai",
    "dublin",
    "dusseldorf",
    "edinburgh",
    "florence",
    "frankfurt",
    "geneva",
    "gibraltar",
    "glasgow",
    "gothenburg",
    "guangzhou",
    "hamburg",
    "hanoi",
    "helsinki",
    "hong kong",
    "houston",
    "hyderabad",
    "islamabad",
    "istanbul",
    "jakarta",
    "jeddah",
    "jerusalem",
    "johannesburg",
    "kampala",
    "karachi",
    "kathmandu",
    "kolkata",
    "krakow",
    "kuala lumpur",
    "kuwait city",
    "kyiv",
    "lagos",
    "lahore",
    "las vegas",
    "leeds",
    "leicester",
    "lima",
    "limassol",
    "lisbon",
    "liverpool",
    "london",
    "los angeles",
    "luxembourg",
    "lyon",
    "madrid",
    "manama",
    "manchester",
    "manila",
    "marseille",
    "melbourne",
    "mexico city",
    "miami",
    "milan",
    "monaco",
    "montreal",
    "moscow",
    "mumbai",
    "munich",
    "muscat",
    "nairobi",
    "naples",
    "new york",
    "newcastle",
    "nicosia",
    "nottingham",
    "osaka",
    "oslo",
    "ottawa",
    "paris",
    "perth",
    "philadelphia",
    "porto",
    "prague",
    "pretoria",
    "riga",
    "rio de janeiro",
    "riyadh",
    "rome",
    "rotterdam",
    "san diego",
    "san francisco",
    "san jose",
    "santiago",
    "sao paulo",
    "seattle",
    "seoul",
    "seville",
    "shanghai",
    "sharjah",
    "sheffield",
    "shenzhen",
    "singapore",
    "sofia",
    "southampton",
    "stockholm",
    "stuttgart",
    "sydney",
    "taipei",
    "tallinn",
    "tehran",
    "tel aviv",
    "tokyo",
    "toronto",
    "toulouse",
    "turin",
    "utrecht",
    "valencia",
    "vancouver",
    "vienna",
    "vilnius",
    "warsaw",
    "washington dc",
    "wellington",
    "zurich",
}
COUNTRIES = {
    "united kingdom",
    "england",
    "scotland",
    "wales",
    "ireland",
    "united states",
    "usa",
    "uk",
    "uae",
    "france",
    "germany",
    "spain",
    "italy",
    "netherlands",
    "nigeria",
    "kenya",
    "ghana",
    "india",
    "china",
    "japan",
    "canada",
    "australia",
    "european union",
    "south africa",
    "brazil",
    "mexico",
    "singapore",
    "switzerland",
    "sweden",
    "norway",
    "denmark",
}


def _country_names() -> frozenset[str]:
    """data/countries.txt: every country and territory, as places that stay readable."""
    try:
        text = (DATA / "countries.txt").read_text(encoding="utf-8")
    except OSError:
        return frozenset()
    return frozenset(ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#"))


COUNTRIES |= _country_names()


def _iso_rows() -> list[list[str]]:
    """data/iso3166.tsv: every country's ISO 3166 alpha-2 code, alpha-3 code, and short name."""
    try:
        text = (DATA / "iso3166.tsv").read_text(encoding="utf-8")
    except OSError:
        return []
    return [ln.split("\t") for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]


ISO_CODES = frozenset(c.lower() for row in _iso_rows() for c in row[:2])
# each code's country, by its one-word name, for a country that is also a given name ("Jordan JOR", "Chad TD")
_CODE_COUNTRY = {
    c.lower(): row[2].lower() for row in _iso_rows() if len(row) > 2 and " " not in row[2] for c in row[:2]
}


@functools.cache
def _place_names_re() -> re.Pattern:
    """A place's name of two words or more or with a hyphen, written whole, in any of its usual forms: "&" or "and",
    "St" or "Saint", with or without its bracketed part ("Antigua & Barbuda", "St Lucia", "Cocos (Keeling) Islands",
    "Guinea-Bissau", "New York")."""
    names = {n for n in COUNTRIES | CITIES if " " in n or "-" in n} | {r[2].lower() for r in _iso_rows() if len(r) > 2}
    forms = set()
    for name in names:
        for form in (name, re.sub(r"\s*\([^)]*\)", "", name).strip()):
            forms |= {form, ascii_fold(form)}
    word = {"&": r"(?:&|and)", "and": r"(?:&|and)", "st": r"(?:saint|st\.?)", "saint": r"(?:saint|st\.?)"}
    word |= {"is": r"(?:is\.?|islands)", "islands": r"(?:is\.?|islands)"}
    parts = []
    for form in sorted(forms, key=len, reverse=True):
        words = form.replace("’", "'").split()
        if len(words) < 2 and "-" not in form:
            continue
        parts.append(r"[\s,]+".join(word.get(w, re.escape(w).replace("'", "['’]")) for w in words))
    return re.compile(r"(?<![\w&])(?:" + "|".join(parts) + r")(?![\w])", re.IGNORECASE)


# a country risk rating, as a country table gives it ("Kenya KEN High")
RISK_WORDS = frozenset({"high", "medium", "low", "prohibited"})
LOCATION_CUE_RE = re.compile(
    r"\b(?:based|located|headquartered|incorporated|registered|established|operating|operates|offices?|branch|"
    r"resident|residing|living|lives|moved|relocated)\s+(?:in|at|to|from)\s+(?:the\s+)?"
    r"([A-Z][a-z]+(?:[ \-][A-Z][a-z]+){0,2})"
)
CITY_RE = re.compile(
    r"\b(?:"
    + "|".join(r"\s+".join(map(re.escape, c.title().split())) for c in sorted(CITIES, key=len, reverse=True))
    + r")\b"
)
TITLES = {"Mr", "Mrs", "Ms", "Miss", "Dr"}
PHONE_CUE_RE = re.compile(
    r"(?i)\b(?:tel|telephone|phone|mobile|mob|cell|fax|call|whatsapp|ext|extension)\b[\s.:#]*"
    r"(\+?\d[\d \t\-()]{1,16}\d(?:[ \t]*\n[ \t]*\d[\d \t\-]{1,12}\d)?)\b"
)
ENTITY_ID_RE = re.compile(r"\b(?:ent|cli|pay|act|src|tok|sid|evt|wid|pro|cus|ps|sess|pi)_[A-Za-z0-9]{8,}\b")
LABEL_PERSON_RE = re.compile(
    r"(?im)^[ \t\u2022*\-]*(?:assigned to|case owner|owner|contact name|primary name|created by|last modified by|"
    r"submitted by|requested by|signatory|director|ubo)[ \t]*:?[ \t]+([^\n@]{2,60}?)[ \t]*$"
)
_ROLES = (
    r"mlro|money laundering reporting officer|compliance officer|compliance lead|head of compliance|"
    r"ceo|cfo|coo|cto|chief executive|managing director|director|founder|co-founder|owner|ubo|"
    r"beneficial owner|signatory|contact person|point of contact|nominated officer|deputy mlro"
)
# a word that doesn't start with a lower-case letter (an initial such as "J." counts); scripts without case pass
_WORD = r"(?![a-zß-ÿā-ž])(?:[^\W\d_]\.|[^\W\d_]+(?:[\-'’][^\W\d_]+)*)"
_NAME = rf"({_WORD}(?:[ \t]+{_WORD}){{0,3}})"
# A role followed by a capitalised name, as in "Our MLRO is Tunde Adeyemi" or "Director: Amélie Durand". Any script's
# letters count, but the first must be upper case where the script has case, so "the director is responsible" doesn't.
ROLE_NAME_RE = re.compile(
    rf"(?i:\b(?:{_ROLES})\b)(?:[ \t]+(?i:is|was|will be))?[ \t]*[:\-–]?[ \t]+(?=[^\W\d_])(?=\S*[A-ZÀ-ÞĀ-ſ])" + _NAME
)
# Words after a phrase that is usually followed by a person: "Prepared by", "Thanks to", "ask", "approver:".
# `action_names` decides which of the words that follow are a name.
# the up to three words a cue's name is read from
_CUE_VALUE = r"((?:[^\W\d_][^\W\d_'’\-]*)(?:(?:[ \t]+|,[ \t]*|[ \t]*\n[ \t]*)[^\W\d_][^\W\d_'’\-]*){0,2})"
_CUE_VALUE_RE = re.compile(r"[ \t:,\-]*" + _CUE_VALUE)
ACTION_CUE_RE = re.compile(
    r"(?i)\b(?:(?:prepared|signed|approved|reviewed|submitted|completed|authored|written|escalated|assigned|"
    r"forwarded|requested|verified|checked|raised|owned|handled)[ \t]+(?:by|to)|thanks[ \t]+to|ask(?:ed)?|"
    # a sign-off with the name on the same line: "Thanks, Tunde", "Kind regards, Grace"
    r"(?:(?:many[ \t]+)?thanks|thank[ \t]+you|(?:kind|best|warm|warmest)[ \t]+regards|regards|cheers|best)(?=[ \t]*,)|"
    r"spoke[ \t]+(?:to|with)|talked[ \t]+to|chat(?:ted)?[ \t]+(?:w/|with)|call[ \t]+with|met[ \t]+with|"
    r"(?:email|e-mail|message|note|call|reply|update|word|letter)[ \t]+from|"
    r"approver|reviewer|preparer|contact|cc|applicant|customer|client|beneficiary|payee|cardholder|"
    r"account[ \t]+holder|shareholder|guarantor|signer)(?![^\W\d_])[ \t:,\-]*" + _CUE_VALUE
)


# people brought into a thread: "adding Tariq and Nayomi to help", "looping in Kemi", "cc'ing Ade + Tunde"
ADD_PEOPLE_CUE_RE = re.compile(
    r"(?i)(?<![^\W\d_])(?:adding|added|looping[ \t]+in|looped[ \t]+in|loop[ \t]+in|cc['’]?ing|cc['’]?d|"
    r"copying[ \t]+in|copied[ \t]+in|introducing|welcoming)[ \t]+([^\n]{1,120})"
)
_NAME_LIST_SPLIT = re.compile(r"(?i)[ \t]*(?:,|&|\+|(?<![^\W\d_])and(?![^\W\d_]))[ \t]*")


def added_names(value, keep=(), vocabulary=frozenset()):
    """The people after an `ADD_PEOPLE_CUE_RE` cue, up to four, joined by commas, "and", "&" or "+": each item as
    `action_names` reads it ("Tariq", "Grace Hope"; never "Policy" or "the team"). The first item that isn't a
    person ends the list."""
    out = []
    for item in _NAME_LIST_SPLIT.split(value)[:4]:
        name = action_names(item, keep, vocabulary)
        if not name:
            break
        out.append(name)
        if name != item.strip():
            break  # "Nayomi to help push": the name ended inside this item, so the list ends too
    return out


# a quoted name in a JSON or key=value field: "first":"Imani", last_name='Kimathi', "contact_name": "Ade Bello"
KV_NAME_RE = re.compile(
    r"(?i)[\"']?\b((?:first|last|given|family|middle|full|sur|fore|contact|owner|director|ubo|holder|applicant|"
    r"customer|account_holder|beneficiary)[_ \-]?(?:name)?|surname|forename)[\"']?\s*[:=]\s*"
    r"[\"']([^\"'\n,{}]{2,60})[\"']"
)


# cues only ever followed by a person, so a lone word ending the clause after one is a name: "chat w/ obi, risk ok"
PERSON_ONLY_CUE_RE = re.compile(
    r"(?i)^(?:spoke[ \t]+(?:to|with)|talked[ \t]+to|chat(?:ted)?[ \t]+(?:w/|with)|call[ \t]+with|met[ \t]+with|"
    r"thanks[ \t]+to)"
)
_CLAUSE_WORD_RE = re.compile(r"([^\W\d_][^\W\d_'’\-]*)[ \t]*(?:[,;:.!?)]|$|\n)")
# words that follow "spoke with" and aren't a person: pronouns, groups, and roles and parties met in a case
_NOT_A_PERSON_AFTER_CUE = frozenset(
    (
        "him her them us me you it everyone someone somebody anyone nobody all both each others people this "
        "that these those one team teams counsel procurement audit auditor regulator partner vendor supplier "
        "bank acquirer merchant client customer agent broker lawyer solicitor accountant manager director "
        "boss colleague staff leadership investors police"
    ).split()
)
# capitalised words then a verb only a person does: "Our customer Hope Street called twice."
PERSON_VERBS = frozenset(
    (
        "called phoned rang emailed e-mailed messaged texted wrote said says asked replied confirmed "
        "complained mentioned explained told"
    ).split()
)
PERSON_VERB_RE = re.compile(
    r"((?:[A-ZÀ-Þ][^\W\d_'’\-]*(?:[\-'’][^\W\d_]+)*[ \t]+){1,3})(?=(?:"
    + "|".join(sorted(PERSON_VERBS, key=len, reverse=True))
    + r")\b)"
)


def cue_names(cue, value, keep=(), vocabulary=frozenset()):
    """The person after an `ACTION_CUE_RE` cue: what `action_names` finds, else capitalised words followed by a
    person's verb, else, after a cue only ever followed by a person, a lone word ending the clause. A kept phrase
    right after the cue is skipped, so the name after it is read ("Ask Salesforce Service Console Zed Quillfeather")."""
    spans = [(m.end(), m.group(0).lower().strip(".,'’")) for m in re.finditer(r"[^\s,]+", value)]
    kept_end = next((spans[j - 1][0] for j in range(len(spans), 0, -1) if " ".join(w for _, w in spans[:j]) in keep), 0)
    value = value[kept_end:].lstrip(" \t")
    name = action_names(value, keep, vocabulary)
    if name:
        return name
    if m := PERSON_VERB_RE.match(value):
        words = m.group(1).split()
        if not any(w.lower() in keep or w.lower() in NOT_NAMES or w.lower() in COUNTRIES for w in words):
            return " ".join(words)
    if PERSON_ONLY_CUE_RE.match(cue) and (m := _CLAUSE_WORD_RE.match(value)):
        low = m.group(1).lower()
        plural = low.endswith("s") and low not in name_words() and known_word(low[:-1])  # "regulators", "auditors"
        if (
            not plural
            and low not in keep
            and low not in _NOT_A_PERSON_AFTER_CUE
            and low not in NOT_NAMES
            and low not in TEAM_WORDS
            and low not in COUNTRIES
            and low not in CITIES
            and len(low) >= 2
        ):
            return m.group(1)
    return ""


def action_names(value, keep=(), vocabulary=frozenset()):
    """The leading words of an `ACTION_CUE_RE` match that read as a person, joined by spaces, or "".

    A word counts when it's coined (in no word list: "tunde", "Folasade"), or capitalised and either a first name
    that's also a word ("Will", "Grace") or after an accepted word on the same line ("Smith" in "Will Smith").
    The first word that doesn't count ends the name, so "Contact Support" and "Prepared by Risk team" give ""."""
    out, line_break = [], False
    for m in re.finditer(r"[^\s,]+|\n", value):
        w = m.group(0)
        if w == "\n":
            line_break = True
            continue
        low = w.lower().strip("'’-")
        if low in keep or low in COMMON_TITLE_WORDS or low in NOT_NAMES or len(low) < 2 or low in CITIES:
            break
        if len(low) < 3 and not w[:1].isupper():  # "to", "at", "on": the word list has nothing under 3 letters
            break
        if low in PERSON_VERBS:  # "Grace Hope emailed us": the verb ends the name, though no word list has it
            break
        if low in COUNTRIES or low in CITY_EXONYMS or ascii_fold(low) in CITIES:
            break
        coined = not known_word(low) and low not in vocabulary and low not in name_words() and _latin(w[0])
        capital = w[:1].isupper()
        if coined or (capital and (low in name_words() or (out and not line_break))):
            out.append(w)
            line_break = False
            continue
        break
    return " ".join(out)


LABEL_MERCHANT_RE = re.compile(
    r"(?im)^[ \t\u2022*\-]*(?:merchant name|account name|legal name|trading name|company name|business name|merchant)"
    r"[ \t]*:[ \t]*([^\n]{2,80}?)[ \t]*$"
)
# the merchant's other names: a trading name ("d/b/a Zorbalek Pay", "trading as 'Brindle'"), a former name, or a
# company of its group ("our sister company, Quokka Labs"). Each one is hidden as the merchant is.
_COMPANY_NAME = r"((?:The[ \t]+)?[A-Z0-9][\w&'’.\-]*(?:[ \t]+(?:&|and|of|[A-Z0-9][\w&'’.\-]*)){0,5})"
OTHER_NAME_CUE_RE = re.compile(
    r"(?<![^\W\d_])(?:(?i:d/b/a|d\.b\.a\.?|dba|doing[ \t]+business[ \t]+as|trading[ \t]+as|trades[ \t]+as|t/a|"
    r"operating[ \t]+as|formerly(?:[ \t]+known[ \t]+as)?|f/k/a|fka|also[ \t]+known[ \t]+as|a/k/a|"
    r"(?:parent|sister|holding|group|affiliated?|related|associated)[ \t]+(?:company|entity|business)"
    r"(?:[ \t]+(?:is|called|named))?|subsidiary(?:[ \t]+of)?))"
    r"[ \t]*[,:]?[ \t]*[\"'“‘(]?[ \t]*" + _COMPANY_NAME
)
LEGAL_SUFFIX_RE = re.compile(
    r"[ ,]+(?:inc|ltd|limited|llc|plc|gmbh|corp|corporation|co|sa|ag|bv|nv|pty|lp|llp)\.?$", re.I
)
DAYS_AND_LEADERS = {"am", "pm", "on", "at", "wrote", "from", "to", "cc", "sent"}
CAP_RUN_RE = re.compile(r"\b[A-Z][a-z]+(?:[ \t]+[A-Z][a-z]+)*\b")
SINGLE_CAP_RE = re.compile(r"\b[A-Z][a-z]+\b")
TOKEN_RE = re.compile(r"\[[A-Z]+(?:-\d+)?\]")
# a capitalised company name with a legal ending: "Northstar Bicycle Works Ltd", "NORTHSTAR CYCLES LIMITED"
COMPANY_RE = re.compile(
    r"\b(?:[A-Z][\w&'’-]*[ \t]+){1,5}"
    r"(?:Ltd|LTD|Limited|LIMITED|LLC|Inc|INC|Plc|PLC|GmbH|GMBH|Corp|LLP|Pty Ltd|AG|BV|NV)\b\.?"
)


def luhn_ok(digits):
    total, flip = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if flip:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
        flip = not flip
    return total % 10 == 0


def canon_addr(addr):
    """An address without any `+folder` tag, so john.doe+billing@x.com and john.doe@x.com are one person."""
    local, _, domain = addr.lower().partition("@")
    return local.split("+", 1)[0] + "@" + domain


def name_from_local(local):
    parts = [p for p in re.split(r"[._\-+]", local) if p.isalpha() and len(p) > 1]
    return " ".join(p.capitalize() for p in parts) if len(parts) >= 2 else ""


# the most calls a case makes to the judge for each purpose, so a case of many files can't run for hours
JUDGE_MAX = 500


class Run:
    """State shared by every email in one input file."""

    def __init__(self, extra_names, keep, global_index=None, places=False):
        # a plain line is a person; "merchant: Name" is a company
        self.people = {}  # normalised key -> token
        # (lone word, "person" or "org") -> how often the model tagged it so, across the case so far
        self.model_tags = Counter()
        # for traces: how often each rule decided something, and the rule that made each person's placeholder
        self.why = Counter()
        self.made_by = {}  # token -> rule
        self.rule = "pattern"  # the rule registering people right now; callers set it around their calls
        self.person_names = {}  # token -> set of name strings
        self.counts = Counter()
        self.trace = []  # (category, original text) in the order replaced, for the page's "what was replaced" list
        self.merchant_terms = set()
        self.merchant_res = []  # spellings of the case's own merchant the index can't match: initials, glued, spaced
        # one-word merchants the caller listed, hidden as written whatever the other layers skip
        self.listed_words = set()
        # the distinctive words of the case's own merchant (`case_merchant`), never of a phrase a rule later took for
        # it or of other listed names, so one company taken for the merchant can't bring in another
        self.merchant_words = set()
        self.brands = set()  # domain labels taken for the merchant's brand (`learn_brand`)
        self.listed_mid = set()  # ordinary words of a merchant's name, hidden only mid-sentence
        self.global_index = global_index
        # City names and "based in X" places. Off by default: only people and merchants need hiding, and a judge
        # needs to read where a merchant operates. Street addresses and postcodes are always redacted.
        self.places = places
        self.addresses = set()  # street addresses found by the name model (redact.ner), replaced as [ADDRESS]
        self.judge_kept = {}  # phrase -> the keep type the judge gave it, for `redact.hide`
        self.dob_values = set()  # dates (or a cell's text) given for a date-of-birth label, replaced as [DOB]
        self.case_ids = {}
        self._explicit = (-1, None)
        self.private_terms = set()  # everything the read-back must not find
        self.cased_terms = set()  # names made of ordinary words: checked only as written
        self.part_terms = set()  # lone parts that are ordinary words: checked as written, mid-sentence
        self.listed_part_terms = set()  # (part, token) of a listed person: checked as they were replaced
        user_keep = {k.lower() for k in keep}
        self.user_keep = user_keep
        self.keep = user_keep | DEFAULT_KEEP
        # a given name's first word, kept alone ("barclays" of "Barclays Bank UK PLC"): a person's name with it in
        # wins ("Kemi Adeyemi" over "Adeyemi Trust Bank")
        self.first_words = set()
        self.n_external = self.n_checkout = self.n_person = 0
        self.pending_people = []
        # the app's own words (`Redactor(vocabulary=...)`), read as ordinary words, never as coined names
        self.vocabulary: frozenset[str] = frozenset()
        # names a weak layer registered (an unexplained capitalised phrase): their ordinary words never go alone
        self.weak_names: set[str] = set()
        # a second opinion on detected people (`redact.judge`), the text being read for it, and its answers
        self.judge = None
        self.context = ""
        self.verdicts: dict[str, tuple[str, float] | None] = {}
        for n in extra_names:
            if n.lower().startswith("merchant:"):
                self.add_merchant(n.split(":", 1)[1].strip(), explicit=True)
            else:
                self.pending_people.extend(role_line_names(n))

    def add_merchant(self, name, explicit=False):
        """A company name, without its legal ending, and its first word when that word is distinctive."""
        for term in variants(name):
            first = term.split()[0] if term.split() else ""
            if term == first and (term.lower() in COMMON_TITLE_WORDS or (term.lower() in self.keep and not explicit)):
                continue
            if explicit and term.lower() not in self.user_keep:
                self.keep.discard(term.lower())  # listing a company as a merchant overrides the built-in keep list
            self.merchant_terms.add(term)
        if explicit:
            terms, res = merchant_forms(name, self.keep)
            self.merchant_terms |= terms
            self.merchant_res += res
            word = _legal_free(name)
            if (
                re.fullmatch(r"[^\W\d_]{2,}", word)
                and word.lower() not in COMMON_TITLE_WORDS
                and word.lower() not in self.user_keep
            ):
                self.listed_words.add(word)
            # each distinctive word of a longer name is hidden on its own too ("Wren" from "Quokka Wren Payments"):
            # people shorten a merchant to any one of its words, not only the first
            # people shorten a merchant to any one of its words, not only the first. A distinctive word ("Wren" from
            # "Quokka Wren Payments") is hidden wherever it's written with a capital; an ordinary English word only
            # mid-sentence, where its capital marks it as a name. Company words ("Payments", "Group") stay.
            for part in re.split(r"[\s\-_/&,.]+", word):
                if (
                    re.fullmatch(r"[^\W\d_]{3,}", part)
                    and part != word
                    and not _never_a_lone_name(part)
                    and part.lower() not in self.user_keep
                    and part.lower() not in self.keep
                ):
                    (self.listed_mid if _ordinary(part) else self.listed_words).add(part)

    def case_token(self, number):
        """The same case number gets the same token, [CASE-1], [CASE-2], through the whole thread."""
        if number not in self.case_ids:
            self.case_ids[number] = f"[CASE-{len(self.case_ids) + 1}]"
        return self.case_ids[number]

    def explicit_index(self):
        """The merchants named in this run (names box, labels, email domains), matched in any case."""
        if self._explicit[0] != len(self.merchant_terms):
            index = NameIndex(cased_singles=False)
            for term in self.merchant_terms:
                index.add(term)
            self._explicit = (len(self.merchant_terms), index)
        return self._explicit[1]

    def merchant_spans(self, text):
        spans = list(self.explicit_index().find(text))
        for rx in self.merchant_res:
            # a word straight after a [MERCHANT] token is the merchant's, even when it's also a dictionary word
            after_token = rx.pattern.startswith(_AFTER_TOKEN)
            spans += [m.span() for m in rx.finditer(text) if after_token or not _known_glued(m.group(0))]
        if self.global_index is not None:
            spans += self.global_index.find(text)
        out = []
        for a, b in sorted(spans, key=lambda x: (x[0], -(x[1] - x[0]))):
            if out and a < out[-1][1]:
                continue
            if text[a:b].lower() in self.keep:
                continue
            out.append((a, b))
        return out

    def find_existing(self, name):
        parts = {p.lower() for p in name.split() if len(p) >= 3}
        for tok, names in self.person_names.items():
            for n in names:
                nparts = {p.lower() for p in n.split()}
                if name.lower() == n.lower() or (parts and parts <= nparts):
                    return tok
        return None

    def person(self, key, names, domain=None, explicit=False, strong=False):
        """The token for one person. A detected phrase that names a team, a place or a kept company is skipped
        (`not_person`); a person the caller lists (`explicit`) never is. A single ordinary word that isn't also a
        first name ("Customer", "Policy", "COMPLIANCE") is skipped too, unless the cue is `strong`: a title
        ("Mr Price") or a confident model hit."""
        key = key.lower()
        if explicit and key.startswith("name:"):
            self._unkeep(names)
        if key.startswith("name:") and _never_a_lone_name(key[5:]):
            self.why["person.skip.never_a_lone_name"] += 1
            return None  # "Re", "Be", "Pay": not a person's whole name, even when listed
        if key.startswith("name:") and not explicit and not_person(next((n for n in names if n), key[5:]), self.keep):
            # a company with one of the merchant's own words in it is the merchant, whatever their order or spelling
            # around it ("Wren Quokka Payments", "Quoka Wren Payments"), so no word of it is left
            phrase = next((n for n in names if n), key[5:]).strip()
            if self._holds_merchant_word(phrase):
                self.why["person.to_merchant"] += 1
                self.add_merchant(phrase)
                return None
            self.why["person.skip.not_person"] += 1
            return None
        if (
            key.startswith("name:")
            and not explicit
            and not strong
            and any(_lone_word(n, self.vocabulary) for n in names if n)
        ):
            self.why["person.skip.ordinary_word"] += 1
            return None
        if key.startswith("name:") and not explicit and self._merchant_named(names):
            self.why["person.to_merchant"] += 1
            return None
        # asked before a phrase joins a person by a shared word too: "Sift Science" isn't "Kemi Science"
        if key not in self.people and key.startswith("name:") and not explicit and self.judge is not None:
            verdict = self.ask_judge(names[0] if names and names[0] else key[5:])
            if verdict and verdict[0] in KEEP_TYPES and verdict[1] >= (KEEP_AT_STRONG if strong else KEEP_AT):
                self.why[f"judge.keep.{verdict[0]}"] += 1
                phrase = names[0] if names and names[0] else key[5:]
                self.judge_kept[phrase] = verdict[0]
                return None
        if key not in self.people and key.startswith("name:"):
            existing = self.find_existing(key[5:])
            if existing:
                self.people[key] = existing
        if key not in self.people:
            if domain in OWN_DOMAINS:
                self.n_checkout += 1
                tok = f"[CHECKOUT-{self.n_checkout}]"
            elif domain:
                self.n_external += 1
                tok = f"[EXTERNAL-{self.n_external}]"
            else:
                self.n_person += 1
                tok = f"[PERSON-{self.n_person}]"
            self.people[key] = tok
            self.person_names[tok] = set()
            self.made_by[tok] = "listed" if explicit else self.rule
            self.why[f"person.new.{self.made_by[tok]}"] += 1
        tok = self.people[key]
        for n in names:
            parts = {p.strip(".,") for p in re.split(r"[\s\-–]+", (n or "").lower()) if p.strip(".,")}
            self.keep -= parts & self.first_words
            if n and n.lower() not in NOT_NAMES:
                self.person_names[tok].add(n)
                (self.cased_terms if plain_name(n) else self.private_terms).add(n)
        return tok

    def _unkeep(self, names):
        """A person the caller lists beats a keep, the caller's own or one shared from other cases: the name, each of
        its parts, and any kept phrase that holds the whole name are no longer kept in this case."""
        for n in names:
            low = " ".join((n or "").lower().split())
            if not low:
                continue
            drop = {low} | {p.strip(".,") for p in low.split() if len(p.strip(".,")) >= 2}
            whole = re.compile(r"(?<![^\W_])" + re.escape(low) + r"(?![^\W_])")
            drop |= {k for k in self.keep if whole.search(k)}
            self.keep -= drop
            self.user_keep -= drop

    def ask_judge(self, phrase, purpose="person"):
        """The judge's (type, confidence) for a phrase, asked once a case, in the text being read now. A judge that
        fails is switched off for the case, so the rules decide alone, as with no judge. Each purpose ("person" for
        the person check, "hide" for a hiding level) has its own `JUDGE_MAX` calls a case, so hiding never uses up
        the person check's; past them a new phrase gets no verdict and stays as the rules left it."""
        low = phrase.lower()
        if low not in self.verdicts and self.why[f"judge.asked.{purpose}"] >= JUDGE_MAX:
            self.why["judge.capped"] += 1
            self.why[f"judge.capped.{purpose}"] += 1
            return None
        if low not in self.verdicts:
            try:
                self.verdicts[low] = self.judge(phrase, self.context)
                self.why["judge.asked"] += 1
                self.why[f"judge.asked.{purpose}"] += 1
            except Exception:
                self.verdicts[low] = None
                self.why["judge.failed"] += 1
                self.judge = None
        return self.verdicts[low]

    def _merchant_named(self, names):
        """A detected phrase that names the merchant, not a person: its first word is one of the merchant's words
        ("Northstar Cycles" when the merchant is "Northstar Bicycle Works Ltd"), or its words run together make a
        merchant term, such as the name in its email domain ("Northstar Cycles" for northstarcycles.example). It
        becomes a merchant name, so it's replaced as [MERCHANT] and never as a person."""
        terms = {t.lower() for t in self.merchant_terms}
        for n in names:
            words = re.findall(r"[^\W_]+", n or "")
            if not words:
                continue
            first = re.search(r"[^\W_]+", n)
            spans = self.merchant_spans(n)
            if any(a <= first.start() < b for a, b in spans) or "".join(words).lower() in terms:
                self.add_merchant(n.strip())
                return True
        return False

    def _merchant_words(self):
        """The merchant's distinctive one-word terms: four letters or more, and no generic company word."""
        return {
            t.lower()
            for t in self.merchant_terms
            if " " not in t and len(t) >= 4 and t.lower() not in GENERIC_COMPANY_WORDS
        }

    def name_part(self, word):
        """A kept word that is a surname after a first name ("Owusu" of "Ama Owusu" with Owusu Payments Ltd given):
        a given name's first word, kept alone only for the name."""
        return word.lower().strip(".,'’") in self.first_words

    def third_party(self, label, own=False):
        """A domain label that names someone other than the merchant: a given or kept name ("hmrc" with HMRC given,
        "barclays" with Barclays Bank UK PLC given), a public body, or a bank ("hsbcbank", "bank-zorvane"), never a
        brand that only starts with the word ("bankvora"). The merchant's own address or site is never a bank's by its
        name alone (`own`: "snackbank.ee"), so a brand ending in "bank" is hidden; a bank the case gives stays."""
        kept = {w for phrase in self.keep for w in phrase.split()}
        bank = not own and bool(re.search(r"bank$|(?:^|[-_])bank(?:[-_]|$)", label))
        return label in kept or label in PUBLIC_BODIES or bank

    def learn_brand(self, domain):
        """The main label of a domain the merchant writes from or names as its site is its brand ("wrenly" of
        "kadri@wrenly.ee"): hidden as the merchant, spaced too ("Wren Pay" of "wrenpay"), and its words make a
        company the model finds the merchant."""
        if readable_domain(domain, self.keep):
            return
        platform = any(domain == d or domain.endswith("." + d) for d in PLATFORM_DOMAINS)
        label = domain.split(".")[0] if platform else domain_brand(domain)
        if label in self.brands or not usable_brand(label, self.vocabulary) or self.third_party(label, own=True):
            return
        self.brands.add(label)
        self.why["merchant.brand_from_domain"] += 1
        self.add_merchant(label, explicit=True)
        self.case_merchant(label)

    def case_merchant(self, name):
        """The case's own merchant or one of its aliases, as `Redactor.case(merchant=..., aliases=...)` names them:
        their distinctive words are the ones a company the model finds needs to be taken for it. Other listed names
        and phrases never add words."""
        self.merchant_words |= {
            w.lower()
            for w in re.findall(r"[^\W_]+", _legal_free(name))
            if len(w) >= 4 and w.lower() not in GENERIC_COMPANY_WORDS and not _kind_word(w)
        }

    def _holds_merchant_word(self, phrase):
        """Whether `phrase` has a distinctive word of the merchant's name as the case gave it ("Wren" of "Quokka Wren
        Payments Ltd"). A word that says what kind of body it is ("Bank", "Authority") never counts."""
        return any(w.lower() in self.merchant_words for w in re.findall(r"[^\W_]+", phrase))

    def company_names(self, text):
        """A company name with a legal ending that contains one of the merchant's distinctive words, or whose first
        word starts a glued merchant term, is the merchant too, written in full: "Northstar Bicycle Works Ltd" once
        "Northstar" or "northstarcycles" is known, so no part of it is left."""
        words = self._merchant_words()
        if not words:
            return
        # a name whose words run together make a glued merchant term: "Tidewater Kites" for tidewaterkites.example
        for m in TITLE_SEQ_RE.finditer(text):
            if m.group(0).replace(" ", "").replace("\t", "").lower() in words:
                self.add_merchant(m.group(0))
        for m in COMPANY_RE.finditer(text):
            phrase = m.group(0).strip()
            parts = [w.lower() for w in re.findall(r"[^\W_]+", phrase)]
            # or its first word starts a glued merchant term, such as an email domain's ("northstarcycles")
            glued = len(parts[0]) >= 5 and any(t.startswith(parts[0]) and t != parts[0] for t in words)
            if (glued or any(w in words for w in parts)) and phrase not in self.merchant_terms:
                self.add_merchant(phrase)

    def register_address(self, addr, display="", own=False):
        if canon_addr(addr) in self.keep:  # a shared mailbox the user listed stays readable
            return None
        local, _, domain = canon_addr(addr).partition("@")
        names = {display.strip(), name_from_local(local)}
        tok = self.person(canon_addr(addr), names, domain)
        self.private_terms.add(addr.lower())
        self.private_terms.add(canon_addr(addr))
        if not readable_domain(domain):  # a vendor's domain names a tool, not the merchant
            label = domain.split(".")[0] if "." in domain else domain
            if label not in GENERIC_DOMAINS and len(label) >= 4 and not self.third_party(label):
                self.merchant_terms.add(label)
            # the brand comes from the merchant's own addresses only: a sender ("From:"), never a bank or a provider
            # the case writes to
            if own:
                self.learn_brand(domain)
        return tok

    def harvest(self, text):
        self.context = text
        senders = [(m.start(), m.end()) for m in SENDER_LINE_RE.finditer(text)]

        def sent(at):
            return any(a <= at < b for a, b in senders)

        for m in DISPLAY_NAME_RE.finditer(text):
            name = m.group(1)
            addr = EMAIL_RE.search(text[m.start() : m.end() + 80])
            words = name.split()
            while words and (words[0].lower() in COMMON_TITLE_WORDS or words[0].lower() in DAYS_AND_LEADERS):
                words.pop(0)
            if addr and words:
                self.register_address(addr.group(0), " ".join(words), own=sent(m.start()))
        for m in EMAIL_RE.finditer(text):
            self.register_address(m.group(0), own=sent(m.start()))
        for m in DOMAIN_RE.finditer(text):
            if _SITE_CUE_RE.search(text[max(0, m.start() - 24) : m.start()]):
                self.learn_brand(m.group(0))
        for m in GREETING_RE.finditer(text):
            name = m.group(1)
            if name.lower() not in NOT_NAMES:
                # a greeted name is a person's, even an ordinary word ("Hello Ama,", "Hi Zed")
                self.person("name:" + name.lower(), [name], strong=True)
        for m in TITLE_NAME_RE.finditer(text):
            self.person("name:" + m.group(1).lower(), [m.group(1)], strong=True)
        # a body's acronym after a title is someone's name ("Ms MAS", "Dr PRA"), so the title goes with it
        for m in TITLE_ACRONYM_RE.finditer(text):
            if m.group(1).lower() in _ACRONYM_BODIES:
                self.person("name:" + m.group(0).lower(), [m.group(0)], strong=True)
        # any other word in capitals after a title in title case is a surname ("Ms OBI", "Mr QUILLFEATHER")
        for m in TITLE_CAPS_RE.finditer(text):
            self.person("name:" + m.group(1).lower(), [m.group(1)], strong=True)
        for m in LABEL_PERSON_RE.finditer(text):
            value = m.group(1).strip()
            if 1 <= len(value.split()) <= 4 and all(w[:1].isupper() for w in value.split()):
                self.person("name:" + value.lower(), [value])
        for m in ROLE_NAME_RE.finditer(text):
            value = m.group(1).strip()
            if value.lower() not in NOT_NAMES:
                self.person("name:" + value.lower(), [value])
        for m in KV_NAME_RE.finditer(text):
            value = m.group(2).strip()
            words = value.replace(",", " ").split()
            if 1 <= len(words) <= 4 and not re.search(r"\d|@", value) and value.lower() not in self.keep:
                self.person("name:" + value.lower(), [value])
        spans = _kept_spans(text, self)
        for m in ACTION_CUE_RE.finditer(text):
            value = m.group(1)
            # a kept phrase after the cue, longer than the words it reads, is skipped ("Ask OE Template for SOP Zed")
            end = next((b for a, b in spans if a <= m.start(1) < b), None)
            if end is not None:
                after = _CUE_VALUE_RE.match(text, end)
                value = after.group(1) if after else ""
            name = cue_names(m.group(0), value, self.keep, self.vocabulary)
            if name:
                self.person("name:" + name.lower(), [name])
        for m in ADD_PEOPLE_CUE_RE.finditer(text):
            for name in added_names(m.group(1), self.keep, self.vocabulary):
                self.person("name:" + name.lower(), [name])
        for m in LABEL_MERCHANT_RE.finditer(text):
            self.add_merchant(m.group(1))
        for m in OTHER_NAME_CUE_RE.finditer(text):
            name = re.sub(r"(?:[ \t]+(?:&|and|of))+$", "", m.group(1)).strip(" .'’")
            if len(name) >= 2 and name.lower() not in self.keep and not known_word(name.lower()):
                self.add_merchant(name, explicit=True)
        lines = text.splitlines()
        for i, ln in enumerate(lines):
            if SIGNOFF.match(ln):
                for nxt in lines[i + 1 : i + 3]:
                    s = nxt.strip()
                    if 1 <= len(s.split()) <= 4 and all(w[:1].isupper() for w in s.split()) and not EMAIL_RE.search(s):
                        self.person("name:" + s.lower(), [s])
                        break
        self.company_names(text)


_WORDS: frozenset[str] | None = None
_NAME_WORDS: frozenset[str] | None = None


def name_words() -> frozenset[str]:
    """data/name-words.txt: ordinary words that are also first names ("will", "grace", "bill"). Loaded once."""
    global _NAME_WORDS
    if _NAME_WORDS is None:
        path = DATA / "name-words.txt"
        try:
            _NAME_WORDS = frozenset(w for w in path.read_text().split() if w[:1] != "#" and w.islower())
        except OSError:
            _NAME_WORDS = frozenset()
    return _NAME_WORDS


_ENDINGS = ("s", "es", "ed", "d", "ing", "ly", "er", "ers", "al")


def common_words() -> frozenset[str]:
    """data/common-words.txt.gz: lower-case English words without first names. Loaded once."""
    global _WORDS
    if _WORDS is None:
        import gzip

        path = DATA / "common-words.txt.gz"
        try:
            with gzip.open(path, "rt") as f:
                _WORDS = frozenset(line.strip() for line in f if line[:1] != "#")
        except OSError:
            _WORDS = frozenset()
    return _WORDS


def known_word(word, vocabulary=None) -> bool:
    """An ordinary word: in the vocabulary (default: the common-words list), or its stem without a common ending."""
    vocabulary = common_words() if vocabulary is None else vocabulary
    w = word.lower().strip("'’.-")
    if w in vocabulary:
        return True
    # a plural in "-ies" of a word in "-y" ("policies", "entities"), with 4 letters or more before the "y" so a surname
    # isn't folded into a word ("Davies" isn't "davy")
    if w.endswith("ies") and len(w) >= 7 and w[:-3] + "y" in vocabulary:
        return True
    for end in _ENDINGS:
        if w.endswith(end) and len(w) - len(end) >= 3:
            stem = w[: -len(end)]
            if stem in vocabulary or stem + "e" in vocabulary:
                return True
            if len(stem) > 3 and stem[-1] == stem[-2] and stem[:-1] in vocabulary:
                return True
    return False


GENERIC_COMPANY_WORDS = {
    "payments",
    "payment",
    "pay",
    "group",
    "holdings",
    "holding",
    "technologies",
    "technology",
    "tech",
    "services",
    "solutions",
    "global",
    "international",
    "digital",
    "systems",
    "ventures",
    "partners",
    "labs",
    "capital",
    "the",
    "and",
    "of",
    "online",
    "trading",
    "company",
    "enterprises",
    "industries",
    "worldwide",
    "uk",
    "us",
    "eu",
}
_LEGAL_WORDS = {
    "inc",
    "ltd",
    "llc",
    "plc",
    "limited",
    "co",
    "corp",
    "corporation",
    "gmbh",
    "sa",
    "ag",
    "bv",
    "nv",
    "llp",
    "pty",
    "pte",
    "lp",
}


_AFTER_TOKEN = r"(?<=\[MERCHANT\])"


@functools.cache
def _accented() -> dict[str, str]:
    """Each ASCII letter and the Latin letters that fold to it: "o" -> "oòóôõöøō…"."""
    out: dict[str, set[str]] = {}
    for cp in range(0xC0, 0x250):
        c = chr(cp)
        base = ascii_fold(c)
        if len(base) == 1 and base.isascii() and base.isalpha():
            out.setdefault(base.lower(), set()).add(c.lower())
            out.setdefault(base.upper(), set()).add(c.upper())
    return {b: "".join(sorted(v)) for b, v in out.items()}


def _fold_escape(word):
    """`re.escape(word)`, with each plain letter also matching its accented forms, so a merchant registered as
    "Spelautomatforening" is found where an email writes "SPELAUTOMATFÖRENING"."""
    acc = _accented()
    return "".join(f"[{c}{acc[c]}]" if c in acc else re.escape(c) for c in word)


def _shortened(word):
    """A shortened form of a long merchant word straight after a [MERCHANT] token: its first four and last four
    letters with letters left out between ("SPELAUTFÖRENING" for "Spelautomatforening")."""
    if len(word) < 10:
        return ""
    return rf"{_fold_escape(word[:4])}[^\W\d_]{{0,{len(word) - 8}}}{_fold_escape(word[-4:])}"


def _known_glued(word):
    """A run-on match that is itself a dictionary word ("Wrench" for the merchant word "Wren") is not the merchant."""
    w = word.strip(" .*@_-").lower()
    return w.isalpha() and (w in common_words() or w in name_words())


_JOINING_WORDS = {"and", "of", "the", "for", "und", "et", "de", "y"}


def merchant_forms(name, keep=()):
    """Other ways a case's own merchant gets written, from its registered name "Quokka Wren Payments Ltd":
    sub-phrases ("Wren Payments"), its distinctive words alone ("Quokka"; "Wren" only as written), the words glued
    or run into a longer word ("QuokkaWren", "WrenPay", "Wrenly", "QUOKKAWREN*ORDER"), spelled out with spaces or
    dots ("Q U O K K A"), and initials ("QWP", "Q.W.P."). Returns (terms for the name index, regexes)."""
    words = [w for w in re.findall(r"[^\W_]+", name) if w.lower() not in _LEGAL_WORDS]
    distinct = [w for w in words if w.lower() not in GENERIC_COMPANY_WORDS and len(w) >= 3]
    terms, res = set(), []
    for i in range(len(words)):
        for j in range(i + 2, len(words) + 1):
            sub = words[i:j]
            if any(w in distinct for w in sub):
                terms.add(" ".join(sub))
    for w in distinct:
        low = w.lower()
        if low in keep or low in COMMON_TITLE_WORDS:
            continue
        ordinary = known_word(low) or low in name_words()
        if len(w) >= 4:
            # the word, alone or with letters run on ("Wrenly", "WrenPay", "quokkawren"): any case for a coined
            # word, as written or in capitals for an ordinary one; a run-on result that is itself a word stays
            flags = 0 if ordinary else re.I
            body = _fold_escape(w) if not ordinary else f"(?:{_fold_escape(w)}|{_fold_escape(w.upper())})"
            res.append(re.compile(rf"(?<![^\W\d_]){body}[^\W\d_]*", flags))
            res.append(
                re.compile(rf"(?<![^\W\d_])[^\W\d_]+{_fold_escape(low)}(?![^\W\d_])", re.I)
                if not ordinary
                else re.compile(r"(?!x)x")
            )
            spaced = r"[ .]{1,2}".join(_fold_escape(c) for c in w)
            res.append(re.compile(rf"(?<![^\W\d_]){spaced}(?![^\W\d_])", re.I))
        # the word straight after an earlier match of the merchant, in any case and with or without accents
        # ("[MERCHANT]_wren", "Quokka & Wren"), or shortened ("[MERCHANT] SPELAUTFÖRENING")
        after = f"(?:{_fold_escape(w)}|{_shortened(w)})" if _shortened(w) else _fold_escape(w)
        res.append(re.compile(rf"{_AFTER_TOKEN}[\s_&.\-]{{0,3}}{after}(?![^\W\d_])", re.I))
    # initials, with and without the small joining words ("ZQK" and "ZAQK" for "Zorbalek and Quintavelle Kappa"),
    # also run into a number, a code or a plural ("ZQK2", "ZQK_ops", "ZQKs")
    for kept in (words, [w for w in words if w.lower() not in _JOINING_WORDS]):
        caps = [w[0] for w in kept if w[:1].isalpha()]
        if len(caps) >= 3:
            initials = r"\.?\s?".join(re.escape(c.upper()) for c in caps) + r"\.?"
            res.append(re.compile(rf"(?<![^\W\d_])(?<!\.){initials}(?=s?(?![^\W\d_]))"))
    return terms, res


ZERO_WIDTH_RE = re.compile("[\u00ad\u034f\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
# Cyrillic and Greek letters drawn like Latin ones, as in "Сhinedu Okаfor"
_LOOKALIKE = dict(
    zip(
        "АВЕКМНОРСТХаеорсухіјѕԁԛԝΑΒΕΖΗΙΚΜΝΟΡΤΥΧαοιν",
        "ABEKMHOPCTXaeopcyxijsdqwABEZHIKMNOPTYXaoiv",
        strict=True,
    )
)
_MIXED_WORD_RE = re.compile(r"[^\W\d_]+")


def normalise(text):
    """Text as a reader sees it: compatibility forms folded (fullwidth letters, ligatures), invisible characters
    dropped, and lookalike Cyrillic or Greek letters inside an otherwise Latin word turned into Latin ones."""
    text = ZERO_WIDTH_RE.sub("", unicodedata.normalize("NFKC", text))

    def fix(m):
        w = m.group(0)
        if any(c in _LOOKALIKE for c in w) and any(c.isascii() for c in w):
            return "".join(_LOOKALIKE.get(c, c) for c in w)
        return w

    return _MIXED_WORD_RE.sub(fix, text)


def ascii_fold(term):
    """ "Zoë Ångström-Müller" -> "Zoe Angstrom-Muller": the way a name gets retyped without accents."""
    folded = unicodedata.normalize("NFKD", term.replace("ß", "ss").replace("ø", "o").replace("Ø", "O"))
    return "".join(c for c in folded if not unicodedata.combining(c))


TEAM_WORDS = {
    "compliance",
    "risk",
    "payments",
    "payment",
    "operations",
    "ops",
    "finance",
    "legal",
    "support",
    "onboarding",
    "underwriting",
    "sales",
    "accounts",
    "billing",
    "security",
    "fraud",
    "kyc",
    "aml",
    "admin",
    "hr",
    "team",
    "teams",
    "treasury",
    "partnerships",
    "product",
    "engineering",
    "marketing",
    "customer",
    "success",
    "service",
    "services",
    "management",
    "board",
    "department",
    "dept",
    "desk",
    "office",
    "unit",
    "division",
    "committee",
    "group",
}
# a last word that makes a phrase an organisation or a place, not a person
ORG_ENDINGS = {
    "team",
    "teams",
    "services",
    "service",
    "house",
    "state",
    "kingdom",
    "emirates",
    "republic",
    "department",
    "dept",
    "operations",
    "ops",
    "group",
    "office",
    "desk",
    "division",
    "unit",
    "committee",
    "board",
    "council",
    "ministry",
    "authority",
    "commission",
    "agency",
    "fiu",
    "university",
    "college",
    "school",
    "hospital",
    "airport",
    "station",
    "province",
    "region",
    "county",
    "district",
    "territory",
    "islands",
    "union",
    "association",
    "foundation",
    "institute",
    "bureau",
    "court",
    "exchange",
    "network",
    "platform",
    "programme",
    "program",
}


# a last word that makes a phrase a company ("Okafor Holdings", "Zorbalek Technologies"), as ORG_ENDINGS does a body
COMPANY_ENDINGS = {
    "holdings",
    "technologies",
    "solutions",
    "systems",
    "ventures",
    "partners",
    "labs",
    "enterprises",
    "industries",
    "payments",
}


def _kind_word(word) -> bool:
    """A word that names what kind of company or body something is: "Bank", "Payments", "Authority", "Trust"."""
    low = word.lower()
    return low in ORG_ENDINGS or low in COMPANY_ENDINGS or re.fullmatch(_KIND_WORD_RE, low) is not None


# bank and fund words, which end a company's name as its kind ("Wren Bank", "Kestrel Savings", "Heron Trust")
_KIND_WORD_RE = r"bank|banque|banco|bancorp|bankhaus|sparkasse|savings|trust|fund|capital|credit|finance|financial"


def _lone_word(value, vocabulary=frozenset()) -> bool:
    """One capitalised ordinary word on its own that isn't also a first name: "Customer", "POLICY". A lower-case hit
    ("obi" in "per chat w/ obi") isn't one: a word a writer didn't capitalise and a layer still took for a name is
    more likely a name."""
    words = value.split()
    if len(words) != 1 or not words[0][:1].isupper():
        return False
    low = words[0].lower().strip(".,'’")
    return low not in name_words() and (_ordinary(low) or low in vocabulary)


_ROLE_WORDS = {
    "officer",
    "manager",
    "director",
    "head",
    "lead",
    "analyst",
    "mlro",
    "ceo",
    "cfo",
    "coo",
    "cto",
    "cco",
    "owner",
    "founder",
    "secretary",
    "chair",
    "chairman",
    "president",
    "partner",
    "staff",
    "management",
    "signatory",
    "administrator",
    "controller",
    "reporting",
    "nominated",
    "money",
    "laundering",
    "chief",
    "deputy",
    "senior",
}


# articles and determiners of other languages that start a sentence; never a name particle ("de", "la", "van", "das")
_ARTICLES = frozenset(
    "der die den dem des ein eine einer eines einen diese dieser dieses diesem diesen unser unsere ihre jede jeder "
    "les une ce cet cette ces notre nos votre chaque los las este esta estos estas nuestro nuestra cada il lo gli "
    "questo questa ogni het een dit deze onze elke os um uma".split()
)
# articles that are also given names ("Esta", "Elke", "Des", "Les", "Lo", "Uma", "Den"): never split off a name
_NAME_ARTICLES = frozenset("esta elke des les lo uma den".split())

# the days and months the date reader knows, written out; a day is never a first name, a month can be ("April")
_DAY_WORDS = frozenset("monday tuesday wednesday thursday friday saturday sunday".split())
_CALENDAR_WORDS = frozenset(
    "monday tuesday wednesday thursday friday saturday sunday january february march april may june july august "
    "september october november december".split()
)


_ROLE_SPLIT_RE = re.compile(r"\s*(?::|\s[-–—]\s)\s*")
_ROLES_RE = re.compile(rf"(?i)\b(?:{_ROLES})\b")


# a word that makes the side before a colon a label, so the name is after it
_LABEL_WORDS = frozenset(
    "name names contact contacts holder person persons signatory signatories representative attention attn customer "
    "client applicant member by from to cc for".split()
)


def _is_role(side):
    return bool(_ROLES_RE.search(side)) or any(w.lower().strip(".,") in _ROLE_WORDS for w in side.split())


def role_line_name(line):
    """The person in a role line: "director: Rowan Summers", "Rowan Summers: director", "UBO (25%): Rowan Summers",
    "Owner - Rowan Summers", "Rowan Summers (UBO, 30%)". A line without a role on one side is the name as written
    ("Rowan Summers"). The first of `role_line_names`."""
    return role_line_names(line)[0]


def role_line_names(line):
    """The people in a role line (`role_line_name`). With no role on either side of a colon, a label leads the name
    ("Name:", "Introducer:", "Account holder:"), a note follows it ("Okafor: approved", "Rowan Summers: 30%"), and
    both sides are listed when neither reads as one; both sides of a dash are listed."""
    parts = _ROLE_SPLIT_RE.split(line.strip(), maxsplit=1)
    if len(parts) != 2:
        # a role in brackets after the name ("Ama Owusu (UBO, 30%)")
        m = re.fullmatch(r"\s*([^()]+?)\s*\(([^)]*)\)\s*", line)
        return [" ".join(m.group(1).split()) if m and _is_role(m.group(2)) and not _is_role(m.group(1)) else line]
    left, right = (re.sub(r"\([^)]*\)|[\d%]+", " ", p).strip(" ,.") for p in parts)
    if left and right and _is_role(left) and not _is_role(right):
        return [" ".join(right.split())]
    if left and right and _is_role(right) and not _is_role(left):
        return [" ".join(left.split())]
    label, rest = (" ".join(p.split()) for p in parts)
    if not (label and rest) or (_is_role(left) and _is_role(right)):
        return [line]
    # with a dash, both sides ("Ama Owusu - Mensah", "Rowan Summers - Lagos")
    if ":" not in _ROLE_SPLIT_RE.search(line.strip()).group(0):
        return [label, rest]
    if any(w.lower().strip(".,") in _LABEL_WORDS for w in label.split()):
        return [rest]
    if not re.search(r"[A-Z]", right) and len(right.split()) <= 1:
        return [label]  # a note: "Okafor: approved", "Kemi: 30%"
    if not re.search(r"[A-Z]", right):
        return [label, rest]  # a name in lower case, or a note: "Introducer: rowan summers"
    if len(label.split()) == 1 and len(right.split()) >= 2:
        return [rest]  # "Introducer: Rowan Summers"
    if len(right.split()) == 1 and len(label.split()) >= 2:
        return [label]  # "Rowan Summers: Lagos"
    return [label, rest]


def kept_lead(value, keep=()):
    """The words a phrase starts with that are kept as they are ("Visa", "Stripe", a given provider), split from the
    rest: ("Visa", "Zed Quillfeather") for "Visa Zed Quillfeather", ("", phrase) when none lead."""
    words = value.split()
    low = [w.lower().strip(".,'’") for w in words]
    k = 0
    while k < len(words) - 1:
        # a body's acronym is part of the name ("PRA Okafor")
        if low[k] in _ACRONYM_BODIES:
            break
        # a day in front ("On Monday Ama Owusu", "On Monday Rowan-Hale"), and a month with a name of two words or
        # more after it ("In March Zed Quillfeather"): a month with one word after it may be a first name ("April
        # Rowan-Hale", "June Carter")
        if (low[k] in _DAY_WORDS and len(words) - k >= 2) or (low[k] in _CALENDAR_WORDS and len(words) - k > 2):
            k += 1
            continue
        # the longest kept phrase from here, a given provider of more than one word too ("Northwind Pay")
        j = next((j for j in range(len(words) - 1, k, -1) if " ".join(low[k:j]) in keep), k)
        if j == k:
            break
        k = j
    return " ".join(words[:k]), " ".join(words[k:])


def after_kept_lead(word, text, keep=(), vocabulary=None) -> bool:
    """True when `word` follows a kept word or given name in a capitalised run, alone ("Stripe Owusu", "Northwind Pay
    Owusu"), or a company the case doesn't give ("Northwind Pay Okafor"); in capitals too ("Stripe OKAFOR")."""
    for m in (*TITLE_SEQ_RE.finditer(text), *_CAPS_RUN_RE.finditer(text)):
        if word in m.group(0).split():
            # a run is two words or more, so the rest is one word only when a lead was split off
            if _after_company(kept_lead(m.group(0), keep)[1], vocabulary) == word:
                return True
    return False


def not_person(value, keep=()):
    """True for a phrase that names a team, a place or a kept company: "Payments Team", "Compliance",
    "United Kingdom", "Lagos State", "Amazon Web Services", "Visa Direct"."""
    words = [w.lower().strip(".,'’") for w in value.split()]
    if not words:
        return True
    if any(w in _ACRONYM_BODIES and not written_as_acronym(o) for w, o in zip(words, value.split(), strict=True)):
        return False  # "Pra", "Kemi Un": a body's acronym not written as one is a name
    low = " ".join(words)
    if low in COUNTRIES or low in CITIES or all(w in TEAM_WORDS for w in words):
        return True
    # a phrase led by an article or "our" whose other words are a role, a team or a body ("The BSA Officer", "Our
    # Compliance Team") isn't a person, wherever it turns up; "The Kemi Okafor case" still is
    if len(words) >= 2 and words[0] in ("the", "our", "your"):
        rest = words[1:]
        role = TEAM_WORDS | ORG_ENDINGS | PUBLIC_BODIES | _ROLE_WORDS
        if all(w in role for w in rest) or JOB_TITLE_RE.fullmatch(" ".join(rest)):
            return True
    if len(words) >= 2 and (
        words[-1] in ORG_ENDINGS
        or words[-1] in COMPANY_ENDINGS
        or (words[0] in keep and words[0] not in _ACRONYM_BODIES)
    ):
        return True
    # a public body, or a name made only of public bodies ("FinCEN", "HMT/OFSI"), whichever rule found it; a
    # "task force" or "police force" is one too, though "Force" alone is a surname ("Ashley Force")
    parts = [w for w in re.split(r"[\s/]+", low) if w]
    if low in PUBLIC_BODIES or (parts and all(w in PUBLIC_BODIES for w in parts)):
        return True
    if len(words) >= 2 and low.endswith(("task force", "police force")):
        return True
    return False


def _latin(ch):
    return unicodedata.name(ch, "").startswith("LATIN")


def plain_name(name) -> bool:
    """True when every word of a name is also an ordinary English word ("Will", "Grace Hope", "Or")."""
    parts = [p for p in re.split(r"[\s,]+", name) if p]
    return bool(parts) and all(p.lower().strip(".") in SHORT_WORDS or _ordinary(p) for p in parts)


# English words of one or two letters, which the common-words list leaves out: a person found as "Or" ("Dear Or")
# is hidden only as written or in capitals, so every "or" in the text stays
SHORT_WORDS = frozenset("a i am an as at be by do go he if in is it me my no of oh ok on or ox so to up us we".split())


# words that are never a person's whole name, even in the caller's list: short words, the start of a subject line
# ("Re:", "Fw:"), and company or team words. "Or" and "Oh" stay possible: they are names ("Dear Or").
_EMAIL_WORDS = {"re", "fw", "fwd", "cc", "bcc", "ps", "hi"}


def _never_a_lone_name(name) -> bool:
    low = name.strip(" .:").lower()
    if " " in low:
        return False
    return (
        (low in SHORT_WORDS and low not in {"or", "oh"})
        or low in _EMAIL_WORDS
        or low in GENERIC_COMPANY_WORDS
        or low in TEAM_WORDS
        or low in ORG_ENDINGS
        or low in COMMON_TITLE_WORDS
    )


def _ordinary(word) -> bool:
    low = word.lower().strip(".")
    return word[:1].isalpha() and _latin(word[0]) and (low in name_words() or known_word(low))


# words that follow a word opening a question or a sentence when that word is a verb ("Will you sign?", "Mark it")
_AFTER_A_VERB = r"you|we|i|it|they|he|she|this|that|there|be|not|me|us|them|the|a|an|your|our|each|all|every|any"
# modal verbs that open a question before a name ("Will Mark sign?", "May Grace join?")
_MODALS = {"will", "may", "can", "shall", "must", "should", "would", "could", "might", "did", "does"}
# a month that is also a listed first name ("May", "June") is the month after these words or before a number
_MONTH_NAMES = {"april", "may", "june", "july", "august", "march"}
_BEFORE_A_MONTH = (
    "in",
    "on",
    "by",
    "of",
    "since",
    "until",
    "till",
    "from",
    "during",
    "before",
    "after",
    "last",
    "next",
    "early",
    "late",
    "mid",
    "this",
    "end",
    "to",
)


# words before a noun in the languages the engine reads, never a first name of two letters ("La Politique")
_DETERMINERS = _ARTICLES | frozenset("the a an this that these those our your their its my la le el il un".split())


# acronyms of anti-money-laundering and data-protection laws and bodies in the languages the engine reads, which a
# policy title names ("Politique LCB", "Beleid WWFT", "Procedura PLD", "Richtlinie DSGVO")
_LAW_ACRONYMS = frozenset(
    "lcb lbc ft lcft lbcft wwft pld pbc pbcft cnil rgpd gdpr dsgvo gwg bafin cft ctf cdd edd pep peps sar str mlr "
    "amld".split()
)
# acronyms of banking, company forms, and company registers a title names ("Anlage IBAN", "Kbis SARL", "Uittreksel
# KVK"); some are surnames too ("Joao SA", "Kofi BIC"), so with the law acronyms they count only on a heading's line
_REGISTER_ACRONYMS = frozenset(
    "iban bic swift ubo sepa bacs chaps sarl sas srl spa sa sl gmbh ag bv nv llc ltd plc kvk cciaa".split()
)
# acronyms of everyday business ("New ATM rollout", "Top UK banks")
_BUSINESS_ACRONYMS = frozenset(
    "atm uk us usa eu uae un pdf faq ceo cfo coo cto cco mlro api url sms otp crm erp pos vat hr it id qr pin cvv sme "
    "ipo kpi sla".split()
)


# nouns a document's title starts with in the languages the engine reads ("Bilan SA", "Anlage IBAN", "Politique LCB")
_DOCUMENT_WORDS = frozenset(
    "annexe anlage bericht bilan contrato uittreksel visura kbis handbuch politique beleid richtlinie leitfaden "
    "manuale procedura procedure procédure statut statuts akte nachweis fiche liste projet rapport zahlung policy "
    "report manual guide extract certificate annex appendix schedule register form verordnung gesetz règlement "
    "reglement directive regulation loi ley wet besluit decreto reglamento".split()
)


# short words before an acronym that are never a first name ("Per FCA rules", "New ATM opened", "Our KYC file")
_BEFORE_ACRONYM = frozenset("per new via for from with under our top old all any each every non no".split())
# banks and payment companies a region or currency code follows ("Barclays UK", "Revolut EU", "Wise EUR")
_FINANCE_BRANDS = frozenset(
    "barclays hsbc lloyds natwest santander halifax nationwide monzo starling revolut wise n26 bunq klarna payoneer "
    "skrill neteller airwallex citi citibank jpmorgan chase ing abn rabobank bnp societe deutsche commerzbank "
    "unicredit intesa bbva caixabank".split()
)


# a region or country said after a company's name ("Barclays UK", "Revolut EU")
_REGION_CODES = frozenset("uk us eu eea emea apac gb".split())
# sanctions lists' acronyms, never a surname ("OFAC SDN", "SDGT designation")
_SANCTIONS_ACRONYMS = frozenset("sdn ssi sdgt fto ofsi".split())


@functools.cache
def _currency_codes():
    from redact.hide import _CODES, _CRYPTO_CODES  # hide reads this module, so not at the top

    return frozenset(c.lower() for c in _CODES + _CRYPTO_CODES)


def _known_acronym(word, keep, title=False, amount=False):
    """An acronym the caller keeps. Any other the engine knows, a public body's or a currency code too, only in a
    `title` ("Bilan SA", "New ATM rollout", "Rapport FCA annuel"), and a currency code before an `amount` ("Zahlung EUR
    500"): after a name, an acronym may be a surname ("Joao SA") or say nothing of the name before it ("Ama CEO",
    "Kemi BAFIN"), so it never makes that name safe."""
    low = word.lower()
    if low in keep and low not in DEFAULT_KEEP:
        return True
    if low in _currency_codes():
        return title or amount
    return title and (low in keep or low in _LAW_ACRONYMS | _REGISTER_ACRONYMS | _BUSINESS_ACRONYMS)


def _a_title(words, line, vocabulary):
    """Whether a run of `words` on its `line` is a document's title, a line with no full stop: the run alone on it, a
    heading's marks aside, each word in title case a document's noun ("Bilan SA", "## Politique LCB:"), or the run
    first, each word in title case an ordinary word, then words in lower case ("New ATM rollout", "Top UK
    merchants")."""
    titled = [w for w in words if not re.fullmatch(rf"[{_UP}\-]+", w)]
    head = line.strip(" \t:*#")
    if not titled or not head.startswith(" ".join(words)):
        return False
    if head == " ".join(words):
        return all(w.lower() in _DOCUMENT_WORDS for w in titled)
    return all(known_word(w, vocabulary) for w in titled) and bool(
        re.fullmatch(r"(?:[ \t]+[a-z]+)+", head[len(" ".join(words)) :])
    )


def _cased_regex(term, mid_sentence=False, verb_start=False, tok=None):
    """`term` as written or in capitals. `mid_sentence`: not where a sentence starts. `verb_start`: anywhere, except
    at a sentence start before a pronoun, a determiner, or "be"/"not", where it reads as a verb ("Will you sign?",
    "Mark the box"). A modal also reads as one before a capitalised word or a placeholder ("Will Mark sign?"), but
    not before an initial ("May B.") or the person's own placeholder `tok`."""
    variants = {term, term.upper(), term[:1].upper() + term[1:]}
    rx = "|".join(name_regex(v).pattern.replace("(?i)", "") for v in sorted(variants, key=len, reverse=True))
    start = r"(?:^|(?<=[.!?;:] )|(?<=[.!?;:]  )|(?<=\n))"
    if mid_sentence:
        # mid-sentence, or alone on its line (a heading, a cell, a signature): only a word opening a sentence of
        # other words ("Price list attached") stays
        alone = r"(?:^|(?<=\n)|(?<=\t))[ \t]*(?:" + rx + r")(?=[ \t]*(?:\n|\t|$))"
        rx = r"(?<!^)(?<![.!?;:] )(?<![.!?;:]  )(?<!\n)(?:" + rx + ")|" + alone
    elif verb_start:
        # a verb before a pronoun or determiner ("Will you", "Mark the box") or before another name ("Will Mark sign?")
        after = r"[ \t]+(?:(?:" + _AFTER_A_VERB + r")\b"
        if term.lower() in _MODALS:
            own = r"(?!" + re.escape(tok) + r")" if tok else ""
            after += r"|" + own + r"\[|[A-Z][^\W\d_]+(?![.\w])"
        after += ")"
        rx = r"(?!" + start + r"(?:" + rx + r")" + after + r")(?:" + rx + ")"
        if term.lower() in _MONTH_NAMES:
            before = "".join(rf"(?<!\b{w} )(?<!\b{w.capitalize()} )" for w in _BEFORE_A_MONTH)
            rx = before + r"(?:" + rx + r")(?![ \t]*\d)"
    return re.compile(rx, re.M if (mid_sentence or verb_start) else 0)


def name_regex(term):
    """The term with flexible spaces and hyphens. A Latin-script term needs a letter boundary on each side (so "Ana"
    isn't found inside "Banana", accented letters included); a term in a script written without spaces, such as
    Chinese, matches anywhere."""
    term = term.strip()
    parts = [re.escape(p) for p in re.split(r"[\s\-_]+", term) if p]
    # never across a tab: a tab is a cell edge, so "Kemi<tab>Okafor" keeps its two cells ("[PERSON-1]<tab>[PERSON-1]")
    body = r"(?:(?!\t)[\s\-_])?".join(parts)
    # a word starting in lower case straight after a letter and an apostrophe is the end of a contraction ("you're",
    # "don't"), never a name
    head = r"(?<![^\W\d_])(?!(?<=[^\W\d_]['’])(?-i:[a-z]))" if term and _latin(term[0]) else ""
    tail = r"(?![^\W\d_])" if term and _latin(term[-1]) else ""
    return re.compile(head + body + tail, re.I)


JOB_TITLE_RE = re.compile(
    r"(?i)(?:(?:senior|junior|lead|chief|deputy|assistant|group|global|regional|interim|acting)[ \t]+)*"
    r"(?:head[ \t]+of[ \t]+[a-z &]+|director(?:[ \t]+of[ \t]+[a-z &]+)?|[a-z &]*(?:manager|officer|analyst|"
    r"lead|specialist|partner|associate|consultant|engineer|advisor|adviser|controller)|mlro|ceo|cfo|coo|cto|cco|"
    r"founder|co-founder|managing[ \t]+director|vice[ \t]+president(?:[ \t]+of[ \t]+[a-z &]+)?|vp[ \t]+[a-z &]+)"
)


def _prose(line):
    """A line of body text rather than a signature: a sentence that starts with an article or pronoun, or one with
    six words or more that ends in a full stop."""
    s = line.strip()
    words = s.split()
    return bool(re.match(r"(?i)(the|a|an|we|i|our|this|please|thanks|thank)\b", s) and len(words) >= 3) or (
        len(words) >= 6 and s.endswith((".", "!", "?"))
    )


def strip_signatures(text, run):
    out, lines, i = [], text.splitlines(), 0
    while i < len(lines):
        out.append(lines[i])
        if SIGNOFF.match(lines[i]):
            j, dropped = i + 1, 0
            while (
                j < len(lines)
                and lines[j].strip()
                and dropped < 7
                and not HEADER_LINE.match(lines[j])
                and not QUOTE_INTRO.match(lines[j])
                and not _prose(lines[j])
            ):
                j += 1
                dropped += 1
            if dropped:
                out.append("[SIGNATURE REMOVED]")
                out += [ln for ln in lines[i + 1 : j] if JOB_TITLE_RE.fullmatch(ln.strip())]
                run.counts["signature_blocks"] += 1
            i = j
            continue
        i += 1
    return "\n".join(out)


def redact_headers(text, run):
    out = []
    for ln in text.splitlines():
        m = HEADER_LINE.match(ln)
        if m and m.group(1).lower() in {"from", "to", "cc", "bcc", "reply-to"}:
            addrs = EMAIL_RE.findall(m.group(2))
            toks = sorted({run.people[canon_addr(a)] for a in addrs if canon_addr(a) in run.people})
            toks += sorted({a for a in addrs if canon_addr(a) in run.keep})
            line = f"{m.group(1)}: " + (", ".join(toks) if toks else "[HEADER REDACTED]")
            out.append(line)
            run.counts["header_lines"] += 1
            run.trace.append(("header_lines", ln, line))
        else:
            out.append(ln)
    return "\n".join(out)


def sub_count(pattern, repl, text, run, label, flags=0):
    def fn(m):
        out = repl(m) if callable(repl) else repl
        if out != m.group(0):
            run.counts[label] += 1
            run.trace.append((label, m.group(0), out))
        return out

    return pattern.sub(fn, text)


DECIMAL_RE = re.compile(r"\d+\.\d+")


def _phone_token(m):
    """[PHONE] for a phone number. An opening bracket the number doesn't close, as in "Kemi (07700 900123)", is
    kept, so the text's own bracket isn't lost; one it closes, as in "(020) 7946 0123", is part of the number."""
    s = m.group(0)
    if not _phone_like(s):
        return s
    if _DATETIME_RE.fullmatch(s) and re.match(r":\d{2}", m.string[m.end() :]):
        return s  # a date and its hour, "2026-11-03 09:30:00", not a number
    return "([PHONE]" if s.startswith("(") and s.count("(") > s.count(")") else "[PHONE]"


_DATETIME_RE = re.compile(r"(?:\d{4}([\-.])\d{1,2}\1\d{1,2}|\d{1,2}([\-.])\d{1,2}\2\d{4})[ \t]+\d{1,2}")


def _phone_like(s):
    """Nine digits or more, and not a plain decimal such as 535.7142857142857 (a computed figure)."""
    return sum(c.isdigit() for c in s) >= 9 and not DECIMAL_RE.fullmatch(s)


DOB_HEADER_RE = re.compile(rf"(?i)^\s*(?:{_DOB_WORDS})[\s:.*]*(?:\([^)]*\)[\s:.*]*)?$")
# a whole cell that is a date: the forms a spreadsheet writes its date cells in (redact.files.date_text) and the
# forms people type. Eight digits count only here and after a cue, where the column or label says it's a date.
_ANY_DATE_RE = re.compile(
    rf"(?i)^\s*(?:\d{{4}}[/.\-]\d{{1,2}}[/.\-]\d{{1,2}}|\d{{1,2}}[/.\-]\d{{1,2}}[/.\-]\d{{2,4}}|"
    rf"\d{{1,2}}[ \t]\d{{1,2}}[ \t]\d{{4}}|{_EIGHT_DIGIT_DATE}|"
    rf"\d{{1,2}}(?:st|nd|rd|th)?[\s\-]+(?:of\s+)?{_MONTH}[\s\-]+\d{{4}}|"
    rf"{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}})\s*$"
)
# a field label that asks for a date of birth, as the cell before a spreadsheet's answer reads
DOB_LABEL_RE = re.compile(rf"(?i)\b(?:{_DOB_WORDS})[\s:.*\-]*(?:\([^)]*\)[\s:.*\-]*)?$")
_MONTH_NAMES = "january february march april may june july august september october november december".split()
_WEEKDAY_RE = re.compile(r"(?i)^\s*(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+")
_EXCEL_EPOCH = date(1899, 12, 30)


def _month(word):
    w = word.lower().rstrip(".")
    return next((k for k, name in enumerate(_MONTH_NAMES, 1) if len(w) >= 3 and name.startswith(w)), None)


def parse_date(text, serial=False):
    """The date a cell or phrase writes, in the forms `_ANY_DATE_RE` reads, or None. Day before month when both
    could be either. With `serial`, a whole number is an Excel date serial ("31120" is 14 March 1985). Only a date
    that exists counts: a year from 1900 to 2099, a month from 1 to 12, and a day in that month (29 February only in
    a leap year)."""
    when = _parse_date(text, serial)
    return when if when is not None and DATE_YEARS[0] <= when.year <= DATE_YEARS[1] else None


DATE_YEARS = (1900, 2099)


def _parse_date(text, serial):
    t = _WEEKDAY_RE.sub("", text.strip())
    t = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b|\bof\b|,", " ", t)
    parts = t.replace("/", " ").replace(".", " ").replace("-", " ").split()
    try:
        if serial and re.fullmatch(r"\d{1,7}", t) and 1 <= int(t) <= 2958465:
            return date.fromordinal(_EXCEL_EPOCH.toordinal() + int(t))
        if re.fullmatch(_EIGHT_DIGIT_DATE, t):
            y, m, d = (t[:4], t[4:6], t[6:]) if t[:2] in ("19", "20") else (t[4:], t[2:4], t[:2])
            return date(int(y), int(m), int(d))
        if len(parts) != 3:
            return None
        names = [_month(p) if not p.isdigit() else None for p in parts]
        if any(names):
            k = next(i for i, n in enumerate(names) if n)
            rest = [p for i, p in enumerate(parts) if i != k]
            day, year = (rest[0], rest[1]) if len(rest[1]) == 4 else (rest[1], rest[0])
            return date(int(year), names[k], int(day))
        a, b, c = (int(p) for p in parts)
        if len(parts[0]) == 4:
            return date(a, b, c)
        year = c + (1900 if c >= 30 else 2000) if c < 100 else c
        return date(year, b, a) if b <= 12 else date(year, a, b)
    except ValueError:
        return None


def date_spellings(d):
    """The ways a document writes one date: ISO, day first and month first with "/", "." or "-", eight digits, and
    with the month's name."""
    full, short = _MONTH_NAMES[d.month - 1].capitalize(), _MONTH_NAMES[d.month - 1][:3].capitalize()
    out = {d.isoformat(), f"{d.year}/{d.month:02d}/{d.day:02d}", f"{d.year}{d.month:02d}{d.day:02d}"}
    out.add(f"{d.day:02d}{d.month:02d}{d.year}")
    for day in {str(d.day), f"{d.day:02d}"}:
        for month in {str(d.month), f"{d.month:02d}"}:
            for sep in "/.-":
                out |= {f"{day}{sep}{month}{sep}{d.year}", f"{month}{sep}{day}{sep}{d.year}"}
            out.add(f"{day} {month} {d.year}")
        for name in (full, short, short + "."):
            out |= {f"{day} {name} {d.year}", f"{name} {day}, {d.year}", f"{name} {day} {d.year}"}
            out.add(f"{day}-{name}-{d.year}")
    th = f"{d.day}{'th' if 10 <= d.day % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(d.day % 10, 'th')}"
    out |= {f"{th} {full} {d.year}", f"{th} of {full} {d.year}", f"{full} {th}, {d.year}"}
    return out


_PERSON_CELL_RE = re.compile(r"\[(?:EMAIL|EXTERNAL|PERSON|PHONE)(?:-\d+)?\]|@")


def _cued_dob(m, run):
    """[DOB] after a date-of-birth cue. A date that exists is hidden wherever else the case writes it; a value after
    a cue that isn't one ("31/02/1985") is still [DOB] where it's written."""
    when = parse_date(m.group(2))
    if when is not None:
        run.dob_values.add(when)
    return f"{m.group(1)} [DOB]"


def _birth_year(cell):
    years = [int(y) for y in re.findall(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)", cell)]
    return bool(years) and 1900 <= years[0] <= date.today().year - 16


def _as_dob(cell):
    """A cell replaced as [DOB], with the spaces around it kept ("Arvelo, 14/03/1985," gives "Arvelo, [DOB],")."""
    m = re.match(r"(\s*).*?(\s*)$", cell, re.S)
    return f"{m.group(1)}[DOB]{m.group(2)}"


def dob_columns(text, run):
    """Dates under a date-of-birth column of comma- or tab-separated text ("id,name,dob"). With no header, a cell
    that is only a date with a birth year (16 or more years ago), in a row that also holds an email, a phone number
    or a person, is a date of birth too: '"Hassan, Layla",layla@x.example,+971 50 123 4567,1985-02-09'."""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        for d in (",", "\t", ";", "|"):
            cells = line.split(d)
            if len(cells) < 3 or any(DOB_HEADER_RE.match(c) for c in cells):
                continue
            person = any(_PERSON_CELL_RE.search(c) or _phone_like(c.strip()) for c in cells)
            dated = [k for k, c in enumerate(cells) if _ANY_DATE_RE.match(c) and parse_date(c) and _birth_year(c)]
            if person and dated:
                for k in dated:
                    cells[k] = _as_dob(cells[k])
                    run.counts["dob"] += 1
                lines[i] = d.join(cells)
                break
    text = "\n".join(lines)
    lines = text.split("\n")
    col, sep = None, None
    for i, line in enumerate(lines):
        for d in (",", "\t", ";", "|"):
            cells = line.split(d)
            if len(cells) < 2:
                continue
            hit = [k for k, c in enumerate(cells) if DOB_HEADER_RE.match(c)]
            if hit:
                col, sep = hit[0], d
                break
            if col is not None and d == sep and col < len(cells) and _ANY_DATE_RE.match(cells[col]):
                cells[col] = _as_dob(cells[col])
                run.counts["dob"] += 1
                lines[i] = d.join(cells)
                break
    return "\n".join(lines)


def _spelled_email(run):
    def repl(m):
        raw = m.group(0)
        if re.fullmatch(r"[^\s@]+@[^\s@]+", raw):  # a plain address: EMAIL_RE's
            return raw
        return "[EMAIL]"

    return repl


def redact_text(text, run):
    text = strip_signatures(text, run)
    run.harvest(text)
    text = redact_headers(text, run)
    # addresses, then URLs and domains
    text = sub_count(
        EMAIL_RE,
        lambda m: (
            m.group(0) if canon_addr(m.group(0)) in run.keep else run.people.get(canon_addr(m.group(0)), "[EMAIL]")
        ),
        text,
        run,
        "email",
    )
    text = sub_count(SPELLED_EMAIL_RE, _spelled_email(run), text, run, "email")
    text = sub_count(URL_RE, "[URL]", text, run, "url")
    text = sub_count(PATH_URL_RE, "[URL]", text, run, "url")
    # after the URL rules, so a handle in a link goes with the link
    text = sub_count(HANDLE_RE, "[HANDLE]", text, run, "handle")
    text = sub_count(
        DOMAIN_RE, lambda m: m.group(0) if readable_domain(m.group(0), run.keep) else "[DOMAIN]", text, run, "domain"
    )
    # identifiers
    text = sub_count(ENTITY_ID_RE, "[ID]", text, run, "id")
    text = sub_count(IBAN_RE, "[IBAN]", text, run, "iban")
    text = sub_count(IBAN_CUE_RE, lambda m: f"{m.group(1)}{m.group(2)}[IBAN]", text, run, "iban")
    text = sub_count(IBAN_ANY_RE, lambda m: "[IBAN]" if iban_ok(m.group(0)) else m.group(0), text, run, "iban")
    text = sub_count(PASSPORT_RE, lambda m: f"{m.group(1)}{m.group(2)}[PASSPORT]", text, run, "passport")
    text = sub_count(NATIONAL_ID_RE, lambda m: f"{m.group(1)}{m.group(2)}[ID]", text, run, "national_id")
    text = sub_count(NINO_RE, "[ID]", text, run, "national_id")
    text = sub_count(PAN_IN_RE, "[ID]", text, run, "national_id")
    text = sub_count(SSN_RE, "[ID]", text, run, "national_id")
    text = sub_count(SWIFT_RE, lambda m: f"{m.group(1)}{m.group(2)}[BIC]", text, run, "bic")
    text = sub_count(EIN_RE, "[EIN]", text, run, "ein")
    text = sub_count(DOB_RE, lambda m: _cued_dob(m, run), text, run, "dob")
    if run.dob_values:
        spellings = set()
        for value in run.dob_values:
            spellings |= date_spellings(value) if isinstance(value, date) else {value}
        either = "|".join(re.escape(v) for v in sorted(spellings, key=lambda v: (-len(v), v)))
        pattern = re.compile(rf"(?i)(?<![\w/.\-])(?:{either})(?![\w/\-]|\.\d)")
        text = sub_count(pattern, "[DOB]", text, run, "dob")
    text = dob_columns(text, run)
    text = sub_count(SORT_RE, "[SORTCODE]", text, run, "sort_code")
    text = sub_count(VAT_RE, "[VAT]", text, run, "vat")

    def card(m):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and luhn_ok(digits):
            run.counts["card"] += 1
            run.trace.append(("card", m.group(0), "[CARD]"))
            return "[CARD]"
        return m.group(0)

    text = CARD_RE.sub(card, text)

    def split_card(m):
        digits = re.sub(r"\D", "", m.group(0))
        if not re.search(r"[|\t\n]", m.group(0)) or not (13 <= len(digits) <= 19 and luhn_ok(digits)):
            return m.group(0)
        run.counts["card"] += 1
        run.trace.append(("card", m.group(0), "[CARD]"))
        return re.sub(r"\d+", "[CARD]", m.group(0))  # each group, so the table or the lines keep their shape

    text = SPLIT_CARD_RE.sub(split_card, text)
    text = sub_count(CASEREF_RE, lambda m: run.case_token(m.group(0)), text, run, "case_ref")
    text = sub_count(SPELLED_PHONE_RE, "[PHONE]", text, run, "phone")
    text = sub_count(PHONE_RE, _phone_token, text, run, "phone")
    text = sub_count(PHONE_CUE_RE, lambda m: m.group(0)[: m.start(1) - m.start(0)] + "[PHONE]", text, run, "phone")
    text = sub_count(
        LONGNUM_RE,
        lambda m: "[NUMBER]" if identifier_number(m.string, m.start(), m.end()) else m.group(0),
        text,
        run,
        "number",
    )
    text = sub_count(IP_RE, "[IP]", text, run, "ip")
    for addr in sorted(run.addresses, key=lambda a: (-len(a), a)):
        text = sub_count(re.compile(re.escape(addr)), "[ADDRESS]", text, run, "address")
        run.private_terms.add(addr)
    text = sub_count(POSTCODE_RE, "[ADDRESS]", text, run, "address")
    text = sub_count(STREET_RE, "[ADDRESS]", text, run, "address")
    text = sub_count(STREET_AFTER_RE, "[ADDRESS]", text, run, "address")
    # the postcode after a street address, as in "[ADDRESS], 80331 München": the city stays
    text = sub_count(re.compile(r"\[ADDRESS\],?[ \t]*\d{4,6}(?=[ \t]+[A-ZÀ-Þ])"), "[ADDRESS]", text, run, "address")
    if run.places:
        text = sub_count(
            CITY_RE, lambda m: m.group(0) if m.group(0).lower() in run.keep else "[LOCATION]", text, run, "location"
        )

    def cue(m):
        place = m.group(1)
        if place.lower() in COUNTRIES or place.lower() in run.keep or place.startswith("["):
            return m.group(0)
        return m.group(0)[: m.start(1) - m.start(0)] + "[LOCATION]"

    if run.places:
        text = sub_count(LOCATION_CUE_RE, cue, text, run, "location")
    # people and merchants, longest strings first so "Amara Okafor" goes before "Amara"
    replacements = []
    for tok, names in run.person_names.items():
        for n in names:
            parts = [p for p in re.split(r"[\s,]+", n) if p]
            # a name made only of ordinary words ("Will", "Grace Hope", "Mark Price") goes only as written or in
            # capitals; any other name goes in any case. A listed person's whole name goes in any case and either
            # order ("rowan summers", "summers, rowan", "will grant signed it"): its lone words still keep their
            # case, so "we will" stays
            whole = run.made_by.get(tok) == "listed" and len(parts) >= 2
            replacements.append((n, tok, plain_name(n) and not whole))
            if whole and len(parts) == 2:
                replacements.append((f"{parts[1]}, {parts[0]}", tok, False))
                # without the comma only when the name isn't ordinary words: "Hunter will sign" stays for Will Hunter
                if not plain_name(n):
                    replacements.append((f"{parts[1]} {parts[0]}", tok, False))
            if ascii_fold(n) != n:
                replacements.append((ascii_fold(n), tok, False))
            if len(parts) < 2:
                continue
            all_ordinary = plain_name(n)
            weak = n in run.weak_names
            listed = run.made_by.get(tok) == "listed"
            # each half of a double-barrelled part too ("Adeyemi" of "Ifeoma Adeyemi-Clarke")
            halves = [h for p in parts if "-" in p for h in p.split("-") if h]
            for part in parts + halves + [ascii_fold(p) for p in parts + halves if ascii_fold(p) != p]:
                low = part.lower().strip(".")
                title_word = low in COMMON_TITLE_WORDS and not (listed and low in _MONTH_NAMES)
                if len(low) < 3 or title_word or kept_word(part, run.keep) or low in CITIES or low in COUNTRIES:
                    continue
                # never alone: a company or team word ("Group", "Services", "Compliance"), or an ordinary word of a
                # name made only of ordinary words ("Due" of "Customer Due Diligence", "Price" of "Grace Price") unless
                # it's also a first name. The whole name is still hidden. A surname in a name with other parts
                # ("Berg" of "Pieter van der Berg") still goes alone.
                if low in GENERIC_COMPANY_WORDS or low in ORG_ENDINGS or low in TEAM_WORDS:
                    continue
                # a listed person's surname that is also a word ("Hunter" of "Will Hunter") still goes alone
                if all_ordinary and low not in name_words() and not listed:
                    continue
                # a phrase only the capitalised-phrase rule took for a person: its ordinary and app words stay
                if weak and low not in name_words() and (_ordinary(part) or low in run.vocabulary):
                    continue
                # a lone part that is also a first name ("Will", "Grace", "Mark") goes only as written or in
                # capitals, so "we will" stays; any other part ("Adeola", "kemi") goes in any case
                replacements.append((part, tok, "part" if _ordinary(part) else False))

    def lone(rx, term):
        # one word of a name in a double-barrelled one takes the whole of it ("Rowan-Hale"), so no half is left
        if re.search(r"[\s\-_]", term):
            return rx
        return re.compile(rf"(?:(?<![^\W\d_])[^\W\d_]+-)*(?:{rx.pattern})(?:-[^\W\d_]+(?![^\W\d_]))*", rx.flags)

    for term, tok, cased in sorted(set(replacements), key=lambda x: (-len(x[0]), x[0], x[1], str(x[2]))):
        if kept_word(term, run.keep) or len(term) < 2:
            continue
        if cased == "part":
            # a lone first name or surname that is also a word ("Rich", "Price") stays when it opens a sentence,
            # as in "Price list attached"; a listed person's goes there too ("Grace approved it")
            listed = run.made_by.get(tok) == "listed"
            rx = _cased_regex(term, mid_sentence=not listed, verb_start=listed, tok=tok)
            text = sub_count(lone(rx, term), tok, text, run, "person")
            if listed:
                run.listed_part_terms.add((term, tok))
            else:
                run.part_terms.add(term)
        else:
            rx = _cased_regex(term) if cased else name_regex(term)
            text = sub_count(lone(rx, term), tok, text, run, "person")
            (run.cased_terms if cased else run.private_terms).add(term)
    # Some forms only show once an earlier part is replaced ("Quokka & wren" becomes "[MERCHANT] & wren"), and the
    # read-back runs the same patterns on the output, so repeat until nothing new matches. A match straight after
    # a [MERCHANT] token joins that token rather than adding another. Once the patterns find nothing, a one-word
    # merchant the caller listed is hidden as written where they skip it (two letters, or a word they read as
    # ordinary), and the passes run again so a merchant word after it joins its token. Listed words go after the
    # first passes so they never split a longer merchant name ("Quokka Wren Payments" with "Wren" listed).
    listed_done = False
    for _ in range(MERCHANT_PASSES):
        spans = run.merchant_spans(text)
        if not spans:
            if listed_done:
                break
            listed_done = True
            for word in sorted(run.listed_words, key=lambda w: (-len(w), w)):
                text = sub_count(_cased_regex(word), "[MERCHANT]", text, run, "merchant")
                run.cased_terms.add(word)
            for word in sorted(run.listed_mid, key=lambda w: (-len(w), w)):
                text = sub_count(_cased_regex(word, mid_sentence=True), "[MERCHANT]", text, run, "merchant")
            continue
        out, last = [], 0
        for a, b in spans:
            between = text[last:a]
            # two parts of the merchant's name next to each other ("NORDVIK SPELAUTOMATFÖRENING", each found on
            # its own) are one name, so one token; not across a sentence's end ("Wrenly. Wrenly signed.")
            if last > 0 and re.fullmatch(r"(?:[ \t_&\-]|\.(?![ \t])){1,3}", between):
                between = ""
            out.append(between)
            if not (text[:a].endswith("[MERCHANT]") or (between == "" and last > 0)):
                out.append("[MERCHANT]")
                run.counts["merchant"] += 1
            run.trace.append(("merchant", text[a:b], "[MERCHANT]"))
            last = b
        out.append(text[last:])
        text = "".join(out)
    if not listed_done:
        for word in run.listed_words:
            run.cased_terms.add(word)  # the read-back still checks for it if the passes ran out first
    return _join_middle_names(text, run)


# one to three capitalised words between two copies of one person's token are that person's middle names
_MIDDLE_NAME_RE = re.compile(
    r"(\[(?:PERSON|EXTERNAL|CHECKOUT)-\d+\])[ \t]+((?:[A-Z][^\W\d_]*(?:[-'’][^\W\d_]+)*[ \t]+){1,3})\1"
)


_NOT_MIDDLE_NAMES = PUBLIC_BODIES | COUNTRIES | CITIES | _CALENDAR_WORDS | RISK_WORDS


def _join_middle_names(text, run):
    """ "Grace Kemi Okafor" with "Grace Okafor" known: "[PERSON-1] Kemi [PERSON-1]" becomes "[PERSON-1]"."""

    def join(m):
        words = m.group(2).split()
        # a kept name, a public body, a place, a day, or a risk rating between them stays ("Okafor FCA Okafor",
        # "OKAFOR Kenya OKAFOR")
        if any(w.lower() in run.keep or w.lower() in _NOT_MIDDLE_NAMES for w in words):
            return m.group(0)
        for w in words:
            run.private_terms.add(w)
            run.person_names.setdefault(m.group(1), set()).add(w)
        run.trace.append(("person", m.group(2).strip(), m.group(1)))
        return m.group(1)

    prev = None
    while prev != text:
        prev, text = text, _MIDDLE_NAME_RE.sub(join, text)
    return text


MERCHANT_PASSES = 6  # each pass can only reveal a form that touches a token made by the pass before


def title_case(word):
    """A word in title case, each part after a hyphen too: "Adeyemi-Clarke" of "ADEYEMI-CLARKE"."""
    return "-".join(p.capitalize() for p in word.split("-"))


_REGION_WORDS = frozenset(
    "europe africa asia americas america oceania benelux nordics nordic dach emea apac latam mena gcc cee iberia "
    "baltics balkans caribbean".split()
)
_COMPANY_WORDS = (GENERIC_COMPANY_WORDS | ORG_ENDINGS) - {"and", "of", "the", "eu", "uk", "us", "kingdom", "state"}


def _after_company(phrase, vocabulary=None):
    """A name after a company the case doesn't give, split off at the company's last word ("Kemi Okafor" of
    "Northwind Pay Kemi Okafor"), when two words or more are left or one in no word list ("Northwind Pay Okafor");
    the phrase otherwise ("Northwind Pay Checkout")."""
    words = phrase.split()
    for j in range(len(words) - 2, 0, -1):
        # a legal ending counts too ("Zorvane Ltd Kemi Okafor")
        if words[j].lower() in _COMPANY_WORDS or words[j].lower().strip(".") in LEGAL_ONLY:
            rest = words[j + 1 :]
            low = rest[0].lower()
            # a place or region after the company is part of its name ("Global Payments Europe")
            place = low in COUNTRIES or low in CITIES or low in _REGION_WORDS
            if len(rest) >= 2 or not (known_word(rest[0], vocabulary) or place):
                return " ".join(rest)
            return phrase
    return phrase


def _caps_line_names(text, run):
    """In a line all in capitals, where every word is capitalised, a word of 5 letters or more in no word list with the
    one or two words before it that could be a name: "ZED QUILLFEATHER" of "PAYMENT SENT VIA VISA ZED QUILLFEATHER
    TODAY". Pairs only, so a lone brand or code in a heading ("MASTERCARD SECURECODE") is left."""
    vocabulary = run.vocabulary or None
    kept = {w for phrase in run.keep for w in phrase.split()}

    def name_like(w):
        low = w.lower()
        return not (low in kept or low in SHORT_WORDS or low in COMMON_TITLE_WORDS or low in _CALENDAR_WORDS)

    out = []
    for line in text.split("\n"):
        if re.search(r"[a-z]", line) or not re.search(r"[A-Z]{2}", line):
            continue
        words = [m.group(0) for m in re.finditer(r"[A-Z][A-Z'’\-]+", line)]
        for i, w in enumerate(words):
            if len(w) < 5 or known_word(w, vocabulary) or not name_like(w):
                continue
            k = i
            while k > 0 and i - k < 2 and name_like(words[k - 1]) and f"{words[k - 1]} " in line:
                k -= 1
            if k < i:
                written = " ".join(words[k : i + 1])
                if written in line:
                    out.append((written, " ".join(title_case(x) for x in words[k : i + 1])))
    return out


# one word in title case right before a legal ending
_NAME_BEFORE_FORM_RE = re.compile(r"(?<![\w&'’-])([A-Z][a-z]+)[ \t]+(?:Ltd|LTD|LLC|Plc|PLC|GmbH|GMBH)(?![\w-])\.?")


# a person's neighbours that say the word next to them is a name, not part of a title: a kept or given name, an
# acronym, a title, a bank ("Stripe OKAFOR", "Ama CEO", "Ms OBI", "Chase OKOH"); a company form's is
# `_NAME_BEFORE_FORM_RE`
_STRONG_TAGS = frozenset({"kept", "acronym", "title", "bank"})


def _a_place(word):
    """A country written with a hyphen ("Bosnia-Herzegovina", "Guinea-Bissau")."""
    parts = word.split("-")
    return len(parts) > 1 and (
        all(p in COUNTRIES | CITIES for p in parts) or " and ".join(parts) in COUNTRIES or " ".join(parts) in COUNTRIES
    )


def _tag_run(words, run, amount=False, keep=None):
    """One tag for each word of a capitalised run, saying what it is: "kept" (a kept or given name, of any length),
    "bank" (a bank's or payment company's name), "place", "acronym" (one the engine knows, a currency, a region),
    "title" (Mr, Dr), "form" (Ltd, GmbH), "day" (a day or month), "ordinary" (a word in a word list, an article, a
    document noun), "short" (an ordinary word of 3 or 4 letters, which may be a first name: "Zed", "Ama"), "caps" (a
    word in capitals in no word list: a surname or a code), "code" (a country's code in capitals: "UK", "UAE"), or
    "name" (a word in title case in no word list), "risk" (a country risk rating: High, Prohibited), or "iso" (another
    country's ISO code in capitals: "KEN", "HKG")."""
    vocabulary = run.vocabulary or None
    keep = run.keep if keep is None else keep
    low = [w.lower().strip(".,'’") for w in words]
    tags = [""] * len(words)
    i = 0
    while i < len(words):
        # the longest kept phrase from here, never a word of a listed person's name alone ("Owusu" of "Kemi Owusu")
        j = next(
            (
                j
                for j in range(len(words), i, -1)
                if " ".join(low[i:j]) in keep and not (j - i == 1 and run.name_part(low[i]))
            ),
            i,
        )
        if j > i:
            tags[i:j] = ["kept"] * (j - i)
        # a given company's first word is a surname after a first name ("Kemi Owusu" with Owusu Payments Ltd given)
        elif run.name_part(low[i]) and not (i and tags[i - 1] == "" and not known_word(words[i - 1], vocabulary)):
            tags[i] = "kept"
        i = max(j, i + 1)
    for i, (w, lw) in enumerate(zip(words, low, strict=True)):
        if tags[i]:
            continue
        upper = bool(re.fullmatch(rf"[{_UP}\-]+", w))
        if lw in _FINANCE_BRANDS:
            tags[i] = "bank"
        elif upper and len(lw) <= 3 and lw in COUNTRIES:
            tags[i] = "code"
        elif lw in COUNTRIES or lw in CITIES or _a_place(lw):
            tags[i] = "place"
        elif all(p in RISK_WORDS for p in lw.split("-")):
            tags[i] = "risk"
        # a form of two letters in capitals reads as a surname after a first name ("Joao SA"), as an acronym does
        elif lw in LEGAL_ONLY and not (upper and len(lw) <= 2):
            tags[i] = "form"
        elif upper and (_known_acronym(w, run.keep, True, amount) or lw in _REGION_CODES | _SANCTIONS_ACRONYMS):
            tags[i] = "acronym"
        elif upper and len(lw) in (2, 3) and lw in ISO_CODES:
            tags[i] = "iso"
        elif w in TITLES:
            tags[i] = "title"
        elif lw in _CALENDAR_WORDS:
            tags[i] = "day"
        elif lw in _DOCUMENT_WORDS | _BEFORE_ACRONYM | COMMON_TITLE_WORDS | SUSPECT_IGNORE | _DETERMINERS:
            tags[i] = "ordinary"
        elif upper:
            # a short word in capitals may be a surname even when it's a word ("OBI"); a longer one in a word list
            # isn't ("VAT RETURN")
            tags[i] = "caps" if len(lw) <= 4 or not known_word(w, vocabulary) else "ordinary"
        elif not known_word(w, vocabulary):
            tags[i] = "name"
        else:
            tags[i] = "short" if len(lw) in (3, 4) else "ordinary"
    return tags


def _judge_run(words, line, run, amount=False, keep=None, inside=()):
    """The (start, end) word spans of a capitalised run on its `line` that are a person: a stretch of "name", "short",
    and "caps" words (`_tag_run`) with a word in capitals of 5 letters or more ("Zed QUILLFEATHER"), a word in title
    case and one in capitals ("Kemi OBI"), two words or more with one in no word list ("the FCA Zed Quillfeather"), or
    one word next to a kept name, an acronym, a title, or a company form ("Stripe OKAFOR", "Ama CEO", "PEP OKOH").
    A bank's name next to a person goes with them unless a region or currency follows it ("Chase OKOH"). A title
    ("Politique KYC", "New ATM rollout", "Revolut EU replied") gives none, except a word in capitals of 5 letters or
    more in no word list ("Politique ANTIBLANCHIMENT")."""
    tags = _tag_run(words, run, amount, keep)
    # known words before a kept phrase the line holds whole are ordinary ("Ask IT service portal", "Log HR system")
    first = next((k for k, x in enumerate(inside) if x), 0)
    if first and all(t in ("short", "ordinary") for t in tags[:first]):
        tags[:first] = ["ordinary"] * first
    # a country's code, or a bank's name in capitals, is a surname after a first name ("Ama UAE", "Kemi WISE"); a
    # code is a place anywhere else ("Stripe UK")
    # a country that is also a given name is the country before its own code ("Jordan JOR High")
    for k in range(1, len(tags)):
        if tags[k] == "iso" and _CODE_COUNTRY.get(words[k].lower()) == words[k - 1].lower():
            tags[k - 1] = "place"
    tags = [
        "caps"
        if (t in ("code", "iso") or t == "bank" and words[k].isupper()) and k and tags[k - 1] in ("name", "short")
        else "place"
        if t == "code"
        else t
        for k, t in enumerate(tags)
    ]
    # an ISO code is a place next to a place, a risk rating, or another code ("Kenya KEN High", "MNP High"), and is
    # judged as a name anywhere else
    for _ in range(2):
        tags = [
            "place"
            if t == "iso" and any(tags[n] in ("place", "risk", "iso") for n in (k - 1, k + 1) if 0 <= n < len(tags))
            else t
            for k, t in enumerate(tags)
        ]
    tags = ["caps" if t == "iso" else t for t in tags]
    vocabulary = run.vocabulary or None
    titled_tags = [t for w, t in zip(words, tags, strict=True) if not re.fullmatch(rf"[{_UP}\-]+", w)]
    nameish = {"name", "short", "caps"}
    banks_ok = all(t != "bank" or (k + 1 < len(tags) and tags[k + 1] == "acronym") for k, t in enumerate(tags))
    title = _a_title(words, line, vocabulary) or (
        bool(titled_tags) and all(t in ("ordinary", "place", "bank", "risk") for t in titled_tags) and banks_ok
    )
    # a currency before an amount says nothing of the word before it ("Paid SAR 500")
    strong = [
        t in _STRONG_TAGS and not (amount and w.lower() in _currency_codes()) for w, t in zip(words, tags, strict=True)
    ]

    def goes_with(k):
        """An acronym the engine knows, kept or not, goes with the person next to it; a kept company doesn't."""
        low = words[k].lower()
        return tags[k] == "acronym" or (
            tags[k] == "kept" and words[k].isupper() and (_known_acronym(words[k], (), True) or low in _ACRONYM_BODIES)
        )

    out = []
    i = 0
    while i < len(words):
        if tags[i] not in nameish:
            i += 1
            continue
        j = i
        while j < len(words) and tags[j] in nameish:
            j += 1
        seg = list(zip(words[i:j], tags[i:j], strict=True))
        long_caps = any(t == "caps" and any(len(p) >= 5 for p in w.split("-")) for w, t in seg)
        titled = any(t in ("name", "short") for _, t in seg)
        caps = any(t == "caps" for _, t in seg)
        near = any(strong[k] for k in (i - 1, j) if 0 <= k < len(tags))
        person = (
            long_caps
            or (not title and titled and caps)
            or (not title and j - i >= 2 and any(t == "name" for _, t in seg))
            or (not title and j - i == 1 and near)
        )
        if person and 1 <= j - i <= 4:
            a, b = i, j
            # an acronym next to a person goes with them, one kept as written too ("Ama CEO", "PEP OKOH", "Kemi
            # SWIFT", "PRA OKAFOR")
            while a and goes_with(a - 1):
                a -= 1
            while b < len(tags) and goes_with(b):
                b += 1
            # a bank's name next to a person is a first name with them ("Chase OKOH", "Chase CEO")
            if a and tags[a - 1] == "bank":
                a -= 1
            out.append((a, b))
        i = j
    # a bank's name before an acronym that isn't a region or currency is a first name ("Chase CEO approved it.")
    for k, t in enumerate(tags):
        if (
            t == "bank"
            and k + 1 < len(tags)
            and tags[k + 1] == "acronym"
            and words[k + 1].lower() not in _REGION_CODES | _currency_codes()
            and not any(a <= k < b for a, b in out)
        ):
            out.append((k, k + 2))
    return out


_EN_DETERMINERS = frozenset("the a an this that these those our your their its my".split())


def _peel(value, run, written=None, keep=None):
    """The (start, end) word indices of what's left of a capitalised run once the parts known not to be a name come
    off its ends, to be judged as a name alone. From the front: an ordinary word before a day or month at a sentence's
    start ("Since January Ama Owusu"), an article ("Diese Richtlinie", "The Okafor file"), a place before one word
    ("Hong Kong Okafor"), ordinary words before a kept name ("Ask Google Drive Zed Quillfeather"), kept or given names
    of any length ("Visa", "Salesforce Service Console"), and a company the case doesn't give ("Northwind Pay Okafor").
    From the back: kept or given names in title case ("Zed Quillfeather Visa"), and a country risk rating ("Ama Owusu
    High"). `keep` is the run's own keep list when given (`_kept_here`)."""
    vocabulary = run.vocabulary or None
    keep = run.keep if keep is None else keep
    run_words = value.split()
    if len(run_words) >= 4 and run_words[1].lower() in _CALENDAR_WORDS and known_word(run_words[0], vocabulary):
        run_words = run_words[1:]
    # one that is also a given name stays ("Esta Quillfeather")
    if run_words[0].lower() in _ARTICLES - _NAME_ARTICLES:
        run_words = run_words[1:]
    # an English determiner, a place, or both before one word ("The Okafor file", "The Hong Kong Okafor team"); a
    # longer rest may be a body's or a role's name ("Malta Gaming Board", "the Compliance Officer")
    rest = run_words[1:] if run_words[0].lower() in _EN_DETERMINERS else run_words
    if len(rest) > 1 and " ".join(rest[:-1]).lower() in COUNTRIES | CITIES:
        rest = rest[-1:]
    if len(rest) == 1 < len(run_words):
        run_words = rest
    lead_at = next(
        (
            i
            for i in range(1, len(run_words) - 1)
            if kept_lead(" ".join(run_words[i:]), keep)[0] and all(known_word(w, vocabulary) for w in run_words[:i])
        ),
        0,
    )
    words = _after_company(kept_lead(" ".join(run_words[lead_at:]), keep)[1], vocabulary).split()
    start = len(value.split()) - len(words)
    # from the back, a kept or given name in title case, with any company words after it ("Zed Quillfeather Visa",
    # "Ifeoma Adeyemi Stripe Payments"), never one in capitals (an acronym after a name: "Kemi SWIFT") or a word of a
    # listed person's name ("Kemi Owusu" with Owusu Payments Ltd given)
    as_written = (written or value).split()[-len(value.split()) :][start:]
    end = len(words)
    while end >= 2:
        low = [w.lower().strip(".,'’") for w in words[:end]]
        # a country risk rating after a name ("Ama Owusu High")
        if low[-1] in RISK_WORDS:
            end -= 1
            continue
        tail = end
        while tail > 1 and low[tail - 1] in GENERIC_COMPANY_WORDS:
            tail -= 1
        k = next(
            (
                k
                for k in range(1, tail)
                if " ".join(low[k:tail]) in keep
                and not any(w.isupper() for w in as_written[k:tail])
                and not any(run.name_part(w) for w in low[k:tail])
            ),
            0,
        )
        if not k:
            break
        end = k
    return start, start + end


def _kept_phrases_re(phrases) -> re.Pattern | None:
    """Kept phrases of more than one word, as a text writes them whole: words apart by spaces or tabs, a slash read as
    a space too ("Prism/Fraud Detection", "Salesforce report: PO Cases with milestones missed")."""
    parts = [
        r"[ \t]+".join(re.escape(w).replace("/", "[/ ]") for w in p.split())
        for p in sorted(phrases, key=len, reverse=True)
    ]
    return re.compile(r"(?<![\w])(?:" + "|".join(parts) + r")(?![\w])", re.IGNORECASE) if parts else None


@functools.cache
def _kept_phrases_cached(phrases: frozenset[str]):
    return _kept_phrases_re(phrases)


def _kept_spans(text, run):
    """Where `text` holds a kept phrase of more than one word, as (start, end) offsets."""
    rx = _kept_phrases_cached(frozenset(p for p in run.keep if re.search(r"[\s/]", p)))
    return [(m.start(), m.end()) for m in rx.finditer(text)] if rx else []


def _kept_here(start, written, spans, keep):
    """For a run `written` at offset `start`: `keep` with each stretch of its words that lies in a kept phrase the text
    holds whole added as one phrase, and a flag for each word saying whether it lies in one."""
    inside = [
        any(a <= start + m.start() and start + m.end() <= b for a, b in spans) for m in re.finditer(r"\S+", written)
    ]
    if not any(inside):
        return keep, inside
    stretches, cur = set(), []
    for w, x in zip([*written.split(), ""], [*inside, False], strict=True):
        if x:
            cur.append(w.lower().strip(".,'’"))
        elif cur:
            stretches.add(" ".join(cur))
            cur = []
    return keep | stretches, inside


def _without_places(text):
    """`text` with each place's name of two words or more blanked out, so no path reads its words as a name ("Antigua &
    Barbuda ATG High", "sent to Hong Kong today"). A place next to a capitalised word stays, unless that word is an
    ISO code, a risk rating, or an article before it: "Paid Hong Kong Zed Quillfeather" is read as written, so no
    name loses the words around it."""

    def blank(m):
        before = re.search(r"([^\s]+)[ \t]*$", text[max(0, m.start() - 40) : m.start()].rsplit("\n", 1)[-1])
        after = re.match(r"[ \t]*([^\s]+)", text[m.end() : m.end() + 40].split("\n", 1)[0])
        for side, word in (("before", before), ("after", after)):
            w = word.group(1).strip(".,;:()'’\"") if word else ""
            if not w[:1].isupper():
                continue
            low = w.lower()
            if low in RISK_WORDS or (w.isupper() and low in ISO_CODES) or (side == "before" and low in _ARTICLES):
                continue
            return m.group(0)
        return " " * len(m.group(0))

    return _place_names_re().sub(blank, text)


def residual_candidates(text, run, judged=None):
    """Title-case phrases that no layer explained and the keep list does not cover. The ones `_judge_run` found a
    person are added to the set `judged` when one is given, to be registered as they are."""
    found = Counter()
    clean = _without_places(TOKEN_RE.sub(" ", text))
    # kept phrases the text holds whole, whose words no run alone shows as kept ("IT service portal Zed Quillfeather")
    spans = _kept_spans(clean, run)
    # a name in capitals in a line that isn't all capitals ("ZED QUILLFEATHER paid.") is read as title case; a
    # heading or a document in capitals is left
    # with a double-barrelled part after it when a day, a month, or a kept word leads ("Monday Rowan-Hale"); a place's
    # name has hyphens too ("North Rhine-Westphalia")
    runs = []
    kept_words = {w for phrase in run.keep for w in phrase.split()}
    for m in TITLE_SEQ_RE.finditer(clean):
        first = m.group(0).split()[0].lower()
        barrel = _BARREL_AFTER_RE.match(clean, m.end()) if first in _CALENDAR_WORDS or first in kept_words else None
        whole = m.group(0) + (barrel.group(0) if barrel else "")
        runs.append((whole, whole, m.start()))
    for m in _SHORT_FIRST_RE.finditer(clean):
        # not a short word ("It", "No") other than an interjection ("Ok Quillfeather signed it."), a title ("Mr"), or a
        # determiner ("La Politique"), with a surname of 4 letters or more in no word list ("Okoh", "Rowan-Hale"), or
        # one in capitals of 3 or more that isn't an acronym the engine knows ("Jo OKOH", "Bo EZE"); a place or a day
        # after one stays ("Ok Lagos", "Oh Monday")
        first, last = m.group(1), m.group(2)
        if (
            first.lower() not in (SHORT_WORDS - _INTERJECTIONS) | (_DETERMINERS - _NAME_ARTICLES)
            and first not in TITLES
            and (
                not _known_acronym(last, run.keep)
                if last.isupper()
                else len(last) >= 4 and not known_word(last, run.vocabulary or None)
            )
            and last.lower() not in CITIES | _CALENDAR_WORDS
        ):
            runs.append((m.group(0), m.group(0), m.start()))
    # line edges found once, so a long text without line breaks isn't read again for each run
    breaks = [i for i, ch in enumerate(clean) if ch == "\n"]
    for m in _CAPS_RUN_RE.finditer(clean):
        words = m.group(0).split()
        keep_here, inside = _kept_here(m.start(), m.group(0), spans, run.keep)
        if not any(re.fullmatch(rf"[{_UP}\-]+", w) for w in words):
            continue  # all in title case: TITLE_SEQ_RE's
        k = bisect.bisect_left(breaks, m.start())
        line = clean[breaks[k - 1] + 1 if k else 0 : breaks[k] if k < len(breaks) else len(clean)]
        # a common word in title case in front isn't part of a name ("The PRA OKAFOR file"), and neither is a
        # body's acronym before a name in title case or of two words ("the FCA Zed Quillfeather", "Per HMRC KEMI
        # OKAFOR"); one word in capitals after it is a name with it ("PRA OKAFOR"), and a kept word in front is split
        # off later (`kept_lead`)
        lead = 0
        while (
            lead < len(words) - 1
            and not re.fullmatch(rf"[{_UP}\-]+", words[lead])
            and (words[lead].lower() in COMMON_TITLE_WORDS or words[lead].lower() in SHORT_WORDS)
        ):
            lead += 1
        cut = max(
            [
                lead,
                *(
                    i + 1
                    for i in range(len(words) - 1)
                    if re.fullmatch(r"[A-Z]{2,}", words[i])
                    and words[i].lower() in _ACRONYM_BODIES
                    and (not re.fullmatch(rf"[{_UP}\-]+", words[i + 1]) or len(words) - i > 2)
                ),
            ]
        )
        words = words[cut:]
        if len(words) < 2 or not any(re.fullmatch(rf"[{_UP}\-]+", w) for w in words):
            continue  # what's left is all in title case: TITLE_SEQ_RE's

        amount = bool(re.match(r"[ \t]*\d", clean[m.end() :]))
        if 2 <= len(words) <= 4 and re.search(r"[a-z]", line):
            for a, b in _judge_run(words, line, run, amount, keep_here, inside[cut:]):
                span = " ".join(words[a:b])
                found[span] += 1
                if judged is not None:
                    judged.add(span)
    runs += [(w, v, None) for w, v in _caps_line_names(clean, run)]
    for m in _CAPS_BARREL_RE.finditer(clean):
        parts = m.group(0).split("-")
        # each part in no word list, one of 5 letters or more, so codes ("KYC-AML") stay
        if all(len(p) >= 3 and not known_word(p, run.vocabulary or None) for p in parts) and max(map(len, parts)) >= 5:
            runs.append((m.group(0), title_case(m.group(0)), m.start()))
    for written, value, at in runs:
        # a name the case gives or keeps, written whole, stays ("Tessaly Ravenhurst Group" of `providers=`)
        if " ".join(value.lower().split()) in run.keep:
            continue
        keep_here = _kept_here(at, written, spans, run.keep)[0] if at is not None else run.keep
        start, end = _peel(value, run, written, keep_here)
        phrase = " ".join(value.split()[start:end])
        words = [w.lower() for w in phrase.split()]
        # one word after a kept lead is a surname ("Stripe Owusu", "Stripe OKAFOR") unless it's an ordinary word, a
        # kept company's product ("Visa Direct", "Okta Verify"), or an acronym the engine knows ("Visa CEO", "Visa EUR")
        if (
            len(words) < len(value.split())
            and len(words) < 2
            and (not words or known_word(words[0], run.vocabulary or None) or _known_acronym(words[0], run.keep, True))
        ):
            continue
        if phrase.lower() in CITIES or phrase.lower() in COUNTRIES:
            continue  # a place, left readable on purpose (Run.places)
        # a month with a name is part of it, first or middle ("April Rowan-Hale", "Zed April Quillfeather"), not a
        # common word
        common = [w for w in words if not (len(words) >= 2 and w in _CALENDAR_WORDS)]
        if phrase.lower() in keep_here or any(w in COMMON_TITLE_WORDS or w in SUSPECT_IGNORE for w in common):
            continue
        if all(w in keep_here for w in words):
            continue
        # counted by its words in the text: a run in capitals is written with any words before the part read
        written_words = written.split()
        back = len(value.split()) - end
        span = " ".join(written_words[len(written_words) - back - len(words) : len(written_words) - back])
        found[span] += 1
        # one word in no word list left once known parts came off is a name on its own ("The Hong Kong Okafor team",
        # "Stripe Owusu"); a noun after another language's article isn't one ("Die Akte", "Cette Politique").
        lead = value.split()[0].lower()
        if judged is not None and len(words) == 1 < len(value.split()) and lead not in _ARTICLES - _NAME_ARTICLES:
            judged.add(span)
    # one word before a legal ending is a first name with it, at a line's start too ("Signed: Kemi LTD", "Kofi PLC
    # approved it."), when it's in no word list or of 3 letters ("Zed Ltd"); a kept word, a bank, a place, or a longer
    # ordinary word stays ("Stripe Ltd", "Barclays PLC", "Acme Ltd"), and so does a document's name ("Akte GmbH")
    for m in _NAME_BEFORE_FORM_RE.finditer(clean):
        word = m.group(1)
        low = word.lower()
        # the last word of a longer company name stays ("Zorvane Quillo Ltd", "Wren & Quillo GmbH")
        prev = re.search(r"([^\W\d_][\w'’-]*|&)[ \t]+$", clean[max(0, m.start() - 40) : m.start()])
        before = prev.group(1) if prev else ""
        if before == "&" or before[:1].isupper() and not known_word(before, run.vocabulary or None):
            continue
        if not (
            (len(word) > 3 and known_word(word, run.vocabulary or None))
            or low in _FINANCE_BRANDS | _DOCUMENT_WORDS | CITIES | COUNTRIES | _REGION_WORDS | COMMON_TITLE_WORDS
            or low in SUSPECT_IGNORE
            or run.third_party(low)
            or word in TITLES
        ):
            found[m.group(0)] += 1
    # a single capitalised word in the middle of a sentence may be a first name or a nickname
    kept_words = {w for phrase in run.keep for w in phrase.split()}
    for m in SINGLE_CAP_RE.finditer(clean):
        # the character before it past spaces and tabs, found without copying the text before it
        j = m.start()
        while j and clean[j - 1] in " \t":
            j -= 1
        word = m.group(0)
        if (
            not j
            or clean[j - 1] in ".!?:\n\"'(#*•"
            or word.lower() in CITIES
            or word.lower() in COUNTRIES
            or word.lower() in RISK_WORDS
            or word.lower() in COMMON_TITLE_WORDS
            or word.lower() in SUSPECT_IGNORE
            or word.lower() in kept_words
            or ascii_fold(word).lower() in kept_words
            or word in TITLES
        ):
            continue
        after = clean[m.end() : m.end() + 2].lstrip(" \t")[:1]
        if after in (":", "(") or any(word in phrase.split() for phrase in found):
            continue
        spans = [r for r in CAP_RUN_RE.finditer(clean[max(0, m.start() - 60) : m.end() + 60])]
        around = next((r.group(0) for r in spans if word in r.group(0).split()), word)
        if around.lower() in CITIES or any(
            w.lower() in COMMON_TITLE_WORDS or w.lower() in kept_words for w in around.split()
        ):
            continue
        found[word] += 1
    return found


def read_back(text, run):
    """Return the kinds of identifier still present (counts only)."""
    problems = Counter()
    for pat, label in (
        (EMAIL_RE, "email"),
        (URL_RE, "url"),
        (IBAN_RE, "iban"),
        (EIN_RE, "ein"),
        (SORT_RE, "sort_code"),
        (VAT_RE, "vat"),
        (IP_RE, "ip"),
        (POSTCODE_RE, "address"),
        (STREET_AFTER_RE, "address"),
        (NINO_RE, "national_id"),
        (PAN_IN_RE, "national_id"),
        (SSN_RE, "national_id"),
    ):
        found = [f for f in pat.findall(text) if not (label == "email" and canon_addr(f) in run.keep)]
        if pat.search(text) and found:
            problems[label] += len(found)
    for m in CITY_RE.finditer(text) if run.places else ():
        if m.group(0).lower() not in run.keep:
            problems["location"] += 1
    problems["number"] += sum(1 for m in LONGNUM_RE.finditer(text) if identifier_number(text, m.start(), m.end()))
    if not problems["number"]:
        del problems["number"]
    for m in DOMAIN_RE.finditer(text):
        if not readable_domain(m.group(0), run.keep):
            problems["domain"] += 1
    for m in CARD_RE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and luhn_ok(digits):
            problems["card"] += 1
    for m in SPLIT_CARD_RE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if re.search(r"[|\t\n]", m.group(0)) and 13 <= len(digits) <= 19 and luhn_ok(digits):
            problems["card"] += 1
    problems["iban"] += sum(1 for m in IBAN_ANY_RE.finditer(text) if iban_ok(m.group(0)))
    problems["dob"] += len(DOB_RE.findall(text))
    problems["passport"] += len(PASSPORT_RE.findall(text))
    problems["email"] += sum(1 for m in SPELLED_EMAIL_RE.finditer(text) if _spelled_email(run)(m) != m.group(0))
    for k in ("iban", "dob", "passport", "email"):
        if not problems[k]:
            del problems[k]
    problems["merchant_name"] += len(run.merchant_spans(text))
    if not problems["merchant_name"]:
        del problems["merchant_name"]
    for term in run.private_terms:
        if len(term) >= 3 and not kept_word(term, run.keep) and name_regex(term).search(text):
            problems["known_name_or_address"] += 1
    for term in run.cased_terms:
        if not kept_word(term, run.keep) and _cased_regex(term).search(text):
            problems["known_name_or_address"] += 1
    for term in run.part_terms:
        if not kept_word(term, run.keep) and _cased_regex(term, mid_sentence=True).search(text):
            problems["known_name_or_address"] += 1
    for term, tok in run.listed_part_terms:
        if not kept_word(term, run.keep) and _cased_regex(term, verb_start=True, tok=tok).search(text):
            problems["known_name_or_address"] += 1
    return problems


@dataclass
class Result:
    output: str
    counts: dict[str, int]
    replaced: list[dict[str, str]]
    candidates: list[dict[str, object]]
    problems: dict[str, int]
    people: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def safe(self) -> bool:
        """True only when the read-back found nothing it knows about and no unexplained name-like phrase is left."""
        return not self.problems and not self.candidates


LEGAL_ONLY = {"inc", "ltd", "llc", "plc", "limited", "co", "corp", "corporation", "gmbh", "sa", "ag", "bv", "nv", "llp"}


def names_from_lines(lines: str) -> list[str]:
    """Entries separated by new lines or commas. A lone legal ending left by "Acme, Inc." is dropped."""
    out = []
    for line in lines.splitlines():
        if line.lstrip().startswith("#"):
            continue
        # a comma inside brackets stays ("Ama Owusu (UBO, 30%)")
        for part in re.split(r",(?![^(]*\))", line):
            part = part.strip()
            if part and part.strip(" .").lower() not in LEGAL_ONLY:
                out.append(part)
    return out


def redact_pasted(text: str, names: str = "", keep: str = "", index=None, places: bool = False) -> Result:
    """Redact one pasted email or thread the way the command-line tool does for a .txt file.

    `names`: one per line; a plain line is a person and `merchant: Name` is a company.
    `keep`: phrases to leave alone."""
    text = normalise(text)
    run = Run(names_from_lines(names), names_from_lines(keep), index, places=places)
    for n in run.pending_people:
        run.person("name:" + n.lower(), [n], explicit=True)
    run.harvest(text)
    output = redact_text(text, run)
    problems = read_back(output, run)
    candidates = residual_candidates(output, run)
    replaced = [{"category": c, "original": o, "token": t} for c, o, t in run.trace]
    counts = {k: v for k, v in run.counts.items() if v}
    return Result(
        output=output,
        counts=counts,
        replaced=replaced,
        candidates=[{"phrase": p, "count": n} for p, n in candidates.most_common()],
        problems=dict(problems),
        people=len(run.person_names),
    )
