"""Strands Decider for `redact.judge.StrandsJudge`, run under the Python that has `strands_decider` installed.

Reads one JSON object a line, {"phrase", "before", "after"}, and writes {"choice", "confidence"} for each. Writes
{"ready": true} once the model is loaded. Imports nothing from redact, so it runs in the Decider's own
environment. The types and wording match the question scored on Mo's labels (`label_strands.py`, `sentence`): the
phrase's own sentence comes first, then the wider text with the phrase marked. The merchant's name isn't given, as it
pulled single first names ("Grace", "Will") towards merchant."""

from __future__ import annotations

import argparse
import json
import re
import sys

TYPES = {
    "person": "A named individual person, such as a director, owner, employee, or signatory.",
    "merchant": "The merchant's own business, trading, or brand name, or a company in its group, with any legal "
    "suffix.",
    "email": "An email address.",
    "phone": "A phone or fax number.",
    "address": "A street address or part of one, such as street, building, or town, without the postcode.",
    "postcode": "A postcode or ZIP code.",
    "number": "An account, card, IBAN, sort code, company registration, tax, or other identifying number.",
    "url": "A website address, domain, or social media handle.",
    "regulator": "A regulator, supervisor, government agency, or sanctions body, such as the FCA, FinCEN, OFAC, "
    "or the UN Security Council.",
    "institution": "A bank or financial institution, including card schemes such as Visa and Mastercard and card "
    "issuers.",
    "provider": "A third-party service provider the merchant uses, such as an identity verification, screening, or "
    "software vendor.",
    "currency": "A currency, cryptocurrency, or token, such as the euro, Bitcoin (BTC), or Shiba Inu (SHIB).",
    "none": "None of these.",
}
INSTRUCTIONS = (
    "The text is from a document a merchant sent to a payments company. Which type is the phrase marked between "
    "⟦ and ⟧?"
)
SENTENCE_INSTRUCTIONS = "Within the context of the sentence, which type is the phrase? " + INSTRUCTIONS


def clean(text: str) -> str:
    return text.replace("⟦", "[").replace("⟧", "]")


def sentence(before: str, phrase: str, after: str) -> str:
    """The sentence the phrase is in: back to the last sentence end or line break, on to the next."""
    return re.split(r"(?<=[.!?\n])\s", before)[-1] + phrase + re.split(r"(?<=[.!?])\s|\n", after)[0]


def state(before: str, phrase: str, after: str) -> str:
    return (
        f"Sentence: {clean(sentence(before, phrase, after))}\nPhrase: {clean(phrase)}\n"
        "Wider text: " + clean(before) + "⟦" + clean(phrase) + "⟧" + clean(after)
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--device", default="mps")
    args = ap.parse_args()
    from strands_decider.infer import load_engine
    from strands_decider.schema import ChoiceQuestion

    engine = load_engine(args.checkpoint, device=args.device)
    question = ChoiceQuestion(instructions=SENTENCE_INSTRUCTIONS, criteria=dict(TYPES))
    print(json.dumps({"ready": True}), flush=True)
    for line in sys.stdin:
        if not line.strip():
            continue
        q = json.loads(line)
        ans = engine.ask(state(q["before"], q["phrase"], q["after"]), {"q": question}).answers["q"]
        print(json.dumps({"choice": ans.choice, "confidence": round(float(ans.confidence), 4)}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
