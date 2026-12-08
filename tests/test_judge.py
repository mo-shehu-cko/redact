"""The second opinion on person names (`redact.judge`), with a stand-in judge; a live Strands Decider runs only when
OE_STRANDS_TEST=1."""

from __future__ import annotations

import os

import pytest

from redact import Redactor
from redact.engine import common_words
from redact.judge import JudgeMissing, StrandsJudge, make_judge, window


class Judge:
    """Answers from a table, and counts what it was asked."""

    def __init__(self, answers, default=("none", 0.3)):
        self.answers, self.default, self.asked = answers, default, []

    def __call__(self, phrase, context):
        self.asked.append((phrase, context))
        return self.answers.get(phrase, self.default)


def case(judge, vocabulary=True, **kw):
    return Redactor(name_model="off", vocabulary=common_words() if vocabulary else None, judge=judge).case(**kw)


def test_a_detected_person_the_judge_calls_a_bank_stays_readable():
    text = "The loan came from Goldman Sachs."
    assert str(case(None).redact(text)) == "The loan came from [PERSON-1]."
    c = case(Judge({"Goldman Sachs": ("institution", 0.87)}))
    assert str(c.redact(text)) == text
    assert c._run.why["judge.keep.institution"] == 1


@pytest.mark.parametrize("answer", [("institution", 0.49), ("merchant", 0.95), ("none", 0.9), ("person", 0.9)])
def test_a_person_stays_redacted_unless_the_judge_names_a_keep_type_with_confidence(answer):
    out = case(Judge({"Goldman Sachs": answer})).redact("The loan came from Goldman Sachs.")
    assert str(out) == "The loan came from [PERSON-1]."


@pytest.mark.parametrize(
    ("strong", "confidence", "kept"),
    [(False, 0.49, False), (False, 0.5, True), (True, 0.79, False), (True, 0.8, True)],
)
def test_a_keep_type_needs_more_confidence_when_the_name_model_was_sure(strong, confidence, kept):
    c = case(Judge({"Zorbalek Quintavelle": ("institution", confidence)}))
    token = c._run.person("name:zorbalek quintavelle", ["Zorbalek Quintavelle"], strong=strong)
    assert (token is None) == kept and c._run.why["judge.keep.institution"] == int(kept)


def test_a_phrase_joining_a_person_by_a_shared_word_is_still_put_to_the_judge():
    c = case(Judge({"Zorbalek Quintavelle": ("provider", 0.9), "Kemi Zorbalek": ("person", 0.9)}))
    c._run.person("name:kemi zorbalek", ["Kemi Zorbalek"])
    assert c._run.person("name:zorbalek quintavelle", ["Zorbalek Quintavelle"]) is None
    assert c._run.why["judge.keep.provider"] == 1


def test_a_listed_person_is_never_put_to_the_judge():
    judge = Judge({"Grace Thornton": ("provider", 0.99)})
    out = case(judge, people="Grace Thornton").redact("Grace Thornton signs for the company.")
    assert str(out) == "[PERSON-1] signs for the company."
    assert not judge.asked


def test_a_leftover_phrase_the_judge_calls_a_person_is_redacted():
    text = "Thandiwe Dlamini trains staff every quarter."
    assert str(case(None, vocabulary=False).redact(text)) == text
    c = case(Judge({"Thandiwe Dlamini": ("person", 0.93)}), vocabulary=False)
    out = c.redact(text)
    assert str(out) == "[PERSON-1] trains staff every quarter."
    assert out.report.suspected == {}
    assert c._run.made_by == {"[PERSON-1]": "judge"}


def test_a_leftover_phrase_the_judge_is_unsure_of_stays_a_suspect():
    text = "Thandiwe Dlamini trains staff every quarter."
    out = case(Judge({"Thandiwe Dlamini": ("person", 0.79)}), vocabulary=False).redact(text)
    assert str(out) == text
    assert out.report.suspected == {"Thandiwe Dlamini": 1}


def test_the_judge_reads_the_sentence_and_is_asked_once_a_case():
    judge = Judge({"Goldman Sachs": ("institution", 0.9)})
    c = case(judge)
    c.redact("The loan came from Goldman Sachs.")
    c.redact("Goldman Sachs holds the reserve.")
    assert [p for p, _ in judge.asked] == ["Goldman Sachs"]
    assert "The loan came from Goldman Sachs." in judge.asked[0][1]


def test_a_judge_that_fails_leaves_the_rules_to_decide():
    def broken(phrase, context):
        raise RuntimeError("down")

    c = case(broken)
    assert str(c.redact("The loan came from Goldman Sachs.")) == "The loan came from [PERSON-1]."
    assert c._run.why["judge.failed"] == 1
    assert c._run.judge is None


def test_window_takes_the_text_around_the_first_copy():
    assert window("kemi", "Ask Kemi. Kemi signs.") == ("Ask ", ". Kemi signs.")
    assert window("absent", "text") == ("", "")


def test_make_judge():
    assert make_judge(None) is None
    j = Judge({})
    assert make_judge(j) is j
    with pytest.raises(ValueError):
        make_judge("gpt")


def test_strands_judge_says_what_is_missing(tmp_path):
    with pytest.raises(JudgeMissing, match="OE_STRANDS_PYTHON"):
        StrandsJudge(python=str(tmp_path / "python"), checkpoint=str(tmp_path))
    with pytest.raises(JudgeMissing, match="OE_STRANDS_CHECKPOINT"):
        StrandsJudge(python=__import__("sys").executable, checkpoint=str(tmp_path / "none"))


@pytest.mark.skipif(os.environ.get("OE_STRANDS_TEST") != "1", reason="set OE_STRANDS_TEST=1 to run Strands Decider")
def test_strands_decider_tells_a_bank_from_a_person():
    judge = StrandsJudge()
    try:
        assert judge("Goldman Sachs", "The loan came from Goldman Sachs.")[0] == "institution"
        kind, confidence = judge("Thandiwe Dlamini", "Thandiwe Dlamini trains staff every quarter.")
        assert kind == "person" and confidence >= 0.8
    finally:
        judge.close()


def test_the_judge_is_asked_about_the_phrase_in_its_sentence():
    from redact import strands_worker as w

    before, after = "First line.\nWe settle with ", " every week. Then more."
    assert w.sentence(before, "Zorbalek Quintavelle", after) == "We settle with Zorbalek Quintavelle every week."
    text = w.state(before, "Zorbalek [Q]", after)
    assert text.startswith("Sentence: We settle with Zorbalek [Q] every week.\nPhrase: Zorbalek [Q]\nWider text: ")
    assert text.endswith("⟦Zorbalek [Q]⟧ every week. Then more.") and w.SENTENCE_INSTRUCTIONS.startswith("Within")
