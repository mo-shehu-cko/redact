# redact

Redaction of people's names, contact details, street addresses, references and merchant names before text goes to a model. PACT and PATH both use it. Import it as `redact`. The old name, `oe_redact`, still imports the same modules.

## Use

```python
from redact import Redactor, RedactionRefused
from redact.engine import common_words

redactor = Redactor(vocabulary=common_words())  # one per process
case = redactor.case(merchant="Quokka Wren Payments Ltd", people="Amara Okafor")  # one per case or document set
out = case.redact(text, source="sop-12")  # a str with tokens such as [PERSON-1], [MERCHANT], [PHONE]
out.report.counts  # what it replaced, by kind
out.report.suspected  # name-like phrases it left in and couldn't classify
```

- Within one case, the same person gets the same token in every text. Tokens never carry from one case to the next. The map from tokens to originals stays in memory and isn't returned.
- `redact()` raises `RedactionRefused` and returns nothing when its read-back finds something it should have replaced, or a broken placeholder (`broken_placeholder`): a numbered one it never made, or one with a piece of another glued to it ("[[MERCHANT]-12]"). A text's own brackets around a placeholder are fine ("[[MERCHANT] web store]"). With `strict=True` it also refuses when name-like phrases are left.
- `case.document(path)` reads a file (email, Word, Excel, PDF, text) and redacts it segment by segment.
- Pass a vocabulary, such as `common_words()` or your app's own word set. Without one, the rule that redacts unexplained capitalised phrases is off, and the model alone can miss part of a name.

## What a case can give

| `case()` argument | Effect |
|---|---|
| `merchant` | The case's merchant. Always hidden as `[MERCHANT]`, also by initials, reordered words, misspellings, and run-together forms. |
| `aliases` | Its trading names, DBA, and brands. Hidden as `[MERCHANT]`. |
| `people` | People the record names, one per line, optionally with a role (`director: Zed Quillfeather`). Hidden in any letter case and word order. A `merchant: Name` line is hidden as a company. |
| `sites` | The merchant's websites and contact emails. Their main label is hidden as the merchant's brand. |
| `institutions`, `providers`, `regulators` | Names of that type. Hidden as the type when the level hides it, readable otherwise, never taken for a person. |
| `hide` | This case's level, replacing the shared one. |

The brand is also learned from the merchant's own sender addresses and "Website:" lines. Free mailboxes, dictionary words, and hosting platforms (Shopify, Wix, and similar) never become the brand. For a hosted shop, the shop's own label is used ("wrenly.myshopify.com" gives "wrenly").

## Built-in name lists

The engine carries short lists of well-known names so they aren't read as people. Mo approves each list.

| List | Examples | Kept readable |
|---|---|---|
| Banks and payment companies | Barclays, Revolut, Wise | Before a region or currency code ("Barclays UK") |
| Law and data-protection acronyms | AML, KYC, GDPR, RGPD, DSGVO | In a title ("Politique AML") |
| Banking, company-form, and register acronyms | IBAN, SARL, GmbH, KVK | On a heading line only, since some are surnames |
| Business acronyms | ATM, UK, CEO, VAT | After an ordinary word ("New ATM") |
| Person field labels (`data/field-labels.txt`) | Introducer, Contact, Director, Signed, UBO | Never: the name after "Label:", or in the cell after a row's first cell, is one person in any case ("Introducer: ROSE", "Contact: OWUSU, Ama"), unless it's a bank, a kept or public body, a team, a role's title, a platform, the merchant, or a header row's column words ("Name<tab>Email") |
| Place and date field labels | Country, Office, Market, Month | The value stays readable ("Country: JORDAN") |

A listed person or the case's merchant is always hidden, whatever list a word is on.

## Web addresses

Addresses with `http`, `www`, or an `@` are always hidden. A bare domain ("wrenpay.ee", "WrenPay.co.uk") is hidden when it ends in a common ending or any two-letter country code. Longer new endings ("wrenpay.shop") aren't caught yet.

## Name model

The redactor runs a local name model (Davlan/xlm-roberta-base-ner-hrl, about 1 GB) on CPU with ONNX Runtime. With the default `name_model="required"`, it refuses to redact without the model. `name_model="off"` runs the rules only.

| Setting | Value |
|---|---|
| Model folder | `OE_NER_MODEL`, else `PACT_NER_MODEL`, else `var/models/xlm-roberta-base-ner-hrl` here |
| Set up | `python -m redact.ner setup` downloads and checks the files |
| First load on Arrakis (1 vCPU) | about 5 seconds |
| Speed on Arrakis (1 vCPU) | about 900 characters a second |

Arrakis builds have no internet, so an app's image has to carry the model files. Run the redactor in a background thread or worker, never in a page request.

## Tracing

With [TraceAct](https://github.com/traceact/traceact) installed (`pip install "redact[trace]"`) and set up by the app with a sink, each run is traced: `redact.text` for a text, and `redact.document` for a file, covering every text in it. Without a sink, nothing is traced or printed.

A trace holds no text from the input, no file name, and no `source`. It holds:

| Field | What it holds |
|---|---|
| `inputs` | The text's length and a 16-character SHA-256, or a file's kind, size, and segment count |
| `outputs.counts` | Placeholders made, by category |
| `outputs.new_placeholders` | Each new person placeholder, such as `[PERSON-3]`, with the rule that made it (`model.strong`, `model`, `name_field`, `pattern`, `spaced_letters`, `judge`, `listed`) |
| `outputs.decisions` | How often each rule decided something, such as `model.skip.public_body`, `model.skip.mostly_org`, `model.skip.ticker`, or `person.skip.ordinary_word` |
| `outputs.refused` or `outputs.error` | A refusal's problem counts, or an error's type; never its message, which can name the file |

PACT sets TraceAct up in `pact.tracing`, so the engine's traces nest under PACT's own.

## Redaction levels

By default, regulators, banks, card schemes, payment providers, currencies, Checkout itself, and dates other than dates of birth stay readable. `Redactor(hide=...)` hides them too, each type with its own placeholder. `hide` takes a type, a set of types, or `"all"`. `case(hide=...)` sets the level for one case.

| Type | Hides | Placeholder |
|---|---|---|
| `regulator` | Regulators, financial intelligence units, and sanctions bodies: "FCA", "Malta Gaming Authority", "Central Bank of Ireland" | `[REGULATOR-1]` |
| `institution` | Card schemes, payment networks, and banks: "Visa", "SWIFT", "Barclays Bank plc", "Bank of Ireland", "Bank Negara Malaysia" | `[INSTITUTION-1]` |
| `provider` | Payments, fraud, and screening companies: "Stripe", "Sumsub", "onfido.com" | `[PROVIDER-1]` |
| `currency` | Currency codes in capitals, currency names, and major cryptocurrencies: "EUR", "pound sterling", "BTC" | `[CURRENCY-1]` |
| `checkout` | Checkout.com, its subdomains, CKO, and "Checkout" as a company or before one of its products ("Checkout Frames"). A merchant's own "Checkout page" stays. | `[CHECKOUT]` |
| `date` | Every date that exists, in any format: "2024-03-14", "14/03/24", "14 March 2024", "March 14th, 2024". A date of birth stays `[DOB]`. | `[DATE]` |

- Standards and laws ("PCI DSS", "KYC", "AML", "Bank Secrecy Act"), countries, and currency symbols stay readable at every level.
- The same name gets the same placeholder in every text of a case.
- A date counts when it exists: a year from 1900 to 2099, a month from 1 to 12, and a day in that month, with 29 February only in a leap year. "31/02/2024" stays readable.
- A phrase the judge keeps as one of these types is hidden as that type.
- A case can name its own banks, providers, and regulators: `redactor.case(institutions=["Velmora Trust"], providers=[...], regulators=[...])`, or `case.give_names(institution=[...])` later. Each is hidden as its type when that type is hidden, in any case and across a line break, stays readable otherwise, and is never taken for a person.
- `out.report.hidden` counts what was hidden, by type. Traces count `hide.<type>` too.
- `python tools/recall/score.py ... --hide all` scores with everything hidden: a label of a hidden type counts as one to find.
- `--case-names names.json` gives each case its names, from a file kept outside the repo: `{"Case 03": {"institution": ["..."]}}`.

## Second opinion on person names

`Redactor(judge="strands")` asks Strands Decider, a local model, about the names the rules aren't sure of. It reads each phrase in its sentence and answers a type (person, merchant, regulator, institution, provider, currency, and others) with a confidence from 0 to 1. Each phrase is asked about once a case.

| When | What the judge says | What happens |
|---|---|---|
| A detected phrase is about to become a new person | Regulator, institution, provider, or currency, at 0.5 or above (0.8 or above when the name model was sure or a title came before it) | It stays readable |
| A name-like phrase is left after redaction | Person, at 0.8 or above | It's redacted as a person |
| A capitalised name no rule placed, at a level that hides keep types | A type being hidden, at 0.5 or above | It's hidden as that type in every text of the case |
| A person the caller listed | Not asked | Always redacted |

Anything else leaves the rules' decision as it was. A judge that fails is switched off for the case, and the trace counts `judge.failed`. Traces also count `judge.asked` and `judge.keep.<type>`, and a person the judge added has the rule `judge`. A case asks the judge about at most 500 phrases for the person check and 500 more at a hiding level (`JUDGE_MAX` each); past that the rules decide alone, and the trace counts `judge.capped`.

The Decider runs on torch, which the app's own environment doesn't need: `StrandsJudge` starts `strands_worker.py` under another Python and talks to it over a pipe.

| Variable | Default |
|---|---|
| `OE_STRANDS_PYTHON` | `~/Dev/strands-decider-spike/.venv/bin/python` |
| `OE_STRANDS_CHECKPOINT` | `~/Dev/strands-decider-spike/models/decider` |
| `OE_STRANDS_DEVICE` | `mps` |

Any callable `(phrase, context) -> (type, confidence)` can be passed as `judge` instead. With no judge (the default), nothing changes.

## Merchant list

`redact.names` holds an optional index of known merchants. PACT builds one from a Salesforce export with `python -m redact.names build`, and passes it as `global_index`. Without it, only the merchant you pass to `case()` and names found in the text are redacted as merchants.

## Limits

- A case is read in order, so a person's number is set when they're first found. An initial written before the full names it could be ("K. Okafor" before "Kemi Okafor" and "Kofi Okafor") takes the first full name that follows; the second gets its own number. Nothing is left readable.

## Tests

```bash
uv sync
uv run pytest
```

`OE_STRANDS_TEST=1` also runs the live Strands Decider test.
