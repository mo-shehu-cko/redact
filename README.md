# oe-redact

Redaction of people's names, contact details, street addresses, references and merchant names before text goes to a model. PACT and PATH both use it. Import it as `oe_redact`.

## Use

```python
from oe_redact import Redactor, RedactionRefused
from oe_redact.engine import common_words

redactor = Redactor(vocabulary=common_words())  # one per process
case = redactor.case(merchant="Quokka Wren Payments Ltd", people="Amara Okafor")  # one per case or document set
out = case.redact(text, source="sop-12")  # a str with tokens such as [PERSON-1], [MERCHANT], [PHONE]
out.report.counts  # what it replaced, by kind
out.report.suspected  # name-like phrases it left in and couldn't classify
```

- Within one case, the same person gets the same token in every text. Tokens never carry from one case to the next. The map from tokens to originals stays in memory and isn't returned.
- `redact()` raises `RedactionRefused` and returns nothing when its read-back finds something it should have replaced. With `strict=True` it also refuses when name-like phrases are left.
- `case.document(path)` reads a file (email, Word, Excel, PDF, text) and redacts it segment by segment.
- Pass a vocabulary, such as `common_words()` or your app's own word set. Without one, the rule that redacts unexplained capitalised phrases is off, and the model alone can miss part of a name.

## Name model

The redactor runs a local name model (Davlan/xlm-roberta-base-ner-hrl, about 1 GB) on CPU with ONNX Runtime. With the default `name_model="required"`, it refuses to redact without the model. `name_model="off"` runs the rules only.

| Setting | Value |
|---|---|
| Model folder | `OE_NER_MODEL`, else `PACT_NER_MODEL`, else `var/models/xlm-roberta-base-ner-hrl` here |
| Set up | `python -m oe_redact.ner setup` downloads and checks the files |
| First load on Arrakis (1 vCPU) | about 5 seconds |
| Speed on Arrakis (1 vCPU) | about 900 characters a second |

Arrakis builds have no internet, so an app's image has to carry the model files. Run the redactor in a background thread or worker, never in a page request.

## Tracing

With [TraceAct](https://github.com/traceact/traceact) installed (`pip install "oe-redact[trace]"`) and set up by the app with a sink, each run is traced: `redact.text` for a text, and `redact.document` for a file, covering every text in it. Without a sink, nothing is traced or printed.

A trace holds no text from the input, no file name, and no `source`. It holds:

| Field | What it holds |
|---|---|
| `inputs` | The text's length and a 16-character SHA-256, or a file's kind, size, and segment count |
| `outputs.counts` | Placeholders made, by category |
| `outputs.new_placeholders` | Each new person placeholder, such as `[PERSON-3]`, with the rule that made it (`model.strong`, `model`, `name_field`, `pattern`, `spaced_letters`, `listed`) |
| `outputs.decisions` | How often each rule decided something, such as `model.skip.public_body`, `model.skip.mostly_org`, `model.skip.ticker`, or `person.skip.ordinary_word` |
| `outputs.refused` or `outputs.error` | A refusal's problem counts, or an error's type; never its message, which can name the file |

PACT sets TraceAct up in `pact.tracing`, so the engine's traces nest under PACT's own.

## Merchant list

`oe_redact.names` holds an optional index of known merchants. PACT builds one from a Salesforce export with `python -m oe_redact.names build`, and passes it as `global_index`. Without it, only the merchant you pass to `case()` and names found in the text are redacted as merchants.

## Tests

```bash
uv sync
uv run pytest
```
