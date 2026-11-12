# oe-redact

Redaction of people's names, contact details, street addresses, references and merchant names before text goes to a model. PACT and PATH both use it. Import it as `oe_redact`.

## Use

```python
from oe_redact import Redactor, RedactionRefused
from oe_redact.engine import common_words

redactor = Redactor(vocabulary=common_words())  # one per process
case = redactor.case(merchant="Quokka Wren Payments Ltd", people="Amara Okafor")  # one per case or document set
out = case.redact(text, source="sop-12")  # a str with tokens such as [PERSON-1], [MERCHANT], [PHONE]
out.report.counts      # what it replaced, by kind
out.report.suspected   # name-like phrases it left in and couldn't classify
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

## Merchant list

`oe_redact.names` holds an optional index of known merchants. PACT builds one from a Salesforce export with `python -m oe_redact.names build`, and passes it as `global_index`. Without it, only the merchant you pass to `case()` and names found in the text are redacted as merchants.

## Tests

```bash
uv sync
uv run pytest
```
