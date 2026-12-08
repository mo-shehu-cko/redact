"""Redaction levels (`redact.hide`): kept names hidden on request, each type with its own placeholder. Invented text."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from redact import Redactor, ner
from redact.engine import common_words
from redact.hide import hide_types

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "recall"))


def _case(hide=(), **kw):
    return Redactor(name_model="off", vocabulary=common_words(), hide=hide).case(people="Tunde Adeyemi", **kw)


TEXT = (
    "We reported to the FCA and the Malta Gaming Authority, then the Central Bank of Ireland. "
    "Funds settle at Barclays Bank plc and Bank of Ireland. Cards: Visa, Mastercard and American Express via SWIFT. "
    "We screen with Sumsub and onfido.com and pay out by Stripe. Volume was EUR 1,200, £50 and 0.5 BTC. "
    "Checkout.com acquires for us. Mr Tunde Adeyemi signed."
)


def test_nothing_more_is_hidden_by_default():
    out = _case().redact(TEXT)
    assert str(out) == TEXT.replace("Tunde Adeyemi", "[PERSON-1]") and out.report.hidden == {}


def test_all_hides_every_type_with_its_own_placeholder():
    out = _case("all").redact(TEXT)
    assert str(out) == (
        "We reported to the [REGULATOR-1] and the [REGULATOR-2], then the [REGULATOR-3]. "
        "Funds settle at [INSTITUTION-1] and [INSTITUTION-2]. Cards: [INSTITUTION-3], [INSTITUTION-4] and "
        "[INSTITUTION-5] via [INSTITUTION-6]. "
        "We screen with [PROVIDER-1] and [PROVIDER-2] and pay out by [PROVIDER-3]. "
        "Volume was [CURRENCY-1] 1,200, £50 and 0.5 [CURRENCY-2]. "
        "[CHECKOUT] acquires for us. Mr [PERSON-1] signed."
    )
    assert out.report.hidden == {"regulator": 3, "institution": 6, "provider": 3, "currency": 2, "checkout": 1}


@pytest.mark.parametrize(
    ("kind", "placeholder"),
    [
        ("regulator", "REGULATOR"),
        ("institution", "INSTITUTION"),
        ("provider", "PROVIDER"),
        ("currency", "CURRENCY"),
        ("checkout", "CHECKOUT"),
    ],
)
def test_each_type_hides_only_its_own_names(kind, placeholder):
    out = str(_case(kind).redact(TEXT))
    found = set(re.findall(r"\[([A-Z]+)(?:-\d+)?\]", out))
    assert found == {placeholder, "PERSON"}, out


def test_the_same_name_gets_the_same_placeholder_across_a_case():
    case = _case("all")
    first = str(case.redact("Paid by Stripe in EUR to the FCA."))
    second = str(case.redact("Stripe refunded EUR 30; the FCA and Adyen were told."))
    assert first == "Paid by [PROVIDER-1] in [CURRENCY-1] to the [REGULATOR-1]."
    assert second == "[PROVIDER-1] refunded [CURRENCY-1] 30; the [REGULATOR-1] and [PROVIDER-2] were told."


def test_standards_laws_symbols_and_countries_stay_readable_with_all():
    text = "PCI DSS, KYC, AML, KYB and the Bank Secrecy Act apply in the United Kingdom; fees are $5, €4 and £3."
    assert str(_case("all").redact(text)) == text


@pytest.mark.parametrize(
    "text",
    [
        "We sift through alerts.",
        "A visa application was filed.",
        "The checkout page loads.",
        "Discover more below.",
        "A pound of flour.",
        "The Authority wrote.",
        "Bank details follow.",
    ],
)
def test_ordinary_words_stay_readable_with_all(text):
    assert str(_case("all").redact(text)) == text


def test_a_short_acronym_body_is_hidden_only_in_capitals():
    out = str(_case("regulator").redact("MAS wrote. Kemi Mas replied."))
    assert out.startswith("[REGULATOR-1] wrote.") and "MAS" not in out


def test_a_currency_word_with_another_meaning_counts_next_to_an_amount():
    case = _case("currency")
    assert str(case.redact("We paid 300 pounds.")) == "We paid 300 [CURRENCY-1]."
    assert str(case.redact("Paid in euros and Bitcoin.")) == "Paid in [CURRENCY-2] and [CURRENCY-3]."


def test_placeholders_already_made_are_left_alone():
    case = _case("all")
    out = str(case.redact("Mr Tunde Adeyemi of Stripe emailed tunde@stripe.com."))
    assert out == "Mr [PERSON-1] of [PROVIDER-1] emailed [EXTERNAL-1]."


def test_a_case_can_set_its_own_level():
    redactor = Redactor(name_model="off", vocabulary=common_words(), hide="all")
    assert str(redactor.case(hide=()).redact("Paid by Stripe.")) == "Paid by Stripe."
    assert str(redactor.case().redact("Paid by Stripe.")) == "Paid by [PROVIDER-1]."


def test_hide_types_reads_all_a_type_or_several_and_refuses_others():
    assert hide_types("all") == {"regulator", "institution", "provider", "currency", "checkout", "date"}
    assert hide_types(["currency", "checkout"]) == {"currency", "checkout"} and hide_types(()) == set()
    with pytest.raises(ValueError):
        hide_types("bank")


def test_a_name_the_judge_kept_is_hidden_as_its_type():
    class TagsBank:
        def spans(self, text, orgs=False):
            return [ner.Span(m.start(), m.end(), "person", 0.99) for m in re.finditer("Zorvane Kessit", text)]

    def judge(phrase, context):
        return ("institution", 0.9) if phrase == "Zorvane Kessit" else ("other", 0.9)

    for hide, expected in ((), "Funds sit with Zorvane Kessit."), ("all", "Funds sit with [INSTITUTION-1]."):
        case = Redactor(name_model="off", vocabulary=common_words(), judge=judge, hide=hide).case()
        case._model = TagsBank()
        assert str(case.redact("Funds sit with Zorvane Kessit.")) == expected


def test_preview_counts_what_was_hidden():
    result = _case("all").preview("Paid by Stripe in EUR.")
    assert result.output == "Paid by [PROVIDER-1] in [CURRENCY-1]."
    assert result.counts["provider"] == 1 and result.counts["currency"] == 1


def test_score_counts_a_hidden_keep_label_as_found(tmp_path, monkeypatch):
    import common
    import score

    monkeypatch.setattr(common, "LABELS_HOME", tmp_path / "labels")
    case = tmp_path / "cases" / "case-a"
    case.mkdir(parents=True)
    text = "Paid by Stripe and reported to the FCA.\n"
    (case / "note.txt").write_text(text)
    sha, txt, segments, *_ = common.read_file(case / "note.txt")
    labels = [
        {"segment": 0, "start": text.index("Stripe"), "end": text.index("Stripe") + 6, "type": "provider"},
        {"segment": 0, "start": text.index("FCA"), "end": text.index("FCA") + 3, "type": "regulator"},
    ]
    common.save_labels("Ada Reviewer", sha, txt, [t for _, t in segments], labels, True)

    def factory(folder):
        return Redactor(name_model="off", vocabulary=common_words()).case()

    cases = score.folder_cases(tmp_path / "cases")
    plain = score.score(cases, [tmp_path / "labels"], factory)["reviewers"]["Ada Reviewer"]
    assert plain["keep"]["provider"] == {"labels": 1, "redacted": 0} and plain["labels"] == 0
    hidden = score.score(cases, [tmp_path / "labels"], factory, hide=["provider"])
    ada = hidden["reviewers"]["Ada Reviewer"]
    assert ada["by_type"]["provider"] == {"labels": 1, "found": 1, "missed": 0, "recall": 1.0}
    assert ada["keep"]["regulator"] == {"labels": 1, "redacted": 0} and "provider" not in ada["keep"]
    assert hidden["hide"] == ["provider"] and hidden["hidden"] == {"provider": 1} and "judge_asked" not in hidden

    def judged(folder):
        return Redactor(name_model="off", vocabulary=common_words(), judge=lambda p, c: ("none", 0.1)).case()

    asked = score.score(cases, [tmp_path / "labels"], judged, hide=["provider"])["judge_asked"]
    assert asked["cases"] == 1 and asked["median"] == asked["max"] >= 1

    names = {"folder 1": {"provider": ["the FCA"]}}
    given = score.score(cases, [tmp_path / "labels"], factory, hide="all", case_names=names)
    assert given["hidden"] == {"provider": 2}


def test_a_checkout_persons_placeholder_is_left_alone():
    out = str(_case("all").redact("Write to tunde.adeyemi@checkout.com about Checkout.com."))
    assert out == "Write to [CHECKOUT-1] about [CHECKOUT]."


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Checkout.com, api.checkout.com, and CKO.", "[CHECKOUT], [CHECKOUT], and [CHECKOUT]."),
        ("Checkout Ltd signed. We use Checkout Frames.", "[CHECKOUT] signed. We use [CHECKOUT]."),
        ("Our Checkout flow and the Checkout page.", "Our Checkout flow and the Checkout page."),
        ("CHECKOUT FLOW REVIEW", "CHECKOUT FLOW REVIEW"),
    ],
)
def test_checkout_is_hidden_as_the_company_never_as_a_merchants_own_word(text, expected):
    assert str(_case("checkout").redact(text)) == expected


def test_a_short_acronym_body_written_as_a_name_stays():
    assert str(_case("all").redact("Ana Mas.")) == "Ana Mas."


@pytest.mark.parametrize(
    "text",
    [
        "2024-03-14",
        "2024/3/14",
        "14/03/2024",
        "14/03/24",
        "3/14/2024",
        "14.03.2024",
        "14-03-2024",
        "14 03 2024",
        "14 March 2024",
        "14th of March 2024",
        "14-Mar-2024",
        "March 14th, 2024",
        "Mar. 14 2024",
        "29/02/2024",
    ],
)
def test_date_hides_every_date_that_exists_in_any_format(text):
    assert str(_case("date").redact(f"Signed on {text}, then filed.")) == "Signed on [DATE], then filed."


@pytest.mark.parametrize("text", ["31/02/2024", "29/02/2023", "2024-13-01", "1899-12-31", "2100-01-01", "3/4"])
def test_date_leaves_what_is_not_a_date_that_exists(text):
    assert str(_case("date").redact(f"Signed on {text}, then filed.")) == f"Signed on {text}, then filed."


def test_a_date_of_birth_stays_dob_and_its_other_spellings_too():
    out = str(_case("all").redact("Date of birth: 14/03/1985. Met on 14 March 1985 and 02/01/2024."))
    assert out == "Date of birth [DOB]. Met on [DOB] and [DATE]."


def test_dates_are_left_alone_by_default_and_counted_when_hidden():
    assert str(_case().redact("Filed 02/01/2024.")) == "Filed 02/01/2024."
    out = _case("all").redact("Filed 02/01/2024 and 2024-01-03.")
    assert str(out) == "Filed [DATE] and [DATE]." and out.report.hidden == {"date": 2}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Bank Negara Malaysia and Bank Leumi.", "[INSTITUTION-1] and [INSTITUTION-2]."),
        ("Banco do Brasil S.A. pays.", "[INSTITUTION-1] pays."),
        ("Bank of America and Barclays Bank.", "[INSTITUTION-1] and [INSTITUTION-2]."),
        ("Paid SAR 500 and 20 CAD.", "Paid [CURRENCY-1] 500 and 20 [CURRENCY-2]."),
        ("The Gambling Commission wrote.", "The [REGULATOR-1] wrote."),
        ("See api.checkout.com.", "See [CHECKOUT]."),
        ("Kent Council and the iGaming Authority of Curacao.", "[REGULATOR-1] and the [REGULATOR-2]."),
        ("Curacao Gaming Control Board wrote.", "[REGULATOR-1] wrote."),
        ("Kent Council and Lancashire Council.", "[REGULATOR-1] and [REGULATOR-2]."),
        ("Starling Bank Limited pays.", "[INSTITUTION-1] pays."),
    ],
)
def test_names_hidden_whole_and_only_whole(text, expected):
    assert str(_case("all").redact(text)) == expected


@pytest.mark.parametrize(
    "text",
    [
        "We file a SAR. Each SAR is reviewed.",
        "1.2.5. SAR following a decision to end the relationship.",
        "PHP code, CAD drawings, TRY AGAIN.",
        "A pound of coffee costs 4.",
        "Euro 2024 starts.",
        "Sales Commission and Travel Agency fees.",
        "Student Council and Parent Council.",
        "The Advisory Board met.",
        "UK Bank Holiday. Business Bank Account Details. Please Contact Your Bank.",
        "Food Bank, Blood Bank, and the West Bank.",
        "Bank Holiday Monday.",
        "Customer Persona Overview.",
    ],
)
def test_ordinary_phrases_shaped_like_names_stay_readable_with_all(text):
    assert str(_case("all").redact(text)) == text


def test_a_name_that_starts_inside_a_word_is_hidden_whole():
    assert str(_case("all").redact("The eCommerce Authority.")) == "The [REGULATOR-1]."
    assert str(_case("all").redact("The xyCommerce Authority.")) == "The xyCommerce Authority."


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Created 2024-03-14T10:00:00Z.", "Created [DATE]T10:00:00Z."),
        ("the 2024-03-14/2024-03-20 window", "the [DATE]/[DATE] window"),
        ("Version 1.2.2024 released.", "Version 1.2.2024 released."),
        ("See logs/2024-03-14 now.", "See logs/2024-03-14 now."),
        ("Logged 2026-11-03 09:30:00 by ops.", "Logged [DATE] 09:30:00 by ops."),
    ],
)
def test_date_finds_timestamps_and_ranges(text, expected):
    assert str(_case("date").redact(text)) == expected


def _judged_case(answers, hide="all"):
    asked = []

    def judge(phrase, context):
        asked.append(phrase)
        return answers.get(phrase, ("none", 0.3))

    return Redactor(name_model="off", vocabulary=common_words(), judge=judge, hide=hide).case(), asked


def test_at_a_hiding_level_the_judge_names_leftover_keep_types():
    case, asked = _judged_case(
        {"Zorvane": ("institution", 0.6), "Kessit Pay": ("provider", 0.5), "Quillo": ("merchant", 0.9)}
    )
    out = str(case.redact("Zorvane settles, ZORVANE pays; Kessit Pay and Quillo agree."))
    assert out == "[INSTITUTION-1] settles, [INSTITUTION-1] pays; [PROVIDER-1] and Quillo agree."
    assert case._run.why["judge.hide.institution"] == 2 and asked.count("Zorvane") == 1 and "ZORVANE" not in asked


@pytest.mark.parametrize(("hide", "confidence"), [((), 0.9), ("provider", 0.9), ("all", 0.49)])
def test_the_judge_hides_only_a_type_being_hidden_and_with_confidence(hide, confidence):
    case, asked = _judged_case({"Zorvane": ("institution", confidence)}, hide=hide)
    assert str(case.redact("Funds sit with Zorvane.")) == "Funds sit with Zorvane."
    assert case._run.why["judge.hide.institution"] == 0 and "Funds" not in asked


def test_a_name_found_in_any_text_of_the_case_is_hidden_in_all_of_them():
    case, _ = _judged_case({"Zorvane": ("institution", 0.6)})
    case.prepare(["Paid by Stripe.", "Funds sit with Zorvane."])
    assert (
        str(case.redact("Stripe refunded it. Zorvane agreed.")) == "[PROVIDER-1] refunded it. [INSTITUTION-1] agreed."
    )


def test_a_name_later_in_the_same_text_counts_at_the_start_of_a_sentence():
    assert (
        str(_case("all").redact("Stripe refunded it. Paid by Stripe."))
        == "[PROVIDER-1] refunded it. Paid by [PROVIDER-1]."
    )


def test_the_judge_is_not_asked_about_names_the_case_has_placed_or_a_pattern_hides():
    asked = []

    def judge(phrase, context):
        asked.append(phrase)
        return ("institution", 0.6) if phrase == "Zorvane" else ("none", 0.2)

    case = Redactor(name_model="off", vocabulary=common_words(), judge=judge, hide="all").case(
        merchant="Tembo Systems Ltd", people="Kemi Okafor"
    )
    out = str(case.redact("Tembo Systems pays Zorvane; Kemi Okafor uses Checkout Frames and the Malta Gaming Board."))
    assert out == "[MERCHANT] pays [INSTITUTION-1]; [PERSON-1] uses [CHECKOUT] and the [REGULATOR-1]."
    assert asked == ["Zorvane"]


def test_a_case_asks_the_judge_about_at_most_so_many_names(monkeypatch):
    from redact import engine

    monkeypatch.setattr(engine, "JUDGE_MAX", 2)
    case, asked = _judged_case({})
    case.redact("Zorvane, Quillmark, Tavrosa, Brindlecote, Ostrava, and Pellinore met.")
    why = case._run.why
    assert len(asked) == 4 and why["judge.asked.hide"] == 2 and why["judge.asked.person"] == 2
    assert why["judge.capped.hide"] >= 1 and why["judge.capped.person"] >= 1


def test_hiding_never_uses_up_the_person_checks_calls(monkeypatch):
    from redact import engine

    monkeypatch.setattr(engine, "JUDGE_MAX", 2)
    case, _ = _judged_case({"Rose Baker": ("person", 0.95)})
    case.redact("Zorvane, Quillmark, and Tavrosa met.")
    assert case._run.why["judge.capped.hide"] >= 1
    assert str(case.redact("Rose Baker signed.")) == "[PERSON-1] signed."


def _named_case(hide="all", **kw):
    class TagsPerson:
        def spans(self, text, orgs=False):
            return [ner.Span(m.start(), m.end(), "person", 0.99) for m in re.finditer(r"Velmora\s+Trust", text)]

    case = Redactor(name_model="off", vocabulary=common_words(), hide=hide).case(
        institutions=["Velmora Trust"], providers=["Quillpay"], regulators=["Office of Tarnby Gaming"], **kw
    )
    case._model = TagsPerson()
    return case


def test_names_a_case_gives_are_hidden_as_their_type():
    out = _named_case().redact("Funds sit at VELMORA\nTrust, paid by quillpay, and the Office of Tarnby Gaming wrote.")
    assert str(out) == "Funds sit at [INSTITUTION-1], paid by [PROVIDER-1], and the [REGULATOR-1] wrote."
    assert out.report.hidden == {"institution": 1, "provider": 1, "regulator": 1}


def test_names_a_case_gives_stay_readable_by_default_and_are_never_people():
    text = "Funds sit at Velmora Trust, paid by Quillpay."
    assert str(_named_case(hide=()).redact(text)) == text
    assert str(_named_case(hide="provider").redact(text)) == "Funds sit at Velmora Trust, paid by [PROVIDER-1]."


def test_the_judge_is_not_asked_about_names_a_case_gives():
    asked = []
    case = Redactor(
        name_model="off", vocabulary=common_words(), judge=lambda p, c: asked.append(p) or ("none", 0.1), hide="all"
    ).case(institutions=["Velmora"])
    assert str(case.redact("Velmora pays Zorvane.")) == "[INSTITUTION-1] pays Zorvane." and asked == ["Zorvane"]


def test_a_case_names_only_the_types_it_can_give():
    with pytest.raises(ValueError):
        _named_case().give_names(currency=["Zorvane Coin"])


@pytest.mark.parametrize("hide", [(), "all"])
def test_a_given_name_that_is_the_merchant_or_a_person_stays_redacted_as_that(hide):
    redactor = Redactor(name_model="off", vocabulary=common_words(), hide=hide)
    case = redactor.case(merchant="Tembo Systems Ltd", institutions=["Tembo Systems"])
    assert str(case.redact("We signed for Tembo Systems.")) == "We signed for [MERCHANT]."
    case = redactor.case(people="Kemi Okafor", providers=["Kemi Okafor"])
    assert str(case.redact("Kemi Okafor signed.")) == "[PERSON-1] signed."
