"""The redactor as another app uses it: no merchant index, no app vocabulary, and nothing from PACT. Every name here
is invented."""

from __future__ import annotations

import os
import re
import subprocess
import sys

import pytest

from redact import CaseRedactor, Redacted, Redactor, ner
from redact.engine import common_words, name_words, residual_candidates, site_brand_source

needs_model = pytest.mark.skipif(not ner.ready(), reason="the name model isn't on this machine")

SOP = (
    "Step 3: email the payout file to amara.okafor@quokkawren.example and copy Tunde Adeyemi.\n"
    "If the merchant hasn't replied in two days, call +44 20 7946 0123 and ask for Grace Mensah."
)


def test_importing_the_package_loads_nothing_from_pact():
    code = "import sys, redact, redact.files, redact.ner\nprint(any(m.startswith('pact') for m in sys.modules))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


def test_the_word_lists_come_with_the_package():
    assert len(common_words()) > 100_000
    assert "grace" in name_words() and "grace" not in common_words()


def test_redact_without_a_merchant_index_or_vocabulary():
    case = Redactor(name_model="off").case(people="Tunde Adeyemi\nGrace Mensah")
    out = case.redact(SOP, source="sop-3")
    assert isinstance(out, Redacted)
    for original in ("amara.okafor", "Tunde", "Adeyemi", "Grace", "Mensah", "7946"):
        assert original not in out
    assert "Step 3: email the payout file" in out
    assert out.report.source == "sop-3" and out.report.counts


def test_the_same_person_gets_the_same_token_within_a_case_and_not_across_cases():
    first = Redactor(name_model="off").case(people="Tunde Adeyemi")
    a = first.redact("Ask Tunde Adeyemi.")
    b = first.redact("Tunde Adeyemi signed it off.")
    assert a == "Ask [PERSON-1]." and b == "[PERSON-1] signed it off."
    other = Redactor(name_model="off").case(people="Kwame Asante\nTunde Adeyemi")
    assert other.redact("Tunde Adeyemi signed it off.") == "[PERSON-2] signed it off."


def test_a_merchant_named_for_the_case_is_redacted():
    case = Redactor(name_model="off").case(merchant="Quokka Wren Payments Ltd")
    out = case.redact("Quokka Wren Payments Ltd pays out.")
    assert "Quokka" not in out and "[MERCHANT]" in out


@pytest.mark.parametrize(
    "text",
    ["Quokka & wren group policy.", "Quokka - wren staff", "QUOKKA_wren and Quokka.wren", "Quokka & wren & WREN"],
)
def test_a_merchant_part_that_only_shows_after_the_first_pass_is_replaced_too(text):
    case = Redactor(vocabulary=common_words(), name_model="off").case(merchant="Quokka Wren Payments Ltd")
    out = str(case.redact(text))
    assert "uokka" not in out.lower() and "wren" not in out.lower() and "[MERCHANT][MERCHANT]" not in out


def test_an_app_can_add_its_own_case_class():
    class Mine(CaseRedactor):
        pass

    class MyRedactor(Redactor):
        case_class = Mine

    assert isinstance(MyRedactor(name_model="off").case(), Mine)
    assert type(Redactor(name_model="off").case()) is CaseRedactor


def test_without_the_model_a_required_redactor_refuses(monkeypatch):
    def missing():
        raise ner.NameModelMissing("not here")

    monkeypatch.setattr(ner.NameModel, "_loaded", None)
    monkeypatch.setattr(ner.NameModel, "load", classmethod(lambda cls: missing()))
    with pytest.raises(ner.NameModelMissing):
        Redactor().case()


@needs_model
def test_with_the_model_and_a_vocabulary_it_finds_people_nobody_listed():
    # without a vocabulary the model alone left "Tunde" of "Tunde Adeyemi" in this text (12 Nov): pass one
    out = Redactor(vocabulary=common_words()).case().redact(SOP)
    for original in ("Tunde", "Adeyemi", "Grace", "Mensah"):
        assert original not in out


def test_a_merchant_list_inside_a_src_folder_is_refused(tmp_path):
    from pathlib import Path

    import redact
    from redact import names

    for inside in (Path(redact.__file__).parent / "merchants.json", tmp_path / "app" / "src" / "m.json"):
        (tmp_path / "app" / "src").mkdir(parents=True, exist_ok=True)
        (tmp_path / "app" / "pyproject.toml").write_text("")
        assert names.load_snapshot(inside)[0] is None
        with pytest.raises(ValueError, match="inside src/"):
            names.write_snapshot(["Tidewater Group"], inside, hashed=False, source="x")
        assert not inside.exists()
    assert names.load_snapshot(tmp_path / "elsewhere.json")[0] is None  # absent, not refused


EMAIL = (
    "From: Lena Moss <lena.moss@tidewaterkites.example>\n"
    "Subject: Payout query, Tidewater Kite Supplies Ltd\n\n"
    "Hi Sam,\n\n"
    'We trade as "Tidewater Kites" in older emails. Tidewater Kite Supplies Ltd is at 9 Harbour Road, Leeds, LS1 4DY.\n'
)


@pytest.mark.parametrize("merchant", ["", "Tidewater Kite Supplies Ltd"])
def test_a_merchant_name_is_never_taken_for_a_person_and_is_redacted_in_full(merchant):
    out = Redactor(name_model="off", vocabulary=common_words()).case(merchant=merchant).redact(EMAIL)
    for part in ("Tidewater", "Kite", "LS1", "4DY"):
        assert part not in out
    assert out.count("[MERCHANT]") == 3 and "[PERSON" not in out.split("Hi")[1].split("\n", 1)[1]


def test_without_the_email_domain_or_a_merchant_an_unknown_company_is_left_alone():
    # a vendor or a scheme the reader needs: only the merchant's own names are redacted as merchants
    text = "We screen customers with Bramblefox Screening Ltd every night."
    assert "Bramblefox Screening Ltd" in Redactor(name_model="off", vocabulary=common_words()).case().redact(text)


def test_a_person_whose_first_word_is_not_the_merchants_stays_a_person():
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Tidewater Kite Supplies Ltd")
    out = case.redact("Please ask Zorbalek Quintavelle at Tidewater Kite Supplies Ltd.")
    assert out == "Please ask [PERSON-1] at [MERCHANT]."


def test_a_whole_uk_postcode_goes_when_the_model_finds_only_part_of_it():
    from redact.redactor import _with_postcode

    text = "The office is at 14 Larkspur Lane, Bristol, BS1 2AB, near the river."
    assert _with_postcode(text, "2AB", text.index("2AB")) == "BS1 2AB"
    assert _with_postcode(text, "14 Larkspur Lane", text.index("14")) == "14 Larkspur Lane"


@needs_model
def test_with_the_model_no_part_of_a_postcode_is_left():
    out = Redactor(vocabulary=common_words()).case().redact(EMAIL)
    assert "LS1" not in out and "4DY" not in out and "Harbour Row" not in out


def test_a_bracket_the_phone_number_does_not_close_is_kept():
    case = Redactor(name_model="off").case(people="Kemi Adeyemi")
    out = case.redact("Call Kemi Adeyemi (07700 900123) or (020) 7946 0123.")
    assert out == "Call [PERSON-1] ([PHONE]) or [PHONE]."


@needs_model
def test_dense_text_over_the_models_token_limit_is_redacted():
    import json

    graph = {f"k{i}": [f"n{i}", i, {"a": i, "b": "x"}] for i in range(400)}
    graph["k7"] = "Ask Tunde Adeyemi"
    out = Redactor(vocabulary=common_words()).case().redact(json.dumps(graph, separators=(",", ":")))
    assert "Tunde" not in out and "Adeyemi" not in out


def test_an_ordinary_word_in_a_persons_name_is_not_hidden_on_its_own():
    text = (
        "Brindle Oversight Group meets monthly. Tessaly Ravenhurst Group sends reports. The Group signs off. "
        "Tessaly agreed, and Ravenhurst too."
    )
    out = Redactor(name_model="off", names="Tessaly Ravenhurst Group").case().redact(text)
    assert out == (
        "Brindle Oversight Group meets monthly. [PERSON-1] sends reports. The Group signs off. "
        "[PERSON-1] agreed, and [PERSON-1] too."
    )


def test_a_part_that_is_also_a_first_name_is_still_hidden_alone():
    out = Redactor(name_model="off", names="Grace Price").case().redact("Ask Grace. The price list is attached.")
    assert out == "Ask [PERSON-1]. The price list is attached."


def test_a_phrase_of_ordinary_words_taken_for_a_person_does_not_spread_word_by_word():
    case = Redactor(name_model="off", names="Customer Due Diligence").case()
    out = case.redact("Customer Due Diligence is done first. Payment is due on receipt. Every customer is screened.")
    assert out == "[PERSON-1] is done first. Payment is due on receipt. Every customer is screened."


def test_a_surname_that_is_also_a_word_still_goes_alone_in_a_name_with_other_parts():
    out = Redactor(name_model="off", names="Pieter van der Berg").case().redact("Pieter van der Berg wrote. Ask Berg.")
    assert "Berg" not in out and "Pieter" not in out


@pytest.mark.parametrize("word", ["Policy", "COMPLIANCE", "Customer"])
def test_a_single_capitalised_ordinary_word_is_not_a_person_from_a_weak_cue(word):
    out = Redactor(name_model="off").case().redact(f"Our MLRO is {word}. The {word.lower()} team signs off.")
    assert word in out and "[PERSON" not in out


def test_a_title_or_a_first_name_still_makes_one_word_a_person():
    out = Redactor(name_model="off").case().redact("Mr Price approved it. Our MLRO is Grace.")
    assert "Price" not in out and "Grace" not in out


def test_an_app_word_after_an_action_cue_is_not_a_person():
    vocabulary = common_words() | {"mlro"}
    out = Redactor(name_model="off", vocabulary=vocabulary).case().redact("Escalated to MLRO. The MLRO decides.")
    assert out == "Escalated to MLRO. The MLRO decides."
    assert "[PERSON-1]" in Redactor(name_model="off", vocabulary=vocabulary).case().redact("Escalated to Tunde.")


def test_the_ordinary_words_of_a_weakly_found_name_are_not_hidden_alone():
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    out = case.redact("We use Ledger Bridge Zorbalek daily. Each Ledger entry and every Bridge Payment is logged.")
    assert out == "We use [PERSON-1] daily. Each Ledger entry and every Bridge Payment is logged."


@pytest.mark.parametrize("word", ["Ab", "Brindlecote", "Ledger"])
def test_a_listed_one_word_merchant_is_hidden_and_never_left_as_suspected(word):
    case = CaseRedactor(
        names=f"merchant: Quokka Wren Payments Ltd\nmerchant: {word}", vocabulary=common_words(), name_model="off"
    )
    out = case.redact(f"Approved by {word} on 3 March. [PERSON-1] {word} signed. {word} [PERSON-1] checked.")
    assert word not in str(out) and word not in out.report.suspected


def test_a_merchant_word_after_a_listed_one_word_merchant_joins_its_token():
    case = CaseRedactor(
        names="merchant: Quokka Wren Payments Ltd\nmerchant: Ab", vocabulary=common_words(), name_model="off"
    )
    out = str(case.redact("Ab wren policy and Ab_wren staff."))
    assert out == "[MERCHANT] policy and [MERCHANT] staff."


@pytest.mark.parametrize(
    ("names", "text", "expected"),
    [
        ("merchant: Wren", "Quokka Wren Payments policy.", "[MERCHANT] policy."),
        ("merchant: Quokka", "Quokka Wren Payments and QuokkaWren.", "[MERCHANT] and [MERCHANT]."),
        ("merchant: Ledger", "Ledger Quokka Wren Payments.", "[MERCHANT]."),
        ("merchant: Harbour Ab\nmerchant: Ab", "Signed by Harbour Ab today. Ab wren too.", None),
    ],
)
def test_a_listed_one_word_merchant_never_splits_a_longer_merchant_name(names, text, expected):
    case = CaseRedactor(
        names=f"merchant: Quokka Wren Payments Ltd\n{names}", vocabulary=common_words(), name_model="off", strict=True
    )
    out = str(case.redact(text))
    assert "Payments" not in out and "wren" not in out.lower() and " Ab" not in out
    if expected:
        assert out == expected


def test_the_same_input_gives_the_same_output_in_every_process():
    # Python orders sets of strings differently in each process, so names that tie on length (a shared surname) must
    # be ordered by something fixed, or the tokens and what's left as suspected change from run to run
    script = (
        "from redact import Redactor\n"
        "from redact.engine import common_words\n"
        "case = Redactor(vocabulary=common_words(), name_model='off').case(merchant='Quokka Wren Payments Ltd',"
        " people='Amara Okafor\\nChinwe Okafor\\nTunde Okafor Adeyemi\\nKemi Adeyemi')\n"
        "for t in ['Applicant: Okafor, Chinwe Amara.', 'Okafor signed; Adeyemi checked.', 'Ask Kemi Okafor and Tunde"
        " Adeyemi.']:\n"
        "    print(case.redact(t))\n"
    )
    outputs = {
        subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "PYTHONHASHSEED": seed},
        ).stdout
        for seed in ("0", "1", "2", "3", "4", "5")
    }
    assert len(outputs) == 1


@pytest.mark.parametrize(
    "text", ["Dear Or,\nThe details are missing or not clearly defined.", "Ask Or. Either or both."]
)
def test_a_one_word_name_that_is_also_a_short_word_goes_only_as_written(text):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case(people="Or").redact(text))
    assert "Or" not in out.replace("OR", "") and " or " in out


def test_country_names_are_neither_people_nor_suspected():
    text = "Allowed countries:\n> Åland Islands > Belgium > Bulgaria > Czech Republic > Spain > El Salvador >"
    out = Redactor(name_model="off", vocabulary=common_words()).case().redact(text)
    assert str(out) == text and not out.report.suspected


@pytest.mark.parametrize(
    "text",
    [
        "Dear QUOKKA WRÉN PAYMENTS team,",
        "Dear QUOKKA WREN PAYMENTS team,",
        "Dear Quokka Wrén team,",
    ],
)
def test_a_merchant_written_with_accents_or_in_capitals_is_one_token(text):
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Quokka Wren Payments Ltd")
    assert str(case.redact(text)) == "Dear [MERCHANT] team,"


def test_a_shortened_merchant_word_after_the_merchant_is_hidden():
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Nordvik Spelautomatforening")
    out = str(case.redact("NORDVIK SPELAUTFÖRENING has sent the form. A spelling error stays."))
    assert out == "[MERCHANT] has sent the form. A spelling error stays."


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Thanks, Zorbalek", "Thanks, [PERSON-1]"),
        ("Kind regards, Grace\nThe file is late.", "Kind regards, [PERSON-1]\nThe file is late."),
        ("Thanks, all. The file is late.", None),
        ("Thanks, Team", None),
    ],
)
def test_a_name_after_a_sign_off_on_the_same_line_is_a_person(text, expected):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text))
    assert out == (expected or text)


@pytest.mark.parametrize(
    "text",
    ["Sincerely,\nThe BSA Officer", "Kind regards,\nOur Compliance Team", "Kind regards,\nThe Zorbalek Desk"],
)
def test_a_role_or_body_led_by_an_article_after_a_sign_off_stays(text):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text))
    assert out == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "> > the reviews and\n> > adding Zorbalek and Quintavelle to help push for a quick approval.",
            "> > the reviews and\n> > adding [PERSON-1] and [PERSON-2] to help push for a quick approval.",
        ),
        (
            "Looping in Zorbalek, Quintavelle + Brindlecote here.",
            "Looping in [PERSON-1], [PERSON-2] + [PERSON-3] here.",
        ),
        ("Adding Policy and Procedure to the pack.", None),
        ("We are adding the team and the MLRO.", None),
    ],
)
def test_people_added_to_a_thread_are_hidden(text, expected):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text))
    assert out == (expected or text)


@pytest.mark.parametrize(
    "text",
    [
        "Quintavelle Ltd d/b/a Zorbalek Pay. The Zorbalek Pay app and ZORBALEK PAY receipts.",
        'Quintavelle Ltd, trading as "Zorbalek Pay", sends Zorbalek Pay receipts.',
        "Our sister company, Zorbalek Pay Ltd, holds the licence. Zorbalek Pay signs too.",
        "Quintavelle Ltd (formerly Zorbalek Pay) signs. Zorbalek Pay was the old name.",
    ],
)
def test_the_merchants_other_names_are_hidden_as_the_merchant(text):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case(merchant="Quintavelle Ltd").redact(text))
    assert "Zorbalek" not in out and "ZORBALEK" not in out and "Quintavelle" not in out


def test_a_trading_name_cue_followed_by_an_ordinary_word_hides_nothing():
    text = "We trade as normal. The parent company is responsible."
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == text


@pytest.mark.parametrize("listed", ["Re", "Be", "Pay", "Compliance"])
def test_a_listed_person_that_is_only_a_short_or_company_word_is_not_a_person(listed):
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Zorbalek Ltd", people=listed)
    text = "Re: Case review. Hope you’re well; it could not be located. Zorbalek - Pay to Card. Compliance signs."
    assert str(case.redact(text)) == text.replace("Zorbalek", "[MERCHANT]")


def test_the_end_of_a_contraction_is_never_a_name():
    case = Redactor(name_model="off").case(people="Ve")
    assert str(case.redact("Ve wrote. I’ve read it, and we've signed. Ask Ve.")) == (
        "[PERSON-1] wrote. I’ve read it, and we've signed. Ask [PERSON-1]."
    )


def test_a_name_broken_across_a_quoted_line_is_still_found():
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Zorbalek Technology Quintavelle Co Ltd")
    out = str(case.redact("> On Monday, Zorbalek Technology\n> Quintavelle Co. Ltd. wrote:"))
    assert "Quintavelle" not in out and "Zorbalek" not in out


def test_each_distinctive_word_of_a_merchant_name_is_hidden_on_its_own():
    case = CaseRedactor(names="merchant: Quokka Brindlecote Payments Ltd", vocabulary=common_words(), name_model="off")
    out = str(case.redact("Brindlecote sent the file. We asked BRINDLECOTE and Quokka about Payments."))
    assert "rindlecote" not in out.lower() and "Quokka" not in out
    assert "Payments" in out


def test_an_ordinary_word_of_a_merchant_name_is_hidden_only_mid_sentence():
    case = CaseRedactor(names="merchant: Quokka Wren Payments Ltd", vocabulary=common_words(), name_model="off")
    out = str(case.redact("We asked Wren for the file. A wren sang. Payments are due."))
    assert out == "We asked [MERCHANT] for the file. A wren sang. Payments are due."


@pytest.mark.parametrize(
    ("merchant", "text"),
    [
        ("Zorbalek Quintavelle Kappa Ltd", "Ref ZQK2 for ZQK_ops, and the ZQKs agreed."),
        ("Zorbalek and Quintavelle Kappa Ltd", "Ask ZQK or ZAQK for the file."),
    ],
)
def test_a_merchants_initials_are_hidden_next_to_a_number_a_code_or_a_plural(merchant, text):
    case = CaseRedactor(names=f"merchant: {merchant}", vocabulary=common_words(), name_model="off")
    out = str(case.redact(text))
    assert "ZQK" not in out and "ZAQK" not in out


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Card: 4111 1111\n1111 1111", "Card: [CARD] [CARD]\n[CARD] [CARD]"),
        ("| 4111 1111 | 1111 1111 |", "| [CARD] [CARD] | [CARD] [CARD] |"),
        ("| 4111 | 1111 | 1111 | 1111 |", "| [CARD] | [CARD] | [CARD] | [CARD] |"),
        ("Card 4111-1111-\n1111-1111", "Card [CARD]-[CARD]-\n[CARD]-[CARD]"),
        ("Card 4111 1111\n> 1111 1111", "Card [CARD] [CARD]\n> [CARD] [CARD]"),
        ("Amex | 3782 | 822463 | 10005 |", "Amex | [CARD] | [CARD] | [CARD] |"),
        ("| 1200 | 3400 |\n| 5600 | 7800 |", "| 1200 | 3400 |\n| 5600 | 7800 |"),
    ],
)
def test_a_card_number_split_across_table_cells_or_lines_is_hidden(text, expected):
    out = CaseRedactor(vocabulary=common_words(), name_model="off").redact(text)
    assert str(out) == expected


def test_the_read_back_pattern_finds_a_split_card_number():
    from redact.engine import SPLIT_CARD_RE

    assert SPLIT_CARD_RE.search("| 4111 1111 | 1111 1111 |")


def test_a_social_media_handle_is_hidden():
    r = Redactor(name_model="off").case(merchant="Quokkawren Holdings")
    assert str(r.redact("Instagram: @larkspurpay")) == "Instagram: [HANDLE]"
    assert "larkspur" not in str(r.redact("Follow @larkspur_pay.ltd on X."))
    assert str(r.redact("Meet @ 3pm, price @ 5%")) == "Meet @ 3pm, price @ 5%"
    assert "[HANDLE]" not in str(r.redact("ada@larkspur.example"))
    assert str(r.redact("See https://www.tiktok.com/@larkspurpay/video/1 now")) == "See [URL] now"
    assert str(r.redact("Also x.com/@larkspurpay")) == "Also [URL]"
    assert str(r.redact("By @LarkspurPayoutsLimitedOfficialAccountUK2026.")) == "By [HANDLE]."
    assert str(r.redact("Call @3pm or @10AM, pay @100, in @2026.")) == "Call @3pm or @10AM, pay @100, in @2026."
    assert str(r.redact("Ask @3dsecure")) == "Ask [HANDLE]"
    assert str(r.redact("Fee @1_000 each")) == "Fee @1_000 each"
    for kept in ("ada_@x", "word.@x"):
        assert kept in str(r.redact(f"see {kept} here"))


@pytest.mark.parametrize(
    "text",
    [
        "HMT",
        "Contact: FINTRAC",
        "Contact person: FinCEN",
        "Name: HMT",
        "Signed by: NCA",
        "MLRO: FINTRAC",
        "Please ask FinCEN to resend.",
        "cc FinCEN",
        "Contact: HMT/OFSI",
        "Contact: BSA",
    ],
)
def test_a_public_body_stays_readable_whichever_rule_takes_it_for_a_name(text):
    assert str(Redactor(name_model="off").case().redact(text)) == text


def test_a_person_next_to_a_public_body_is_still_redacted():
    out = (
        Redactor(name_model="off")
        .case(people="Pieter Quintavelle")
        .redact("Contact: Pieter Quintavelle, who reports to FINTRAC and the Financial Action Task Force.")
    )
    text = str(out)
    assert "Quintavelle" not in text and "Pieter" not in text
    assert "FINTRAC" in text and "Financial Action Task Force" in text


@pytest.mark.parametrize(
    "text, name",
    [
        ("Contact: Esma Yilmaz", "Yilmaz"),
        ("Please ask Esma to resend.", "Esma"),
        ("Contact: Irs Kovac", "Kovac"),
        ("Contact: Ashley Force", "Force"),
        ("Signed by: Brittany Force", "Brittany"),
    ],
)
def test_a_person_whose_name_is_also_a_public_body_or_org_word_is_still_redacted(text, name):
    assert name not in str(Redactor(name_model="off").case().redact(text))


def test_a_task_force_is_an_organisation():
    text = "Contact: Northern Fraud Task Force"
    assert str(Redactor(name_model="off").case().redact(text)) == text


@needs_model
def test_a_public_body_written_out_is_never_partly_a_person():
    text = (
        "Our policies follow the Financial Action Task Force recommendations and Financial Crimes\n"
        "Enforcement Network guidance. Contact Pieter Quintavelle at the Financial Conduct Authority."
    )
    out = str(Redactor().case().redact(text))
    for body in ("Financial Action Task Force", "Financial Crimes\nEnforcement Network", "Financial Conduct Authority"):
        assert body in out
    assert "Quintavelle" not in out


@needs_model
@pytest.mark.parametrize(
    "text, gone",
    [
        ("Kemi Arvelo is the MLRO.", ("Kemi", "Arvelo")),  # the model tags the whole name as an organisation
        ("Kemi Arvelo", ("Kemi", "Arvelo")),  # a person, then an organisation: one name
        ("Maria de Souza is the MLRO.", ("Maria", "Souza")),
        ("Pieter van der Berg is the MLRO.", ("Pieter", "van der", "Berg")),
        ("Ana dos Santos signed.", ("Ana", "Santos")),
    ],
)
def test_a_name_the_model_takes_for_an_organisation_is_still_redacted(text, gone):
    out = str(Redactor().case().redact(text))
    assert not any(w in out for w in gone)


@needs_model
@pytest.mark.parametrize(
    "text",
    [
        "We use Sumsub and ComplyAdvantage for screening.",
        "Payments are processed by Fabrikam Bank and Northwind Traders.",
        "Acme Payments Ltd is our acquirer.",
        "QZ GLOBAL MARKETS is authorised by the FCA.",
        "Visa Direct and Mastercard Send are used.",
    ],
)
def test_an_organisation_with_a_company_or_ordinary_word_stays_readable(text):
    assert str(Redactor().case().redact(text)) == text


class _TagsWord:
    """A stand-in model that tags every "Fabrikam" as an organisation, except one it tags as a person."""

    def __init__(self, person_at):
        self.person_at = person_at

    def spans(self, text, orgs=False):
        out = []
        for k, m in enumerate(re.finditer(r"Fabrikam|Kemi Arvelo", text)):
            if m.group(0) == "Kemi Arvelo":
                out.append(ner.Span(m.start(), m.end(), "person", 0.99))
            elif orgs:
                out.append(ner.Span(m.start(), m.end(), "person" if k == self.person_at else "org", 0.98))
        return out


def test_a_lone_word_the_model_mostly_tags_as_an_organisation_is_never_a_person():
    text = (
        "Fabrikam is a payment institution. Fabrikam's employees follow this policy. Fabrikam's Regulatory Team "
        "reviews it. For this purpose, Fabrikam provides the bank with data. Kemi Arvelo is the MLRO."
    )
    case = Redactor(name_model="off").case()
    case._model = _TagsWord(person_at=3)
    out = str(case.redact(text))
    assert out.count("Fabrikam") == 4 and "Kemi Arvelo" not in out


def test_a_lone_word_the_model_tags_as_a_person_more_often_is_still_a_person():
    case = Redactor(name_model="off").case()
    case._model = _TagsWord(person_at=0)
    out = str(case.redact("Fabrikam signed it. Ask Fabrikam to resend."))
    assert "Fabrikam" not in out


@pytest.mark.parametrize(
    ("name", "after", "ticker"),
    [
        ("Shiba Inu", " (SHIB)", True),
        ("Bitcoin", " (BTC)", True),
        ("Lido DAO", " (LDO)", True),
        ("Kemi Arvelo", " (MLRO)", False),
        ("Tunde Adeyemi", " (TA)", False),
        ("Grace Mensah", " (GMENSAH)", False),
        ("Kemi Arvelo", " (KAR) signed", False),
        ("Kemi Ade Arvelo", " (KAA)", False),
        ("Bitcoin Cash", " (BCH)", True),
        ("Basic Attention Token", " (BAT)", True),
        ("Kemi Arvelo", " signed", False),
    ],
)
def test_a_ticker_follows_only_when_spelled_from_the_names_letters(name, after, ticker):
    from redact.redactor import _ticker_follows

    text = name + after
    assert _ticker_follows(name, text, len(name)) is ticker


class _TagsCoins:
    """A stand-in model that tags "Shiba Inu" and "Kemi Arvelo" as people."""

    def spans(self, text, orgs=False):
        return [ner.Span(m.start(), m.end(), "person", 0.99) for m in re.finditer(r"Shiba Inu|Kemi Arvelo", text)]


def test_a_coin_with_its_ticker_is_never_a_person():
    case = Redactor(name_model="off").case()
    case._model = _TagsCoins()
    out = str(case.redact("Eligible: Dogecoin (DOGE), Shiba Inu (SHIB). Kemi Arvelo (MLRO) approves the list."))
    assert "Shiba Inu (SHIB)" in out and "Kemi Arvelo" not in out


class _TagsPattern:
    """A stand-in model that tags each match of one pattern as a person."""

    def __init__(self, pattern):
        self.pattern = pattern

    def spans(self, text, orgs=False):
        return [ner.Span(m.start(), m.end(), "person", 0.99) for m in re.finditer(self.pattern, text)]


def test_a_name_the_model_runs_into_the_next_sentence_stops_at_the_full_stop():
    case = Redactor(name_model="off").case()
    case._model = _TagsPattern(r"Kemi Zorbalek\. Science")
    out = str(case.redact("Signed by Kemi Zorbalek. Science teams use Sift Science."))
    assert out == "Signed by [PERSON-1]. Science teams use Sift Science."


@pytest.mark.parametrize("name", ["J. Zorbalek", "Dr. Zorbalek"])
def test_an_initial_or_a_title_with_a_full_stop_stays_in_the_name(name):
    case = Redactor(name_model="off").case()
    case._model = _TagsPattern(re.escape(name))
    out = str(case.redact(f"Signed by {name} today."))
    assert "Zorbalek" not in out and "J." not in out.replace("[PERSON-1]", "")


@pytest.mark.parametrize("keep", ["Brixa", "Grace Okafor", "Tunde Brixa", "Tunde Brixa Foundation", ""])
def test_a_listed_person_beats_a_keep(keep):
    text = "Grace Okafor signed the policy. A grace period applies. Grace approved it. Contact Tunde Brixa or Brixa."
    case = Redactor(name_model="off", keep=keep).case(merchant="Zorvexa Ltd", people="Grace Okafor\nTunde Brixa")
    out = str(case.redact(text))
    assert out == (
        "[PERSON-1] signed the policy. A grace period applies. [PERSON-1] approved it. "
        "Contact [PERSON-2] or [PERSON-2]."
    )


def test_a_listed_persons_word_names_go_alone_but_not_as_a_verb():
    case = Redactor(name_model="off").case(people="Will Hunter")
    out = str(case.redact("Will Hunter signs. Hunter will sign. Ask Hunter. Will you sign? Will approved it."))
    assert out == "[PERSON-1] signs. [PERSON-1] will sign. Ask [PERSON-1]. Will you sign? [PERSON-1] approved it."


@pytest.mark.parametrize("title", ["Rev.", "Hon.", "Sra.", "Capt.", "Mme.", "Jnr."])
def test_a_title_with_a_full_stop_doesnt_split_a_name(title):
    case = Redactor(name_model="off").case()
    case._model = _TagsPattern(re.escape(f"{title} Okonkwo Adebayo"))
    out = str(case.redact(f"Signed by {title} Okonkwo Adebayo today."))
    assert "[PERSON-2]" not in out and "Okonkwo" not in out


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("May signed.", "[PERSON-2] signed."),
        ("Ask May.", "Ask [PERSON-2]."),
        ("In May we sign. Due by May 3.", "In May we sign. Due by May 3."),
        ("Mark the box.", "Mark the box."),
        ("Will Mark sign?", "Will [PERSON-3] sign?"),
        ("Mark approved it.", "[PERSON-3] approved it."),
    ],
)
def test_listed_first_names_that_are_words(text, expected):
    case = Redactor(name_model="off").case(people="Will Hunter\nMay Baker\nMark Rose")
    assert str(case.redact(text)) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Grace O. signed.",
        "Grace Smith-Okafor signed.",
        "Mark Hunter signed.",
        "Grace Kemi Okafor signed.",
        "May B. signed.",
    ],
)
def test_a_listed_first_name_before_another_name_is_hidden(text):
    case = Redactor(name_model="off").case(people="Will Hunter\nGrace Okafor\nMay Baker\nMark Rose")
    case.redact("Will Hunter and Mark Rose signed. In May we sign.")
    for t in (text, "Kemi Zorbalek replied. " + text):
        out = str(case.redact(t))
        assert not re.search(r"\b(Grace|Mark|May)\b", out), out


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Last June, Mark approved.", "Last June, [PERSON-4] approved."),
        ("Mark our view.", "Mark our view."),
        ("Will Mark sign?", "Will [PERSON-4] sign?"),
        ("May Baker signs. May signed.", "[PERSON-3] signs. [PERSON-3] signed."),
    ],
)
def test_listed_first_names_that_are_verbs_hold(text, expected):
    case = Redactor(name_model="off").case(people="Will Hunter\nGrace Okafor\nMay Baker\nMark Rose")
    assert str(case.redact(text)) == expected


def test_a_name_word_alone_on_its_line_is_hidden():
    case = Redactor(name_model="off").case()
    case._run.person("name:grace price", ["Grace Price"])  # as a detector finds one
    out = str(case.redact("Grace Price joined. Price list attached.\n\nPrice\n\nThe policy is reviewed yearly."))
    assert out == "[PERSON-1] joined. Price list attached.\n\n[PERSON-1]\n\nThe policy is reviewed yearly."


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Grace Kemi Okafor signed.", "[PERSON-1] signed."),
        ("Grace Kemi Adaeze Okafor signed.", "[PERSON-1] signed."),
        ("Grace Kemi Adaeze Ifeoma Okafor signed.", "[PERSON-1] signed."),
        ("Grace and Okafor signed.", "[PERSON-1] and [PERSON-1] signed."),
        ("Okafor FCA PRA ICO Okafor.", "[PERSON-1] FCA PRA ICO [PERSON-1]."),
    ],
)
def test_a_middle_name_between_parts_of_a_person_joins_them(text, expected):
    case = Redactor(name_model="off").case(people="Grace Okafor")
    assert str(case.redact(text)) == expected


@pytest.mark.parametrize(
    "body",
    [
        "Gambling Commission",
        "TRACFIN",
        "ACPR",
        "OFSI",
        "Deutscher Reisesicherungsfonds",
        "Unità di Informazione Finanziaria",
        "Direction Générale du Trésor",
        "Malta Gaming Authority",
        "Italian FIU",
        "Financial Ombudsman Service",
    ],
)
def test_a_public_body_is_never_a_person(body):
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    case._model = _TagsPattern(re.escape(body))
    assert str(case.redact(f"We report to {body} every month.")) == f"We report to {body} every month."


def test_the_public_names_are_exported():
    import redact

    assert {"gambling commission", "tracfin", "mga", "mas", "visa", "checkout.com"} <= redact.PUBLIC_NAMES
    assert not {"sec", "fos"} & redact.PUBLIC_NAMES
    assert "fiu" in redact.PUBLIC_ENDINGS


@pytest.mark.parametrize(
    "name",
    [
        "Pra Okafor",
        "Kemi Un",
        "Eu Okafor",
        "Ico Brandt",
        "Mga Tembo",
        "Dnb Lauder",
        "Grace Eba",
        "PRA OKAFOR",
        "Kemi Mas",
        "KEMI MAS",
    ],
)
def test_a_body_acronym_inside_a_persons_name_is_hidden(name):
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    case._model = _TagsPattern(re.escape(name))
    out = str(case.redact(f"Approved by {name} today."))
    assert out == "Approved by [PERSON-1] today.", out


@pytest.mark.parametrize("text", ["Ms Un signed.", "Approved: Pra"])
def test_a_body_acronym_in_title_case_after_a_cue_is_a_person(text):
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    case._model = _TagsPattern(r"\b(?:Un|Pra)\b")
    out = str(case.redact(text))
    assert not re.search(r"\b(Un|Pra)\b", out), out


def test_a_body_acronym_in_capitals_stays():
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact("The PRA and the ICO wrote to us."))
    assert out == "The PRA and the ICO wrote to us."


@pytest.mark.parametrize(
    "text", ["Ms MAS signed.", "Dr PRA signed.", "Mr. ICO signed.", "Signed by Miss MAS today.", "MS MAS SIGNED."]
)
@pytest.mark.parametrize("tagged", [False, True])
def test_a_body_acronym_after_a_title_is_a_person(text, tagged):
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    if tagged:
        case._model = _TagsPattern(r"\b(?:MAS|PRA|ICO)\b")
    out = str(case.redact(text))
    assert "[PERSON-1]" in out and not re.search(r"\b(?:MAS|PRA|ICO)\b", out), (text, out)


def test_a_body_acronym_after_a_title_word_that_isnt_a_title_stays():
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    for text in ["Forms MAS sent.", "Reported to MAS. Dr Okafor signed."]:
        out = str(case.redact(text))
        assert "MAS" in out, (text, out)


@pytest.mark.parametrize(
    ("span", "text", "expected"),
    [
        (r"Kemi Okafor \(MAS", "Kemi Okafor (MAS) signed.", "[PERSON-1] (MAS) signed."),
        (r"Kemi Okafor \(MAS\)", "Kemi Okafor (MAS) signed.", "[PERSON-1] (MAS) signed."),
        (r"Kemi Okafor \(Ada\)", "Kemi Okafor (Ada) signed.", "[PERSON-1] ([PERSON-1]) signed."),
        (r"Kemi Okafor \(ada\)", "Kemi Okafor (ada) signed.", "[PERSON-1] (ada) signed."),
        (r"\(Kemi Okafor\)", "Signed (Kemi Okafor) today.", "Signed ([PERSON-1]) today."),
        (r"Grace Baker \(MAS\)", "Grace Baker (MAS) signed.", "[PERSON-1] (MAS) signed."),
    ],
)
def test_a_name_the_model_runs_into_brackets_stops_at_the_bracket(span, text, expected):
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    case._model = _TagsPattern(span)
    out = str(case.redact(text))
    assert out == expected, (span, out)


def test_mas_in_capitals_stays_even_when_the_model_tags_it():
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    case._model = _TagsPattern(r"\bMAS\b")
    out = str(case.redact("Reported to MAS."))
    assert out == "Reported to MAS.", out


@pytest.mark.parametrize(("word", "kept"), [("MAS", True), ("Mas", False), ("mas", False), ("mas.", False)])
def test_mas_is_a_body_only_in_capitals(word, kept):
    from redact.engine import PUBLIC_NAMES, kept_word

    assert kept_word(word, PUBLIC_NAMES) is kept, word


def test_mas_as_an_ordinary_word_stays_and_isnt_a_name_break():
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    case._model = _TagsPattern(r"Kemi Okafor")
    out = str(case.redact("Hay mas tiempo para Kemi Okafor."))
    assert out == "Hay mas tiempo para [PERSON-1].", out


@pytest.mark.parametrize(
    ("text", "span", "expected"),
    [
        ("THE KEMI OKAFOR CASE is open.", "THE KEMI OKAFOR", "THE [PERSON-1] CASE is open."),
        ("Meet The Rock Okafor.", "The Rock Okafor", "Meet The [PERSON-1]."),
        ("The Okafor family signed.", "The Okafor", "The [PERSON-1] family signed."),
    ],
)
def test_an_article_the_model_takes_into_a_name_is_dropped(text, span, expected):
    case = Redactor(name_model="off").case()
    case._model = _TagsPattern(re.escape(span))
    assert str(case.redact(text)) == expected


def test_a_tab_is_a_cell_edge_for_a_name_word_alone():
    case = Redactor(name_model="off").case()
    case._run.person("name:grace price", ["Grace Price"])
    out = str(case.redact("Grace Price joined.\n\nSurname\tFirst name\nPrice\tGrace"))
    assert out == "[PERSON-1] joined.\n\nSurname\tFirst name\n[PERSON-1]\t[PERSON-1]"


@pytest.mark.parametrize(
    ("text", "span", "expected"),
    [
        ("Kemi Okafor FIU signed.", "Kemi Okafor FIU", "[PERSON-1] FIU signed."),
        ("Ada FIU signed.", "Ada FIU", "[PERSON-1] FIU signed."),
        ("Ada Agency signed.", "Ada Agency", "[PERSON-1] Agency signed."),
        ("Italian FIU signed.", "Italian FIU", "Italian FIU signed."),
        ("Payments Team signed.", "Payments Team", "Payments Team signed."),
        ("Rose Council wrote.", "Rose Council", "[PERSON-1] Council wrote."),
        ("Baker Agency wrote.", "Baker Agency", "[PERSON-1] Agency wrote."),
        ("London Council wrote.", "London Council", "London Council wrote."),
        ("Okafor Holdings Group paid.", "Okafor Holdings Group", "[PERSON-1] Holdings Group paid."),
        ("Okafor Holdings paid.", "Okafor Holdings", "[PERSON-1] Holdings paid."),
        ("Kemi Okafor Payments Team paid.", "Kemi Okafor Payments Team", "[PERSON-1] Payments Team paid."),
        ("Global Payments Group paid.", "Global Payments Group", "Global Payments Group paid."),
    ],
)
def test_a_person_span_ending_in_a_body_word(text, span, expected):
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    case._model = _TagsPattern(re.escape(span))
    assert str(case.redact(text)) == expected


@pytest.mark.parametrize(
    ("text", "span"),
    [("Sincerely,\nThe BSA Officer", "The BSA Officer"), ("Your Account Manager signed.", "Your Account Manager")],
)
def test_a_role_the_model_tags_stays(text, span):
    case = Redactor(name_model="off").case()
    case._model = _TagsPattern(re.escape(span))
    assert str(case.redact(text)) == text


@pytest.mark.parametrize(
    ("text", "span", "expected"),
    [
        (
            "The Account Manager Kemi Okafor approved it.",
            "Account Manager Kemi Okafor",
            "The Account Manager [PERSON-1] approved it.",
        ),
        (
            "The Account Manager Kemi Okafor approved it.",
            "The Account Manager Kemi Okafor",
            "The Account Manager [PERSON-1] approved it.",
        ),
        ("Senior Analyst Ada Obi wrote.", "Senior Analyst Ada Obi", "Senior Analyst [PERSON-1] wrote."),
        (
            "Head of Compliance Kemi Okafor wrote.",
            "Head of Compliance Kemi Okafor",
            "Head of Compliance [PERSON-1] wrote.",
        ),
        # a first name is never a title word, so the whole name goes
        ("Grace Partner Okafor wrote.", "Grace Partner Okafor", "[PERSON-1] wrote."),
        ("Mark Manager wrote.", "Mark Manager", "[PERSON-1] wrote."),
        # a title with no name after it is left to the role rules
        ("Your Account Manager signed.", "Your Account Manager", "Your Account Manager signed."),
    ],
)
def test_a_job_title_the_model_takes_into_a_name_stays(text, span, expected):
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    case._model = _TagsPattern(re.escape(span))
    out = str(case.redact(text))
    assert out == expected, (span, out)


@pytest.mark.parametrize(
    "text",
    ["Payment from Okafor Holdings today.", "Zorbalek Technologies Payments signed.", "Paid to Okafor Partners."],
)
def test_an_unknown_name_before_a_company_word_is_a_company_and_stays(text):
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    assert str(case.redact(text)) == text


def test_a_known_person_inside_a_company_name_is_still_hidden():
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    case._model = _TagsPattern("Kemi Okafor")
    out = str(case.redact("Kemi Okafor signed for Okafor Holdings."))
    assert out == "[PERSON-1] signed for [PERSON-1] Holdings.", out


def test_a_name_across_a_tab_keeps_its_cells():
    case = Redactor(name_model="off").case()
    case._model = _TagsPattern("Kemi Okafor")
    assert str(case.redact("Kemi Okafor signed.\nKemi\tOkafor")) == "[PERSON-1] signed.\n[PERSON-1]\t[PERSON-1]"


def _birth_workbook(path):
    openpyxl = pytest.importorskip("openpyxl")
    from datetime import date

    wb = openpyxl.Workbook()
    ws = wb.active
    rows = [
        ("Date of birth", date(1985, 3, 14), "dd/mm/yyyy"),
        ("DOB:", date(1979, 11, 2), "yyyymmdd"),
        ("Birth date", date(1990, 7, 9), "d mmmm yyyy"),
        ("Geburtsdatum", date(1968, 1, 30), "dd mm yyyy"),
        ("Date signed", date(2026, 11, 3), "dd/mm/yyyy"),
    ]
    for i, (label, value, fmt) in enumerate(rows, 1):
        ws.cell(i, 1, label)
        ws.cell(i, 2, value).number_format = fmt
    wb.save(path)


def test_a_date_cell_labelled_date_of_birth_is_hidden(tmp_path):
    _birth_workbook(tmp_path / "form.xlsx")
    case = Redactor(name_model="off", vocabulary=common_words()).case(people="Tunde Adeyemi")
    out = case.document(tmp_path / "form.xlsx")
    texts = [t for _, t in out.segments]
    assert texts == ["Date of birth", "[DOB]", "DOB:", "[DOB]", "Birth date", "[DOB]", "Geburtsdatum", "[DOB]"] + [
        "Date signed",
        "03/11/2026",
    ]
    assert sum(r.counts.get("dob", 0) for r in out.reports) == 4


def test_the_same_date_of_birth_is_hidden_elsewhere_in_the_case(tmp_path):
    _birth_workbook(tmp_path / "form.xlsx")
    case = Redactor(name_model="off", vocabulary=common_words()).case(people="Tunde Adeyemi")
    case.document(tmp_path / "form.xlsx")
    out = str(case.redact("Seen 14/03/1985 at the branch; ref 14/03/19850 and 1/14/03/1985."))
    assert out == "Seen [DOB] at the branch; ref 14/03/19850 and 1/14/03/1985."


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        ("DOB 19850314", True),
        ("Date of birth: 14031985", True),
        ("DOB 14 03 1985", True),
        ("Date of birth 19851314", False),
        ("Reference 19850314", False),
        ("Account 14031985", False),
    ],
)
def test_eight_digit_dates_count_only_after_a_date_of_birth_cue(text, hidden):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case(people="Tunde Adeyemi").redact(text))
    assert ("[DOB]" in out) is hidden


def test_a_date_under_a_date_of_birth_column_is_hidden(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    from datetime import date

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Name", "Date of birth (DD/MM/YYYY)", "Joined"])
    ws.append(["Tunde Adeyemi", date(1985, 3, 14), date(2021, 6, 1)])
    ws.append(["Grace Mensah", date(1979, 11, 2), date(2022, 1, 5)])
    for row in (2, 3):
        for col in (2, 3):
            ws.cell(row, col).number_format = "dd/mm/yyyy"
    other = wb.create_sheet("Other")
    other["B1"] = date(1985, 3, 15)
    other["B1"].number_format = "dd/mm/yyyy"
    wb.save(tmp_path / "staff.xlsx")
    case = Redactor(name_model="off", vocabulary=common_words()).case(people="Tunde Adeyemi\nGrace Mensah")
    texts = [t for _, t in case.document(tmp_path / "staff.xlsx").segments]
    assert texts[4] == texts[7] == "[DOB]"
    assert texts[5] == "01/06/2021" and texts[8] == "05/01/2022" and texts[9] == "15/03/1985"


@pytest.mark.parametrize(
    "span", ["Kemi (Kay) Okafor", "Grace (née Price) Baker", "Kemi [Kay] Okafor", "Kemi (Kay Price) Okafor"]
)
def test_a_name_with_a_bracket_inside_is_hidden_on_both_sides_and_inside(span):
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    case._model = _TagsPattern(re.escape(span))
    words = re.findall(r"[A-Z][a-z]+", span)
    out = str(case.redact(f"{span} signed. Later {', '.join(words)} wrote."))
    assert out.startswith("[PERSON-1] signed.") and not any(w in out for w in words), out


def test_a_name_with_a_bracket_inside_is_the_words_around_the_bracket():
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    case._model = _TagsPattern(re.escape("Kemi (Kay) Okafor"))
    assert str(case.redact("Kemi (Kay) Okafor signed. kemi okafor wrote.")) == "[PERSON-1] signed. [PERSON-1] wrote."


@pytest.mark.parametrize(
    ("label", "fmt"),
    [
        ("Date Of Birth*", "dd/mm/yyyy"),
        ("Data di nascita", "dd/mm/yyyy"),
        ("Geboortedatum", "dd-mm-yyyy"),
        ("Data de nascimento", "dd/mm/yyyy"),
        ("DOB", "[$-F800]dddd, mmmm dd, yyyy"),
        ("DOB", "General"),
        ("DOB", 'yyyy"年"m"月"d"日"'),
        ("Director DOB", "dd/mm/yyyy"),
    ],
)
@pytest.mark.parametrize("layout", ["row", "column"])
def test_a_date_of_birth_cell_is_hidden_whatever_its_label_language_or_format(tmp_path, label, fmt, layout):
    openpyxl = pytest.importorskip("openpyxl")
    from datetime import date

    wb = openpyxl.Workbook()
    ws = wb.active
    at = "B1" if layout == "row" else "B2"
    if layout == "row":
        ws["A1"] = label
    else:
        ws["A1"], ws["B1"], ws["A2"] = "Name", label, "Tunde Adeyemi"
    ws[at] = date(1985, 3, 14)
    ws[at].number_format = fmt
    wb.save(tmp_path / "form.xlsx")
    case = Redactor(name_model="off", vocabulary=common_words()).case(people="Tunde Adeyemi")
    texts = [t for _, t in case.document(tmp_path / "form.xlsx").segments]
    assert texts[-1] == "[DOB]" and label in texts, texts


def test_a_date_of_birth_is_hidden_in_its_other_spellings_elsewhere_in_the_case(tmp_path):
    _birth_workbook(tmp_path / "form.xlsx")
    case = Redactor(name_model="off", vocabulary=common_words()).case(people="Tunde Adeyemi")
    case.document(tmp_path / "form.xlsx")
    out = str(case.redact("Seen 1985-03-14, 14 March 1985, March 14, 1985, 14.3.1985 and 3/14/1985. Paid 2021-06-01."))
    assert out == "Seen [DOB], [DOB], [DOB], [DOB] and [DOB]. Paid 2021-06-01."


def test_a_date_of_birth_in_a_csv_keeps_the_space_before_it():
    case = Redactor(name_model="off", vocabulary=common_words()).case(people="Tunde Adeyemi")
    out = str(case.redact('"Tunde Adeyemi", tunde@x.example, 14/03/1985, x\n'))
    assert out.rstrip() == '"[PERSON-1]", [EXTERNAL-1], [DOB], x'


@pytest.mark.parametrize("sheet_first", [True, False])
def test_a_date_of_birth_in_one_file_is_hidden_in_files_redacted_before_it(tmp_path, sheet_first):
    _birth_workbook(tmp_path / "form.xlsx")
    note = "Tunde Adeyemi, 14/03/1985, joined 09/01/2024. Also 1985-03-14 and 14 March 1985."
    (tmp_path / "note.txt").write_text(note)
    paths = [tmp_path / "form.xlsx", tmp_path / "note.txt"]
    paths = paths if sheet_first else paths[::-1]
    case = Redactor(name_model="off", vocabulary=common_words()).case(people="Tunde Adeyemi")
    case.prepare_documents(paths)
    note = next(case.document(p) for p in paths if p.suffix == ".txt").segments[0][1]
    assert note == "[PERSON-1], [DOB], joined 09/01/2024. Also [DOB] and [DOB]."


def test_a_date_of_birth_after_a_cue_is_hidden_wherever_the_case_writes_it(tmp_path):
    (tmp_path / "a.txt").write_text("Seen on 1985-03-14 and 31/02/1985.")
    (tmp_path / "b.txt").write_text("Tunde Adeyemi, DOB: 14/03/1985. DOB: 31/02/1985.")
    paths = [tmp_path / "a.txt", tmp_path / "b.txt"]
    case = Redactor(name_model="off", vocabulary=common_words()).case(people="Tunde Adeyemi")
    case.prepare_documents(paths)
    a, b = (case.document(p).segments[0][1] for p in paths)
    # a value after a cue is [DOB] even when it isn't a date that exists, but only a date that exists spreads
    assert a == "Seen on [DOB] and 31/02/1985." and b == "[PERSON-1], DOB [DOB]. DOB [DOB]."


def test_a_csv_date_with_no_header_needs_a_date_that_exists():
    case = Redactor(name_model="off", vocabulary=common_words()).case(people="Tunde Adeyemi")
    out = str(case.redact('"Tunde Adeyemi", tunde@x.example, 31/02/1985, x\n'))
    assert out.rstrip() == '"[PERSON-1]", [EXTERNAL-1], 31/02/1985, x'


@pytest.mark.parametrize(
    "text", ["At 2024-03-14 10:30.", "Logged 2026-11-03 09:30:00.", "On 14-03-2024 9:05 we called."]
)
def test_a_date_and_its_hour_are_not_a_phone_number(text):
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    assert str(case.redact(text)) == text


def test_a_file_changed_after_it_was_prepared_is_read_again(tmp_path):
    path = tmp_path / "note.txt"
    path.write_text("First note.")
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    case.prepare_documents([path])
    path.write_text("Second note, longer.")
    assert case.document(path).segments[0][1] == "Second note, longer."


class _TagsCompanies:
    """A stand-in model that tags each company-shaped phrase ending in Payments as an organisation."""

    def spans(self, text, orgs=False):
        return [ner.Span(m.start(), m.end(), "org", 0.99) for m in re.finditer(r"(?:[A-Z]\w+ )+Payments", text)]


@pytest.mark.parametrize(
    ("text", "words"),
    [("Heron Tembo Payments sent the pack.", ["Heron"]), ("Temmbo Heron Payments sent the docs.", ["Temmbo", "Heron"])],
)
def test_a_company_with_a_merchant_word_is_the_merchant_whatever_its_order_or_spelling(text, words):
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Tembo Heron Payments Ltd")
    case._model = _TagsCompanies()
    out = str(case.redact(text))
    assert "[MERCHANT]" in out and not any(w in out for w in words), out


def test_a_company_with_no_merchant_word_stays_readable():
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Tembo Heron Payments Ltd")
    case._model = _TagsCompanies()
    assert str(case.redact("Zorvane Payments sent the pack.")) == "Zorvane Payments sent the pack."


class _TagsOrgs:
    """A stand-in model that tags each run of capitalised words before "sent" as an organisation."""

    def spans(self, text, orgs=False):
        return [ner.Span(m.start(), m.end(), "org", 0.99) for m in re.finditer(r"(?:[A-Z]\w+ ?)+(?= sent)", text)]


@pytest.mark.parametrize("text", ["Heron Tembo Payments sent it.", "Heron Logistics sent it."])
def test_an_organisation_with_a_merchant_word_is_the_merchant_at_the_start_of_a_sentence(text):
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Tembo Heron Payments Ltd")
    case._model = _TagsOrgs()
    assert str(case.redact(text)) == "[MERCHANT] sent it."


class _TagsAllOrgs:
    """A stand-in model that tags each of the given phrases as an organisation."""

    def __init__(self, *phrases):
        self.phrases = phrases

    def spans(self, text, orgs=False):
        found = re.finditer("|".join(map(re.escape, self.phrases)), text)
        return [ner.Span(m.start(), m.end(), "org", 0.99) for m in found]


def test_a_company_taken_for_the_merchant_never_brings_in_another():
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Tembo Heron Payments Ltd")
    case._model = _TagsAllOrgs("Heron Logistics", "Harbour Logistics", "Harbour Bank")
    out = str(case.redact("Heron Logistics shipped. Harbour Logistics shipped. Harbour Bank paid."))
    assert out.startswith("[MERCHANT] shipped.") and out.count("[MERCHANT]") == 1, out


def test_a_merchant_named_for_its_kind_never_takes_in_other_companies_of_that_kind():
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Tembo Bank Ltd")
    case._model = _TagsAllOrgs("Quillmark Bank", "Tembo Bank")
    assert str(case.redact("Quillmark Bank paid. Tembo Bank paid.")) == "Quillmark Bank paid. [MERCHANT] paid."


def test_only_the_cases_own_merchant_gives_the_words_a_company_is_taken_for_it_by():
    redactor = Redactor(name_model="off", vocabulary=common_words(), names="merchant: Harbour Freight Services")
    case = redactor.case(merchant="Tembo Heron Payments Ltd")
    assert case._run.merchant_words == {"tembo", "heron"}


@pytest.mark.parametrize(
    "text, gone",
    [
        ("See heronpay.ee and heronpay.co.uk.", ("heronpay",)),
        ("Site: saar-ehitus.ee, owner Aino Saar", ("saar", "ehitus")),
        ("Ask Lukas Varnas at varnas-prekyba.lt today", ("varnas",)),
        ("Paid via chiamaka-obi.ng, see CHIAMAKA-OBI.NG", ("chiamaka", "CHIAMAKA")),
        ("Profile at oduya.ng/in/chidi-oduya-21", ("oduya", "chidi")),
        ("See Tembopay.ng and TemboPay.ng for terms.", ("Tembo",)),
        ("Tembopay.ng is live, and so is Saar-Ehitus.ee", ("Tembo", "Saar", "Ehitus")),
    ],
)
def test_a_bare_domain_on_any_country_ending_is_redacted_whole(text, gone):
    case = Redactor(name_model="off", vocabulary=common_words()).case(people="Aino Saar\nLukas Varnas")
    out = case.redact(text)
    for part in gone:
        assert part not in out


def test_a_two_letter_ending_in_mixed_case_is_not_a_domain():
    # a missing space after a full stop, or an abbreviation, isn't a website
    text = "That was the end.So we went, e.g. on foot, under U.S. rules."
    assert Redactor(name_model="off", vocabulary=common_words()).case().redact(text) == text


def test_a_path_on_a_country_ending_stops_at_its_query():
    out = Redactor(name_model="off", vocabulary=common_words()).case().redact("Chat: wa.me/4915112345678?text=hello")
    assert "4915112345678" not in out and out.endswith("?text=hello")


def test_an_alias_of_the_case_gives_words_a_found_company_is_taken_for_the_merchant_by():
    # the Salesforce account name differs from the trading name the text uses
    case = Redactor(name_model="off", vocabulary=common_words()).case(
        merchant="Zorvik Ltd", aliases=["Heron Kestrel Payments"]
    )
    case._model = _TagsAllOrgs("Kestrel Heron Payments", "Heron Logistics")
    out = str(case.redact("Kestrel Heron Payments sent it. Heron Logistics sent it. We asked Kestrel Heron Payments."))
    assert out == "[MERCHANT] sent it. [MERCHANT] sent it. We asked [MERCHANT].", out
    # with no model, the alias is still hidden as the merchant, as written
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Zorvik", aliases="Heron Kestrel Pay")
    assert case.redact("Paid by Heron Kestrel Pay.") == "Paid by [MERCHANT]."


def test_a_merchant_line_among_the_people_gives_no_merchant_words():
    # such a line can name another company the case's records hold, so its words don't make found companies merchants
    case = Redactor(name_model="off", vocabulary=common_words()).case(
        merchant="Zorvik Ltd", people="merchant: Heron Kestrel Payments"
    )
    assert case._run.merchant_words == {"zorvik"}
    assert "[MERCHANT]" in case.redact("Heron Kestrel Payments sent it.")


@pytest.mark.parametrize(
    "text, gone",
    [
        # an invisible character inside a merchant word
        ("Paid by Wr​on Kestrel Payments Ltd today.", ("Wr​on", "Wron", "Kestrel")),
        # a Cyrillic letter standing in for a Latin one, in the name and in an email
        ("Paid by Wrоn Kestrel Payments Ltd today.", ("Wrоn", "Kestrel")),
        ("Mail ops＠wrоnkestrel.com today.", ("wrоnkestrel", "wronkestrel")),
        # fullwidth letters, which fold to ordinary ones
        ("See ｗｒｏｎｋｅｓｔｒｅｌ.ｎｇ for terms.", ("ｗｒ", "wronkestrel", "ｎｇ", ".ng")),
    ],
)
def test_hidden_characters_and_lookalike_letters_never_let_a_name_through(text, gone):
    out = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Wron Kestrel Payments Ltd").redact(text)
    for part in gone:
        assert part not in out, out
    assert re.search(r"\[[A-Z]+(?:-\d+)?\] (?:today|for terms)\.$", out), out


def _brand_case(**kw):
    return Redactor(name_model="off", vocabulary=common_words()).case(merchant="Tamm Holdings OU", **kw)


@pytest.mark.parametrize(
    "text",
    [
        # the brand only in the domain the merchant's contact writes from, a subdomain and a registry's level too
        "From: Kadri Saar <kadri@mail.wrenly.co.uk>\nWRENLY signed, and Wrenly's terms apply.",
        # the brand only in the merchant's site
        "Website: wrenly.ee\nWRENLY signed, and Wrenly's terms apply.",
        "Our site is wrenly.ee. WRENLY signed, and Wrenly's terms apply.",
    ],
)
def test_the_merchants_brand_is_learned_from_its_email_domain_or_site(text):
    case = _brand_case(people="Kadri Saar")
    case.prepare([text])
    out = str(case.redact(text))
    assert "wrenly" not in out.lower() and out.count("[MERCHANT]") == 2, out
    assert case._run.why["merchant.brand_from_domain"] == 1


def test_a_brand_glued_from_two_words_is_hidden_spaced_too():
    text = "From: Aino Kask <aino@wrenpay.ee>\nWren Pay signed, and so did WREN PAY."
    case = _brand_case(people="Aino Kask")
    case.prepare([text])
    out = str(case.redact(text))
    assert "Wren" not in out and "WREN" not in out, out


def test_a_company_with_the_learned_brand_in_it_is_the_merchant():
    # the brand learned from the first document's sender makes the company the model finds in the second the merchant
    docs = ["From: Kadri Saar <kadri@wrenly.ee>\nSee the file.", "Logistics Wrenly shipped it."]
    case = _brand_case(people="Kadri Saar")
    case._model = _TagsAllOrgs("Logistics Wrenly")
    case.prepare(docs)
    assert str(case.redact(docs[1])) == "[MERCHANT] shipped it."


def test_a_website_given_as_an_alias_gives_its_brand():
    case = _brand_case(aliases=["wrenly.ee"])
    case._model = _TagsAllOrgs("Wrenly Logistics")
    assert str(case.redact("Wrenly Logistics shipped. Wrenly signed.")) == "[MERCHANT] shipped. [MERCHANT] signed."


def test_a_free_mailbox_or_a_dictionary_word_is_never_taken_for_a_brand():
    text = "From: Kadri Saar <kadri@gmail.com>\nWebsite: policy.ee\nOur screening policy applies to Gmail users."
    case = _brand_case(people="Kadri Saar")
    case.prepare([text])
    out = str(case.redact(text))
    assert "screening policy applies to Gmail users" in out, out
    assert case._run.why["merchant.brand_from_domain"] == 0


def test_a_brand_with_a_plain_ending_is_a_word_but_one_that_only_drops_ly_is_a_brand():
    from redact.engine import domain_brand, plain_word, usable_brand

    assert domain_brand("mail.wrenly.co.uk") == "wrenly" and domain_brand("wrenly.ee") == "wrenly"
    assert plain_word("screened") and plain_word("payments") and not plain_word("wrenly")
    assert usable_brand("wrenly") and not usable_brand("gmail") and not usable_brand("pay")


@pytest.mark.parametrize(
    "text, providers",
    [
        ("Visa Zed Quillfeather paid.", ()),
        ("Stripe Ama Owusu refunded it.", ()),
        ("Okta Zed Quillfeather approves.", ("Okta",)),
        ("Salesforce Zed Quillfeather owns it.", ("Salesforce",)),
        ("Visa Ifeoma Adeyemi-Clarke paid.", ()),
        ("Ifeoma Adeyemi-Clarke paid, and Ifeoma Adeyemi-Clarke left.", ()),
    ],
)
def test_a_name_after_a_kept_word_is_still_a_name(text, providers):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case(providers=providers).redact(text))
    for part in ("Quillfeather", "Owusu", "Adeyemi", "Clarke", "Ifeoma", "Zed", "Ama"):
        assert part not in out, out
    assert "[PERSON-1]" in out and "[PERSON-2]" not in out, out


def test_a_name_the_model_tags_with_a_kept_word_in_front_is_split_from_it():
    for text, phrase in (
        ("Paid via Stripe Owusu today.", "Stripe Owusu"),
        ("Paid via Visa Ifeoma Adeyemi-Clarke today.", "Visa Ifeoma Adeyemi-Clarke"),
    ):
        case = Redactor(name_model="off", vocabulary=common_words()).case()
        case._model = _TagsAllOrgs(phrase)
        out = str(case.redact(text))
        assert out.startswith("Paid via ") and out.endswith(" [PERSON-1] today."), out


def test_a_kept_company_with_its_product_or_a_kind_word_stays_readable():
    text = "We pay out with Visa Direct and Stripe Radar, and Bank Negara Malaysia supervises it."
    case = Redactor(name_model="off", vocabulary=common_words()).case(providers=["Okta"])
    out = str(case.redact(text + " Okta Verify signs in."))
    assert "Visa Direct" in out and "Stripe Radar" in out and "Okta Verify" in out and "[PERSON" not in out, out


def test_a_plural_in_ies_is_an_ordinary_word_but_a_surname_like_one_is_not():
    from redact.engine import known_word

    assert known_word("policies") and known_word("entities") and known_word("parties")
    assert not known_word("davies") and not known_word("humphries")
    out = Redactor(name_model="off", vocabulary=common_words()).case().redact("Ask Owen Davies about our Policies.")
    assert "Davies" not in out and "Policies" in out, out


@pytest.mark.parametrize("people", ["Rowan Summers\nWill Grant", "director: Rowan Summers\ndirector: Will Grant"])
@pytest.mark.parametrize(
    "text", ["rowan summers confirmed it.", "Rowan summers confirmed it.", "summers, rowan confirmed it."]
)
def test_a_listed_persons_whole_name_is_hidden_in_any_case_and_order(people, text):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case(people=people).redact(text)).lower()
    assert "rowan" not in out and "summers" not in out and "[person-1] confirmed it." in out, out


@pytest.mark.parametrize("people", ["Will Grant\nGrace Hope", "director: Will Grant\ndirector: Grace Hope"])
def test_a_listed_name_made_of_ordinary_words_is_hidden_whole_in_any_case(people):
    text = "will grant signed it. grace hope agreed. We will pay. The grace period is due. Will Grant left."
    out = str(Redactor(name_model="off", vocabulary=common_words()).case(people=people).redact(text))
    assert out == "[PERSON-1] signed it. [PERSON-2] agreed. We will pay. The grace period is due. [PERSON-1] left.", out


def test_a_listed_lone_word_name_keeps_its_case():
    out = str(
        Redactor(name_model="off", vocabulary=common_words())
        .case(people="Summers")
        .redact("Long summers. Summers signed.")
    )
    assert out == "Long summers. [PERSON-1] signed.", out


@pytest.mark.parametrize(
    "text",
    [
        "Northwind Pay Zed Quillfeather approved it.",
        "Sent by Northwind Pay Ama Owusu today.",
        "Northwind Pay Owusu signed.",
    ],
)
def test_a_name_after_a_given_provider_of_two_words_is_hidden(text):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case(providers=["Northwind Pay"]).redact(text))
    assert not any(w in out for w in ("Zed", "Quillfeather", "Ama", "Owusu")), out
    assert "Northwind Pay [PERSON-1]" in out, out


def test_a_kept_lead_stops_at_a_bodys_acronym_and_leaves_the_last_word():
    from redact.engine import kept_lead

    assert kept_lead("PRA Okafor", {"pra"}) == ("", "PRA Okafor")
    assert kept_lead("Visa Stripe", {"visa", "stripe"}) == ("Visa", "Stripe")
    assert kept_lead("Northwind Pay Owusu", {"northwind pay"}) == ("Northwind Pay", "Owusu")
    assert kept_lead("Northwind Pay", {"northwind pay"}) == ("", "Northwind Pay")


@pytest.mark.parametrize(
    "text", ["Paid with Northwind  Pay Zed Quillfeather today.", "Paid with Northwind\nPay Zed Quillfeather today."]
)
def test_a_kept_lead_split_by_extra_spaces_or_a_line_break_is_found(text):
    case = Redactor(name_model="off", vocabulary=common_words()).case(providers=["Northwind Pay"])
    case._model = _TagsAllOrgs(text[10 : text.index(" today")])
    out = str(case.redact(text))
    assert out.startswith("Paid with Northwind") and out.endswith(" today."), out
    if "\n" not in text:
        assert "Quillfeather" not in out, out


def test_one_word_the_model_tags_as_an_organisation_is_no_one_without_a_kept_lead():
    case = Redactor(name_model="off", vocabulary=common_words()).case()
    case._model = _TagsAllOrgs("Kessit")
    assert str(case.redact("The parcel went with Kessit today.")) == "The parcel went with Kessit today."


@pytest.mark.parametrize(
    "text",
    [
        "On Monday Ama Owusu approved the account.",
        "In March Zed Quillfeather sent the file.",
        "Since January Tobias Lindqvist has owned it.",
    ],
)
def test_a_name_after_a_day_or_a_month_is_hidden(text):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text))
    assert not any(w in out for w in ("Ama", "Owusu", "Zed", "Quillfeather", "Tobias", "Lindqvist")), out
    assert re.search(r"(?:Monday|March|January) \[PERSON-1\]", out), out


def test_a_day_or_a_month_leaves_a_one_word_rest_as_part_of_the_name():
    from redact.engine import kept_lead

    assert kept_lead("Monday Ama Owusu") == ("Monday", "Ama Owusu")
    assert kept_lead("June Carter") == ("", "June Carter")
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact("On Monday the team met in March."))
    assert out == "On Monday the team met in March.", out


@pytest.mark.parametrize(
    "text",
    ["ZED QUILLFEATHER paid.", "Paid by ZED QUILLFEATHER today.", "VISA ZED QUILLFEATHER paid.", "Signed: AMA OWUSU"],
)
def test_a_name_in_capitals_is_hidden(text):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text))
    assert not any(w in out for w in ("ZED", "QUILLFEATHER", "AMA", "OWUSU")) and "[PERSON-1]" in out, out


@pytest.mark.parametrize(
    "text",
    [
        "ANNUAL AML POLICY\nMASTERCARD SECURECODE PROGRAMME",
        "REF: INV ABC XYZ 1234",
        "We host on AWS EKS in the EU.",
        "Use the GBP EUR USD accounts.",
        "WE WILL PAY THE INVOICE NEXT WEEK.",
        "Ref: QUILLFEATHER ABC DEF GHI JKL sent",
    ],
)
def test_capitals_in_a_heading_an_acronym_or_a_long_run_stay(text):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text))
    assert out == text, out


def test_a_name_in_capitals_is_suspected_as_written_and_ordinary_words_in_capitals_are_not():
    from redact.engine import residual_candidates

    run = Redactor(name_model="off", vocabulary=common_words()).case()._run
    assert dict(residual_candidates("Paid by ZED QUILLFEATHER today.", run)) == {"ZED QUILLFEATHER": 1}
    for text in ["Please READ CAREFULLY now.", "The ANNUAL BUDGET is attached.", "We SHIPPED ORDERS today."]:
        assert not residual_candidates(text, run), text


@pytest.mark.parametrize(
    "line, name",
    [
        ("director: Rowan Summers", "Rowan Summers"),
        ("Rowan Summers: director", "Rowan Summers"),
        ("UBO (25%): Rowan Summers", "Rowan Summers"),
        ("Owner - Rowan Summers", "Rowan Summers"),
        ("Head of Compliance – Ama Owusu", "Ama Owusu"),
        ("Ama Owusu (UBO, 30%)", "Ama Owusu"),
        ("director: Rowan Summers (25%)", "Rowan Summers"),
        # a role on both sides: the line as written
        ("director: compliance officer", "director: compliance officer"),
        # no role on either side: a label before a colon leads the name, and a line without one is as written
        ("Name: Rowan Summers", "Rowan Summers"),
        ("Account holder: Rowan Summers", "Rowan Summers"),
        ("Main contact: Ama Owusu", "Ama Owusu"),
        ("Ama Owusu - Mensah", "Ama Owusu"),
        ("Okafor: approved", "Okafor"),
        ("Kemi: 30%", "Kemi"),
        ("Ifeoma Okafor: approved", "Ifeoma Okafor"),
        ("Rowan Summers: uk resident", "Rowan Summers"),
        ("Introducer: Rowan Summers", "Rowan Summers"),
        ("Rowan Summers: Lagos", "Rowan Summers"),
        ("Rowan Summers: 30%", "Rowan Summers"),
        ("Signed by: Ama Owusu", "Ama Owusu"),
        ("Ama Owusu (née Mensah)", "Ama Owusu (née Mensah)"),
        ("Rowan Summers", "Rowan Summers"),
    ],
)
def test_a_role_line_lists_the_side_that_isnt_a_role(line, name):
    from redact.engine import role_line_name

    assert role_line_name(line) == name


def test_a_line_with_a_name_on_either_side_of_a_colon_lists_both():
    from redact.engine import role_line_names

    assert role_line_names("Rowan Summers: UK resident") == ["Rowan Summers", "UK resident"]
    assert role_line_names("Zed Quillfeather: Ama Owusu") == ["Zed Quillfeather", "Ama Owusu"]
    assert role_line_names("Rowan Summers: Lagos") == ["Rowan Summers"]
    assert role_line_names("Rowan Summers: final approval") == ["Rowan Summers", "final approval"]
    assert role_line_names("Introducer: rowan summers") == ["Introducer", "rowan summers"]
    assert role_line_names("Ama Owusu - Mensah") == ["Ama Owusu", "Mensah"]
    assert role_line_names("Rowan Summers - Lagos") == ["Rowan Summers", "Lagos"]
    assert role_line_names("Okafor: Lagos") == ["Okafor", "Lagos"]
    assert role_line_names("Okafor: approved") == ["Okafor"]


@pytest.mark.parametrize(
    "people, text",
    [
        ("Rowan Summers: UK resident", "rowan summers lives in the UK. Rowan Summers signed."),
        ("Rowan Summers - Lagos", "Rowan Summers moved. rowan summers signed."),
        ("Okafor: approved", "Okafor signed. okafor agreed."),
        ("Ama Owusu - Mensah", "Ama Mensah signed. Ama Owusu agreed."),
        ("Zed Quillfeather: Ama Owusu", "ama owusu signed. Zed Quillfeather agreed."),
        ("Introducer: rowan summers", "rowan summers signed."),
        ("Guarantor: kemi okafor", "kemi okafor signed. Kemi Okafor agreed."),
    ],
)
def test_every_name_in_a_people_line_is_hidden(people, text):
    case = Redactor(name_model="off", vocabulary=common_words()).case(people=people)
    out = str(case.redact(text))
    assert not any(w in out.lower() for w in ("rowan", "summers", "okafor", "owusu", "mensah")), out


@pytest.mark.parametrize("people", ["Rowan Summers: director", "UBO (25%): Rowan Summers", "Rowan Summers (UBO, 30%)"])
def test_a_person_from_a_role_line_is_hidden_in_any_case_and_the_role_stays(people):
    case = Redactor(name_model="off", vocabulary=common_words()).case(people=people)
    out = str(case.redact("rowan summers confirmed. The director agreed."))
    assert out == "[PERSON-1] confirmed. The director agreed.", out


@pytest.mark.parametrize(
    "text",
    [
        "ANNUAL AML POLICY\nZED QUILLFEATHER\nHEAD OF COMPLIANCE",
        "PAYMENT SENT VIA VISA ZED QUILLFEATHER TODAY",
        "SIGNED BY TOBIAS LINDQVIST ON 3 MARCH",
    ],
)
def test_a_name_in_a_line_in_capitals_is_hidden(text):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text))
    assert not any(w in out for w in ("ZED", "QUILLFEATHER", "TOBIAS", "LINDQVIST")) and "[PERSON-1]" in out, out
    assert "AML POLICY" in out or "VIA VISA" in out or "SIGNED BY" in out, out


@pytest.mark.parametrize(
    "text, out",
    [
        ("Sent to Adaeze April Okonkwo today.", "Sent to [PERSON-1] today."),
        ("Zed June Quillfeather approved.", "[PERSON-1] approved."),
        ("The Quarterly March Review is due.", "The Quarterly March Review is due."),
    ],
)
def test_a_month_between_two_names_is_a_middle_name(text, out):
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == out


@pytest.mark.parametrize(
    "text, kw, stays",
    [
        ("From: Tax Office <info@hmrc.gov.uk>\nHMRC wrote.", {"regulators": ["HMRC"]}, "HMRC wrote."),
        (
            "From: Ops <ops＠barclays.co.uk>\nBarclays Bank UK PLC replied.",
            {"institutions": ["Barclays Bank UK PLC"]},
            "Barclays Bank UK PLC",
        ),
        ("From: Help <support@stripe.com>\nStripe replied.", {}, "Stripe replied."),
        # a public body with nothing given, and a vendor's domain the app reads
        ("From: Tax Office <info@hmrc.gov.uk>\nHmrc wrote.", {}, "Hmrc wrote."),
        ("From: Alerts <alerts@maxmind.com>\nMaxmind flagged it.", {}, "Maxmind flagged it."),
    ],
)
def test_a_third_partys_domain_never_becomes_the_merchant(text, kw, stays):
    out = str(
        Redactor(name_model="off", vocabulary=common_words()).case(merchant="Tamm Holdings OU", **kw).redact(text)
    )
    assert "[MERCHANT]" not in out and stays in out, out


def test_the_brand_comes_from_the_merchants_own_address_or_site_only():
    red = Redactor(name_model="off", vocabulary=common_words())
    # a provider written to isn't the brand; the record's own site or contact email is
    out = str(red.case(merchant="Tamm Holdings OU").redact("To: Help <support@stripe.com>\nStripe Radar is on."))
    assert "Stripe Radar is on." in out and "[MERCHANT]" not in out, out
    for site in ["wrenpay.ee", "ops@wrenpay.ee"]:
        out = str(red.case(merchant="Tamm Holdings OU", sites=[site]).redact("Wren Pay signed."))
        assert out == "[MERCHANT] signed.", out


def test_a_site_cue_counts_only_right_before_the_domain():
    red = Redactor(name_model="off", vocabulary=common_words())
    assert "[MERCHANT] signed" in str(red.case().redact("Website: wrenpay.ee\nWren Pay signed."))
    out = str(red.case().redact("The site audit went to wrenpay.ee today.\nWren Pay signed."))
    assert "Wren Pay signed." in out, out


def test_a_short_domain_label_is_no_brand():
    out = str(Redactor(name_model="off", vocabulary=common_words()).case(sites=["zkq.ee"]).redact("Zkq signed."))
    assert out == "Zkq signed.", out


def test_a_domain_written_to_gives_no_brand_for_the_company_the_model_finds():
    docs = ["To: Kadri Saar <kadri@wrenly.ee>\nSee the file.", "Logistics Wrenly shipped it."]
    case = _brand_case(people="Kadri Saar")
    case._model = _TagsAllOrgs("Logistics Wrenly")
    case.prepare(docs)
    assert str(case.redact(docs[1])) == "Logistics [MERCHANT] shipped it."


def test_a_given_names_distinctive_first_word_alone_is_that_name():
    case = Redactor(name_model="off", vocabulary=common_words()).case(
        institutions=["Barclays Bank UK PLC", "First Direct"]
    )
    case._model = _TagsPattern(r"\bBarclays\b")
    out = str(case.redact("Barclays confirms it. First, sign here."))
    assert out == "Barclays confirms it. First, sign here.", out
    assert "barclays" in case._run.keep and "first" not in case._run.keep


def test_a_given_names_first_word_of_two_letters_isnt_kept_alone():
    case = Redactor(name_model="off", vocabulary=common_words()).case(institutions=["Qz Zorvane Capital"])
    assert "qz" not in case._run.keep and "qz zorvane capital" in case._run.keep


@pytest.mark.parametrize(
    "texts, out",
    [
        (["From: Kadri <kadri@bankvora.ee>\nBankvora ships on Monday."], "[MERCHANT] ships on Monday."),
        (["Bankvora ships on Monday."], "[MERCHANT] ships on Monday."),
        # a brand ending in "bank" from the merchant's own sender line too: a bank turned [MERCHANT] is safe
        (["From: Desk <desk@snackbank.ee>\nSnackbank ships on Monday."], "[MERCHANT] ships on Monday."),
        (["From: Desk <desk@bank-zorvane.ee>\nZorvane ships on Monday."], "[MERCHANT] ships on Monday."),
    ],
)
def test_a_brand_with_bank_in_it_from_the_merchants_own_address_is_the_merchants(texts, out):
    case = Redactor(name_model="off", vocabulary=common_words()).case(
        merchant="Tamm Holdings OU", sites=["bankvora.ee"] if "From" not in texts[0] else ()
    )
    case.prepare(texts)
    assert str(case.redact(texts[0])).splitlines()[-1] == out


@pytest.mark.parametrize(
    "kw, text",
    [
        (
            {"institutions": ["Adeyemi Trust Bank"]},
            "Signed by Kemi Adeyemi. Later Adeyemi Trust Bank wrote, and Adeyemi.",
        ),
        ({"providers": ["Owusu Payments Ltd"]}, "Kemi Owusu signed. Owusu Payments Ltd paid."),
        ({"providers": ["Owusu Payments Ltd"]}, "Grace Owusu signed."),
        ({"institutions": ["Adeyemi Trust Bank"], "people": "Kemi Adeyemi"}, "Adeyemi signed it. adeyemi agreed."),
        ({"institutions": ["Adeyemi Trust Bank"]}, "Signed by Ifeoma Adeyemi-Clarke and Adeyemi."),
        ({"institutions": ["Adeyemi Trust Bank"], "people": "Ifeoma Adeyemi-Clarke"}, "Adeyemi signed it."),
        ({"people": "Ifeoma Adeyemi-Clarke"}, "Clarke signed it. Adeyemi agreed."),
        # a half written without its accent too
        ({"people": "Ifeoma Adéyemi-Clarke"}, "Adeyemi agreed."),
    ],
)
def test_a_person_beats_a_given_names_word_they_share(kw, text):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case(**kw).redact(text))
    assert "Adeyemi" not in out and "Owusu" not in out, out


@pytest.mark.parametrize("given", ["Owusu Payments Ltd", "Northwind Owusu Payments"])
def test_a_given_names_word_the_model_finds_after_a_first_name_is_the_surname(given):
    case = Redactor(name_model="off", vocabulary=common_words()).case(providers=[given])
    case._model = _TagsPattern(r"Ama Owusu")
    out = str(case.redact("Ama Owusu signed."))
    assert out == "[PERSON-1] signed.", out


def test_a_bank_written_to_from_another_address_never_becomes_the_merchant():
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Tamm Holdings OU")
    out = str(case.redact("We wrote to desk@harbourbank.ee. Harbourbank replied."))
    assert "[MERCHANT]" not in out and "Harbourbank replied." in out, out


def test_a_given_names_first_word_before_a_name_the_model_finds_stays_out_of_it():
    case = Redactor(name_model="off", vocabulary=common_words()).case(institutions=["Barclays Bank UK PLC"])
    case._model = _TagsPattern(r"Barclays Zed Quillfeather")
    out = str(case.redact("Barclays Zed Quillfeather signed."))
    assert out == "Barclays [PERSON-1] signed.", out


def test_a_site_the_record_gives_is_the_merchants_even_when_it_ends_in_bank():
    case = Redactor(name_model="off", vocabulary=common_words()).case(
        merchant="Tamm Holdings OU", sites=["snackbank.ee"]
    )
    assert str(case.redact("Snackbank ships on Monday.")) == "[MERCHANT] ships on Monday."


def test_a_word_the_caller_keeps_stays_kept_when_a_given_name_starts_with_it():
    case = Redactor(name_model="off", vocabulary=common_words(), keep="Zorvane").case(institutions=["Zorvane Bank"])
    out = str(case.redact("Tom Zorvane signed. Zorvane wrote."))
    assert out.endswith(" Zorvane wrote."), out


def test_a_given_names_first_word_hides_as_that_name_where_its_type_is_hidden():
    r = Redactor(name_model="off", vocabulary=common_words())
    text = "Barclays Bank UK PLC holds it. Barclays wrote. BARCLAYS agreed. First, sign. See barclays.co.uk now."
    given = {"institutions": ["Barclays Bank UK PLC", "First Direct"]}
    out = str(r.case(hide="institution", **given).redact(text))
    assert out.startswith("[INSTITUTION-1] holds it. [INSTITUTION-1] wrote. [INSTITUTION-1] agreed. First, sign."), out
    assert "[INSTITUTION-1].co.uk" not in out, out
    assert str(r.case(**given).redact(text)).startswith(text.split(" See")[0]), out
    kept = Redactor(name_model="off", vocabulary=common_words(), keep="barclays.co.uk")
    out = str(kept.case(hide="institution", **given).redact("See barclays.co.uk. Barclays wrote."))
    assert out == "See barclays.co.uk. [INSTITUTION-1] wrote.", out


def test_a_given_name_after_an_ordinary_word_stays():
    case = Redactor(name_model="off", vocabulary=common_words()).case(institutions=["Barclays Bank UK PLC"])
    text = "Ask Barclays. Contact Barclays Bank. Barclays wrote."
    assert str(case.redact(text)) == text


@pytest.mark.parametrize(
    "text",
    [
        "Our contact is IFEOMA ADEYEMI-CLARKE.",
        "Our contact is Ifeoma ADEYEMI-CLARKE.",
        "Our contact is Ifeoma Adeyemi-CLARKE.",
        "Our contact is ADEYEMI-CLARKE.",
        "Our contact is ZED QUILLFEATHER-HALE.",
    ],
)
def test_a_double_barrelled_surname_in_capitals_goes_whole(text):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text))
    assert out == "Our contact is [PERSON-1].", out


def test_a_hyphenated_word_in_capitals_that_isnt_a_name_stays():
    text = "The CROSS-BORDER fee and the KYC-AML check apply."
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == text


@pytest.mark.parametrize(
    "text, out",
    [
        ("On Monday April Rowan-Hale approved the file.", "On Monday [PERSON-1] approved the file."),
        ("On Monday Rowan-Hale signed.", "On Monday [PERSON-1] signed."),
        ("On Monday May Quillfeather signed.", "On Monday [PERSON-1] signed."),
        ("In April the team met.", "In April the team met."),
    ],
)
def test_a_month_before_a_name_is_its_first_name_and_a_day_never_is(text, out):
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == out


def test_a_listed_word_inside_a_double_barrelled_name_takes_all_of_it():
    case = Redactor(name_model="off", vocabulary=common_words()).case(people="Rowan Summers")
    out = str(case.redact("Rowan Summers asked. Then Rowan-Hale answered."))
    assert "Hale" not in out and "Rowan" not in out and "]-" not in out, out


def test_a_listed_word_after_a_hyphen_takes_the_part_before_it_too():
    case = Redactor(name_model="off", vocabulary=common_words()).case(people="Rowan Summers")
    out = str(case.redact("Rowan Summers asked. Then Hale-Rowan answered."))
    assert "Hale" not in out and "Rowan" not in out and "-[" not in out, out


@pytest.mark.parametrize(
    "text, out",
    [
        ("We wrote to the FCA Zed Quillfeather about it.", "We wrote to the FCA [PERSON-1] about it."),
        ("Per HMRC Ama Owusu signed.", "Per HMRC [PERSON-1] signed."),
        ("The PRA OKAFOR file.", "The [PERSON-1] file."),
        ("Per HMRC KEMI OKAFOR signed.", "Per HMRC [PERSON-1] signed."),
        ("We wrote to the FCA Zed QUILLFEATHER today.", "We wrote to the FCA [PERSON-1] today."),
    ],
)
def test_a_bodys_acronym_before_a_name_stays_out_of_it(text, out):
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == out


@pytest.mark.parametrize(
    "text",
    [
        "Politique LCB-FT\nLa présente politique décrit le dispositif du groupe.",
        "Beleid AML-CFT\nDit beleid beschrijft.",
        "Manuale AML\nIl manuale descrive.",
        "Politique KYC\nLa politique KYC décrit.",
        "Rapport LCB-FT annuel\nLe rapport décrit.",
        "Richtlinie GwG\nDiese Richtlinie gilt.",
        "Richtlinie GwG-KYC\nDiese Richtlinie beschreibt das Verfahren.",
        "Cette Politique s'applique. Questo Manuale descrive.",
    ],
)
def test_a_title_and_its_acronym_stay(text):
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == text


@pytest.mark.parametrize(
    "text, out",
    [
        ("Zed QUILLFEATHER\nPlease ask quillfeather today.", "[PERSON-1]\nPlease ask [PERSON-1] today."),
        ("Zed QUILLFEATHER\nThe Quillfeather file.", "[PERSON-1]\nThe [PERSON-1] file."),
        ("Zed QUILLFEATHER\nThe quillfeather tool runs.", "[PERSON-1]\nThe [PERSON-1] tool runs."),
        ("Ifeoma ANTIBLANCHIMENT\nThe ifeoma tool runs.", "[PERSON-1]\nThe [PERSON-1] tool runs."),
        ("Politique ANTIBLANCHIMENT\nLa politique décrit.", "[PERSON-1]\nLa [PERSON-1] décrit."),
        ("## Politique ANTIBLANCHIMENT\nCette politique décrit.", "## [PERSON-1]\nCette [PERSON-1] décrit."),
        ("Politique ANTIBLANCHIMENT\nLa sous-politique décrit.", "[PERSON-1]\nLa [PERSON-1] décrit."),
        # an ordinary first name of such a heading keeps its case, and a contraction is no name
        ("Will QUILLFEATHER\nWe will sign.", "[PERSON-1]\nWe will sign."),
        ("Politique ANTIBLANCHIMENT\nVoir l'antiblanchiment.", "[PERSON-1]\nVoir l'antiblanchiment."),
    ],
)
def test_a_name_a_heading_gave_goes_in_lower_case_too(text, out):
    # strict: the read-back agrees, so the file is released
    got = str(Redactor(name_model="off", vocabulary=common_words(), strict=True).case().redact(text))
    assert re.sub(r"PERSON-\d", "PERSON-1", got) == out, got


@pytest.mark.parametrize(
    "text, gone",
    [
        ("Zed Quillfeather signed it. Ask the quillfeather team.", "quillfeather"),
        ("Ngozi Okonkwo-Eze approved. Our okonkwo-eze contact replied.", "okonkwo"),
        ("Adaeze Nwachukwu signed. Call this adaeze person.", "adaeze"),
        ("Signé par Ifeoma Quillfeather. La quillfeather a signé.", "quillfeather"),
        ("SIGNED BY ZED QUILLFEATHER\nthe quillfeather file is attached.", "quillfeather"),
        ("Zed QUILLFEATHER\nZed Quillfeather signed. The quillfeather file.", "quillfeather"),
        ("Ngozi OKONKWO-EZE\nOur okonkwo-eze contact replied.", "eze"),
    ],
)
def test_a_name_seen_in_a_sentence_goes_in_lower_case_after_a_determiner(text, gone):
    # strict: the read-back agrees, so the file is released
    out = str(Redactor(name_model="off", vocabulary=common_words(), strict=True).case().redact(text))
    assert not re.search(rf"(?i)(?<![^\W\d_]){gone}(?![^\W\d_])", out), out


@pytest.mark.parametrize(
    "text",
    [
        "Directors:\nZed Quillfeather\nAma Owusu\n\nPlease ask the quillfeather office.",
        "Please send the file.\n\nRegards\n\nZed Quillfeather\nHead of Ops\n\ncc the quillfeather desk",
        "ZED QUILLFEATHER\nthe quillfeather file is attached.",
    ],
)
def test_a_name_alone_on_a_line_goes_in_lower_case_after_a_determiner(text):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text))
    assert "uillfeather" not in out, out


def test_a_name_seen_in_a_sentence_of_another_file_goes_in_lower_case_after_a_determiner():
    case = Redactor(name_model="off", vocabulary=common_words(), strict=True).case()
    texts = ["Zed Quillfeather signed.", "Zed QUILLFEATHER\nThe quillfeather file."]
    case.prepare(texts)
    assert "uillfeather" not in str(case.redact(texts[1]))


def test_a_listed_name_still_goes_in_lower_case_after_a_determiner():
    case = Redactor(name_model="off", vocabulary=common_words()).case(people="Zed Quillfeather")
    out = str(case.redact("Zed QUILLFEATHER\nThe quillfeather file."))
    assert "uillfeather" not in out and "Zed" not in out, out


@pytest.mark.parametrize(
    "text",
    [
        "Esta Quillfeather signed it.",
        "Elke Vandermeer signed it.",
        "Des Okonkwo signed it.",
        "Les Quillfeather signed it.",
        "Uma Vandermeer signed it.",
        "Den Okonkwo signed it.",
        "Lo Quillfeather signed it.",
        "We met Esta Quillfeather today.",
    ],
)
def test_an_article_that_is_also_a_given_name_stays_with_the_name(text):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text))
    assert text.split()[-3] not in out and "[PERSON-1]" in out, out


@pytest.mark.parametrize(
    "text",
    [
        "Lo Quillfeather signed it.",
        "Al Vandermeer signed it.",
        "Ed Okoh signed it.",
        "Ok Quillfeather, thanks.",
        "Ok Quillfeather signed it.",
        "Oh Vandermeer, hello.",
        "Jo Okonkwo signed it.",
        "We met Ed Rowan-Hale today.",
        "Da Quillfeather signed it.",
        "Ed Rowan-Hale signed it.",
    ],
)
def test_a_first_name_of_two_letters_goes_with_its_surname(text):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text))
    words = [w.strip(",.") for w in text.split()]
    surname = next(w for w in words if len(w) >= 4 and w[0].isupper())
    first = words[words.index(surname) - 1]
    assert surname not in out and not re.search(rf"\b{first}\b", out), out


@pytest.mark.parametrize(
    "text",
    [
        "Go Cardless paid.",
        "It Quillfeather.",
        "La Politique décrit.",
        "Il Manuale descrive.",
        "Al Rowan signed.",
        "Regulators: BaFin, De Nederlandsche Bank.",
    ],
)
def test_two_letters_before_a_word_that_is_no_name_stay(text):
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == text


@pytest.mark.parametrize(
    "text, out",
    [
        ("Jo OKOH signed.", "[PERSON-1] signed."),
        ("Bo EZE signed.", "[PERSON-1] signed."),
        ("Le CEO signe.", "Le CEO signe."),
        ("In USA now.", "In USA now."),
        ("Ex VAT total.", "[PERSON-1] total."),
    ],
)
def test_a_first_name_of_two_letters_goes_with_a_surname_in_capitals(text, out):
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == out


@pytest.mark.parametrize(
    "text, out",
    [
        ("Hello Ama, see attached.", "Hello [PERSON-1], see attached."),
        ("Hi Zed, thanks.", "Hi [PERSON-1], thanks."),
        ("Hi Zed\nThe file is attached.", "Hi [PERSON-1]\nThe file is attached."),
        ("Hi team, thanks.", "Hi team, thanks."),
        ("Hello Policy holders, welcome.", "Hello Policy holders, welcome."),
        ("Dear Compliance Team, thanks.", "Dear Compliance Team, thanks."),
    ],
)
def test_a_greeted_name_that_is_also_a_word_is_hidden(text, out):
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == out


def test_a_title_stays_out_of_a_name_after_it():
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact("Mr Quillfeather signed."))
    assert out == "Mr [PERSON-1] signed.", out


@pytest.mark.parametrize(
    "text, out",
    [
        ("Ms OBI signed.", "Ms [PERSON-1] signed."),
        ("Mr OKOH signed.", "Mr [PERSON-1] signed."),
        ("Dear Ms OBI, thanks.", "Dear Ms [PERSON-1], thanks."),
        ("Dear Ms QUILLFEATHER, thanks.", "Dear Ms [PERSON-1], thanks."),
        ("Dr ADEYEMI-CLARKE signed.", "Dr [PERSON-1] signed."),
        ("Ms MAS wrote. MAS regulates.", "[PERSON-1] wrote. MAS regulates."),
    ],
)
def test_a_surname_in_capitals_after_a_title_is_hidden(text, out):
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == out


@pytest.mark.parametrize("text", ["Ok Lagos it is.", "Oh Monday then.", "Oh Lagos, lovely."])
def test_an_interjection_before_a_place_or_a_day_stays(text):
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == text


@pytest.mark.parametrize(
    "text",
    [
        "Chukwuemeka OBI approved it.",
        "We met Chukwuemeka OBI today.",
        "Signed by Adaeze NG and Kemi Okafor.",
        "Chukwuemeka OBI KYC approved it.",
        "Zed OBI approved it.",
        "Signed by Ama EZE today.",
        # a law or register acronym is a surname outside a heading ("Sá", "Bic")
        "Joao SA approved it.",
        "Kemi SL approved it.",
        "Ama KVK signed.",
        "Kofi BIC signed.",
        "Kemi LCB signed.",
        # any acronym after a name, outside a title: it never makes the name safe
        "Ama CEO approved it.",
        "Kemi BAFIN approved it.",
        "Ngozi SAR approved it.",
        "Kemi SWIFT approved it.",
        "Joao SA\nHead of Ops",
        "PEP OKOH signed.",
        "Grace CEO update\nThe update follows.",
        # with an accent
        "Ines SÁ signed.",
        "Zed MÜLLER signed.",
    ],
)
def test_a_long_name_with_a_short_surname_in_capitals_is_hidden(text):
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text))
    surnames = [w.strip(".,") for w in text.split() if w.strip(".,").isupper() and w.strip(".,") != "KYC"]
    assert "Chukwuemeka" not in out and "Adaeze" not in out, out
    assert not any(re.search(rf"\b{s}\b", out) for s in surnames), out


@pytest.mark.parametrize(
    "text",
    [
        "Politique AML\nLa politique décrit.",
        "Leitfaden KYC",
        "Zahlung EUR 500 erhalten.",
        "Rapport FCA annuel.",
        "Politique AML-KYC\nLa politique décrit.",
        "Politique LCB\nLa politique décrit.",
        "Beleid WWFT\nDit beleid geldt.",
        "Procedura PLD\nLa procedura vale.",
        "Politique CNIL\nLa politique décrit.",
        "Richtlinie DSGVO\nDiese Richtlinie gilt.",
        "Anlage IBAN\nDie Anlage gilt.",
        "Bericht BIC\nDer Bericht gilt.",
        "Annexe UBO\nL'annexe décrit.",
        "Kbis SARL\nLe Kbis décrit.",
        "Bilan SA\nLe bilan décrit.",
        "Contrato SL\nEl contrato vale.",
        "Uittreksel KVK\nHet uittreksel geldt.",
        "Visura CCIAA\nLa visura vale.",
        "## Politique LCB:\nLa politique décrit.",
        "Verordnung EBA\nDie Verordnung gilt.",
        "Policy AML applies.",
        "KYC AML checks are done.",
        "PEP LIST attached.",
        "Voir la Politique KYC du groupe.",
        "Per HMRC guidance, we act.",
        "Per FCA rules, we act.",
        "Revolut EU replied.",
        "Barclays UK confirmed it.",
        "New ATM opened.",
        "The Lagos ATM failed.",
        "Wise EUR account opened.",
        "Chase UK replied.",
        "Chase EU fees rose.",
        "CHASE UK replied.",
    ],
)
def test_a_title_with_an_acronym_the_engine_knows_stays(text):
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == text


@pytest.mark.parametrize(
    "text, out",
    [
        ("Chase OKOH signed.", "[PERSON-1] signed."),
        ("Chase CEO approved it.", "[PERSON-1] approved it."),
        ("CHASE OKOH signed.", "[PERSON-1] signed."),
        ("Lloyds OKAFOR approved it.", "[PERSON-1] approved it."),
    ],
)
def test_a_bank_word_before_anything_but_a_region_or_a_currency_may_be_a_name(text, out):
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == out


@pytest.mark.parametrize("kind", ["providers", "institutions", "regulators"])
def test_a_given_name_written_whole_passes_the_strict_read_back(kind):
    text = "Tessaly Ravenhurst Group sends reports."
    redactor = Redactor(name_model="off", vocabulary=common_words(), strict=True)
    case = redactor.case(**{kind: ["Tessaly Ravenhurst Group"]})
    assert str(case.redact(text)) == text


@pytest.mark.parametrize("text", ["VAT RETURN filed.", "KYC AML checks are done.", "CEO MESSAGE\nThe year went well."])
def test_an_acronym_before_a_word_in_capitals_stays_and_passes_the_read_back(text):
    out = Redactor(name_model="off", vocabulary=common_words(), strict=True).case().redact(text)
    assert str(out) == text


def test_a_short_name_in_no_word_list_with_a_short_surname_in_capitals_is_hidden():
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact("Kemi OBI approved it."))
    assert out == "[PERSON-1] approved it.", out


@pytest.mark.parametrize(
    "text",
    [
        "New ATM rollout\nThe rollout starts.",
        "Top UK banks",
        "Den Haag office opened.",
        "Our XQZ team met.",
        "The XQZ file.",
    ],
)
def test_an_ordinary_word_or_a_city_before_capitals_stays(text):
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == text


def test_a_title_with_an_acronym_the_caller_keeps_stays():
    text = "Politique RGPD\nLa politique décrit."
    assert str(Redactor(name_model="off", vocabulary=common_words(), keep="RGPD").case().redact(text)) == text


def test_an_article_of_another_language_before_a_name_stays_out_of_it():
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact("Diese Kemi Okafor kam."))
    assert out == "Diese [PERSON-1] kam.", out


def test_a_heading_in_capitals_after_a_line_in_lower_case_is_read_alone():
    run = Redactor(name_model="off", vocabulary=common_words()).case()._run
    assert not residual_candidates("Paid today.\nMONDAY QUILLCODE", run)


def test_a_word_after_a_full_stop_and_many_spaces_still_starts_a_sentence():
    run = Redactor(name_model="off", vocabulary=common_words()).case()._run
    gap = " " * 300
    assert not residual_candidates(f"We paid.{gap}Kemi signed.", run)
    assert not residual_candidates("We paid.\t \tKemi signed.", run)


def test_an_article_of_another_language_and_one_word_is_no_name():
    run = Redactor(name_model="off", vocabulary=common_words()).case()._run
    # only the lone capitalised word, as for any word mid-sentence, never a two-word name or a second count
    assert dict(residual_candidates("Diese Richtlinie gilt.", run)) == {"Richtlinie": 1}


def test_a_first_name_that_is_a_word_before_a_surname_in_capitals_is_hidden_with_it():
    out = str(Redactor(name_model="off", vocabulary=common_words()).case().redact("Zed QUILLFEATHER approved it."))
    assert out == "[PERSON-1] approved it.", out


def test_a_kept_word_in_capitals_before_a_name_stays_out_of_it():
    case = Redactor(name_model="off", vocabulary=common_words(), keep="KESTREL").case()
    assert str(case.redact("Paid via KESTREL Zed Quillfeather today.")) == "Paid via KESTREL [PERSON-1] today."


def test_a_hyphenated_place_after_a_capitalised_word_stays():
    text = "Payouts to North Rhine-Westphalia are slow."
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == text


@pytest.mark.parametrize(
    "text, out",
    [
        ("Northwind Pay Kemi Okafor sent it.", "Northwind Pay [PERSON-1] sent it."),
        ("Northwind Pay Okafor signed.", "Northwind Pay [PERSON-1] signed."),
        ("Kestrel Capital Tobias Lindqvist called.", "Kestrel Capital [PERSON-1] called."),
        # a company of one word in no word list reads as a first name before its ending, and is hidden too
        ("Zorvane Ltd Kemi Okafor signed.", "[PERSON-2] Ltd [PERSON-1] signed."),
        ("Kestrel Capital Ltd Kemi Okafor signed.", "Kestrel Capital Ltd [PERSON-1] signed."),
        # a first name that is also a word ("Ama")
        ("Northwind Pay Ama Owusu signed.", "Northwind Pay [PERSON-1] signed."),
        # a product, a team, or a region after the company is part of it
        ("We use Northwind Pay Plus now.", "We use Northwind Pay Plus now."),
        ("The Acme Payments Team Lead agreed.", "The Acme Payments Team Lead agreed."),
        ("We use Worldline Pay Benelux here.", "We use Worldline Pay Benelux here."),
    ],
)
def test_a_name_after_a_company_the_case_doesnt_give_is_hidden(text, out):
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == out


@pytest.mark.parametrize(
    "text, out",
    [
        ("Signed: Ama LTD", "Signed: [PERSON-1] LTD"),
        ("Kofi PLC approved it.", "[PERSON-1] PLC approved it."),
        ("Name: Ifeoma GMBH", "Name: [PERSON-1] GMBH"),
        ("Zed LTD", "[PERSON-1] LTD"),
        ("Signed by Zed GMBH today.", "Signed by [PERSON-1] GMBH today."),
        ("Contact Zed Ltd on Monday.", "Contact [PERSON-1] Ltd on Monday."),
        ("Ngozi LLC approved it. Ngozi called.", "[PERSON-1] LLC approved it. [PERSON-1] called."),
        # a longer company name, an ordinary word, a bank, a document, or a kept word stays
        ("Zorvane Quillo Ltd approved it.", "Zorvane Quillo Ltd approved it."),
        ("Wren & Quillo GmbH approved it.", "Wren & Quillo GmbH approved it."),
        ("Acme Ltd approved it.", "Acme Ltd approved it."),
        ("Barclays PLC approved it.", "Barclays PLC approved it."),
        ("Zorvbank PLC approved it.", "Zorvbank PLC approved it."),
        ("Akte GmbH\nDie Akte gilt.", "Akte GmbH\nDie Akte gilt."),
    ],
)
def test_a_first_name_before_a_legal_ending_is_hidden_and_the_ending_stays(text, out):
    assert str(Redactor(name_model="off", vocabulary=common_words()).case().redact(text)) == out


def test_a_given_provider_before_a_legal_ending_stays():
    text = "Quillo Ltd approved it."
    assert str(Redactor(name_model="off", vocabulary=common_words()).case(providers=["Quillo"]).redact(text)) == text


@pytest.mark.parametrize(
    "site, source",
    [
        ("shopify.com", ""),
        ("etsy.com", ""),
        ("wrenly.myshopify.com", "wrenly.myshopify.com"),
        ("https://www.instagram.com/@wrenly/", "wrenly.instagram.com"),
        ("www.etsy.com/shop/wrenly", "wrenly.etsy.com"),
        ("linkedin.com/company/wrenly", "wrenly.linkedin.com"),
        ("kadri@wrenly.ee", "wrenly.ee"),
        ("https://wrenly.co.uk/about", "wrenly.co.uk"),
    ],
)
def test_a_site_on_a_platform_gives_the_shop_as_its_brand(site, source):
    assert site_brand_source(site) == source


@pytest.mark.parametrize(
    "sites, text, out",
    [
        (
            ["shopify.com"],
            "We use Stripe, and Shopify. Wrenly signed.",
            "We use Stripe, and Shopify. [MERCHANT] signed.",
        ),
        (["wrenly.squarespace.com"], "We use Squarespace. Wrenly signed.", "We use Squarespace. [MERCHANT] signed."),
        (["instagram.com/wrenly"], "We sell on Instagram. Wrenly signed.", "We sell on Instagram. [MERCHANT] signed."),
        (["wrenly.ee"], "We use Wrenly. Wrenly signed.", "We use [MERCHANT]. [MERCHANT] signed."),
    ],
)
def test_a_platform_is_never_the_merchant_and_a_token_stops_at_a_sentence_end(sites, text, out):
    got = str(
        Redactor(name_model="off", vocabulary=common_words()).case(merchant="Wrenly OU", sites=sites).redact(text)
    )
    assert got == out


@pytest.mark.parametrize("site", ["wrenly.myshopify.com", "instagram.com/wrenly", "www.etsy.com/shop/wrenly"])
def test_a_shop_on_a_platform_is_the_merchant_without_its_name(site):
    got = str(Redactor(name_model="off", vocabulary=common_words()).case(sites=[site]).redact("Wrenly signed."))
    assert got == "[MERCHANT] signed."


@pytest.mark.parametrize("kw", [{"keep": "Zorvane"}, {}])
def test_a_kept_name_before_an_acronym_stays(kw):
    redactor = Redactor(name_model="off", vocabulary=common_words(), **kw)
    case = redactor.case(providers=["Zorvane"]) if not kw else redactor.case()
    assert str(case.redact("Zorvane UK replied.")) == "Zorvane UK replied."


@pytest.mark.parametrize(
    "word, text, out",
    [
        # a merchant word that is also a placeholder's label never cuts into one already made
        ("Person", "Kemi Okafor signed. The Person in charge.", "[PERSON-1] signed. The [MERCHANT] in charge."),
        ("Phone Act", "Call 020 7946 0123 under the Phone Act.", "Call [PHONE] under the [MERCHANT]."),
        ("Number", "Account 12345678 here. Number one.", "Account [NUMBER] here. [MERCHANT] one."),
    ],
)
def test_a_merchant_word_never_cuts_into_a_placeholder(word, text, out):
    case = Redactor(name_model="off", vocabulary=common_words()).case(
        merchant="Zorvane Ltd", people="merchant: " + word
    )
    assert str(case.redact(text)) == out


@pytest.mark.parametrize(
    "text",
    [
        "[[MERCHANT]-12] paid.",  # the "-12]" of [PERSON-12] glued to a [MERCHANT]
        "[[PERSON-1]-12] signed.",
        "[PERS[PERSON-1] signed.",
        "[PERSON-7] signed.",  # a number the engine never minted
    ],
)
def test_the_read_back_refuses_a_broken_placeholder(text):
    from redact.engine import read_back

    run = Redactor(name_model="off", vocabulary=common_words()).case()._run
    run.emitted |= {"[PERSON-1]", "[PERSON-12]"}
    assert read_back(text, run)["broken_placeholder"] == 1


@pytest.mark.parametrize(
    "text, out",
    [
        # a text's own bracket around or before a placeholder, closed or not, is fine
        (
            "Our policy:\n[Quokka Wren Payments undertakes to comply",
            "Our policy:\n[[MERCHANT] undertakes to comply",
        ),
        ("See [Quokka Wren Payments web store] today.", "See [[MERCHANT] web store] today."),
        ("[Ama Owusu] signed.", "[[PERSON-1]] signed."),
        ("Notes [[PERSON-1]] from before.", "Notes [[PERSON-1]] from before."),
        ("List: [Wrenly, Kofi Mensah, Ghana]", "List: [[MERCHANT], [PERSON-2], Ghana]"),
        ("Note [Wrenly\nnext line]", "Note [[MERCHANT]\nnext line]"),
        ("Contact [Ama Owusu", "Contact [[PERSON-1]"),
    ],
)
def test_a_texts_own_brackets_by_a_placeholder_are_fine(text, out):
    merchant = "Wrenly OU" if "Wrenly" in text else "Quokka Wren Payments Ltd"
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant=merchant, people="Ama Owusu")
    assert str(case.redact(text)) == out


def test_a_placeholder_in_the_texts_own_brackets_is_fine():
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Zorvane Ltd")
    assert str(case.redact("See [Zorvane Ltd](https://example.org).")).startswith("See [[MERCHANT]]")


@pytest.mark.parametrize(
    "text, out",
    [
        # after a person label the value is a person, in capitals or not, whatever its words
        ("Introducer: SOFIA", "Introducer: [PERSON-1]"),
        ("Introducer: ROSE", "Introducer: [PERSON-1]"),
        ("Contact: Rose", "Contact: [PERSON-1]"),
        ("Director: JORDAN", "Director: [PERSON-1]"),
        ("Signed: Florence", "Signed: [PERSON-1]"),
        ("Approved: INDIA", "Approved: [PERSON-1]"),
        ("Referrer: GRACE", "Referrer: [PERSON-1]"),
        ("UBO: APRIL", "UBO: [PERSON-1]"),
        ("Beneficiary: KENYA", "Beneficiary: [PERSON-1]"),
        ("Agent: SUMMIT", "Agent: [PERSON-1]"),
        ("| Signatory: Sofia Marquez |", "| Signatory: [PERSON-1] |"),
        ("Signatory: Paris Kim. Office in Paris.", "Signatory: [PERSON-1]. Office in Paris."),
        ("Introducer: ROSE\nRose signed.", "Introducer: [PERSON-1]\n[PERSON-1] signed."),
        # a bank, a kept or public body, a team, the merchant, or no answer stays as it is
        ("Contact: Barclays", "Contact: Barclays"),
        ("Contact: Visa", "Contact: Visa"),
        ("Agent: HMRC", "Agent: HMRC"),
        ("Contact: Compliance", "Contact: Compliance"),
        ("Contact: Northern Fraud Task Force", "Contact: Northern Fraud Task Force"),
        ("Contact: Velstrand Pay Ltd", "Contact: [MERCHANT]"),
        ("Approved: Yes", "Approved: Yes"),
        ("Assigned to: Unassigned", "Assigned to: Unassigned"),
        # a role's title, a known acronym, or a platform stays; a first name with a role word doesn't
        ("Approved by: Head of Risk", "Approved by: Head of Risk"),
        ("Contact: Account Manager", "Contact: Account Manager"),
        ("Approved by: Compliance Officer", "Approved by: Compliance Officer"),
        ("Contact: Kofi Manager", "Contact: [PERSON-1]"),
        ("Contact: Ama Owusu of Halden Bank", "Contact: [PERSON-1] of Halden Bank"),
        ("Reviewed by: MLRO", "Reviewed by: MLRO"),
        ("Agent: Shopify", "Agent: Shopify"),
        ("Referred by: Instagram", "Referred by: Instagram"),
        ("Introducer: Visa Kemi", "Introducer: Visa [PERSON-1]"),
        ("Director: Vacant", "Director: Vacant"),
        # a place, a date, or another label's value stays
        ("Country: KENYA", "Country: KENYA"),
        ("COUNTRY: JORDAN", "COUNTRY: JORDAN"),
        ("Office: Florence", "Office: Florence"),
        ("Market: INDIA", "Market: INDIA"),
        ("MONTH: APRIL", "MONTH: APRIL"),
        ("Event: Summit", "Event: Summit"),
        ("STATUS: ACTIVE", "STATUS: ACTIVE"),
        ("RISK: HIGH", "RISK: HIGH"),
        ("PEP: NO", "PEP: NO"),
        ("SANCTIONS: CLEAR", "SANCTIONS: CLEAR"),
    ],
)
def test_a_person_labels_value_is_a_person(text, out):
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Velstrand Pay Ltd")
    assert str(case.redact(text)) == out


@pytest.mark.parametrize(
    "text, out",
    [
        # a surname, a comma, and the given name are one person
        (
            "Applicant: OYELARAN, Folasade. Status: pending enhanced due diligence.",
            "Applicant: [PERSON-1]. Status: pending enhanced due diligence.",
        ),
        ("Contact: Owusu, Ama", "Contact: [PERSON-1]"),
        ("Director: OKAFOR, Kemi", "Director: [PERSON-1]"),
        ("UBO: MENSAH, Grace, 40%", "UBO: [PERSON-1], 40%"),
        ("Signed: QUILLFEATHER, Zed (CEO)", "Signed: [PERSON-1] (CEO)"),
        ("Introducer: SOLHEIM, Ingrid", "Introducer: [PERSON-1]"),
        # the field ends at the next label, a cell's edge, or a bracket
        ("Contact: Sofia Marquez Email: sofia@x.example", "Contact: [PERSON-1] Email: [EXTERNAL-1]"),
        ("Contact\tSofia Marquez", "Contact\t[PERSON-1]"),
        ("| Contact | Sofia Marquez |", "| Contact | [PERSON-1] |"),
        ("See [Annex A]. Ama Owusu signed.", "See [Annex A]. [PERSON-1] signed."),
    ],
)
def test_a_labelled_name_is_the_whole_field(text, out):
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Tamm Holdings OU")
    assert str(case.redact(text)) == out


@pytest.mark.parametrize(
    "text",
    [
        "Name\tEmail\tCountry\tVolume",
        "Name,Email,Country",
        "Name / Email / Country / Volume",
        "| Name | Role | Country |",
        "Director\tCountry",
        "Name:\nEmail: [EMAIL]",
    ],
)
def test_a_header_row_is_not_a_person(text):
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Tamm Holdings OU")
    assert str(case.redact(text)) == text


@pytest.mark.parametrize(
    "text, out",
    [
        (
            "Applicant: OKAFOR, Kemi\nDirector: Kemi Okafor\nUBO: Kemi OKAFOR",
            "Applicant: [PERSON-1]\nDirector: [PERSON-1]\nUBO: [PERSON-1]",
        ),
        ("Director: Kemi Okafor\nApplicant: OKAFOR, Kemi", "Director: [PERSON-1]\nApplicant: [PERSON-1]"),
    ],
)
def test_a_surname_first_name_is_the_same_person_written_given_name_first(text, out):
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Tamm Holdings OU")
    assert str(case.redact(text)) == out


@pytest.mark.parametrize(
    "order",
    [
        ("Applicant: OKAFOR, Kemi", "Director: Kemi OKAFOR", "UBO: Kemi Okafor"),
        ("UBO: Kemi Okafor", "Director: Kemi OKAFOR", "Applicant: OKAFOR, Kemi"),
        ("Director: Kemi OKAFOR", "Applicant: OKAFOR, Kemi", "Kemi Okafor signed."),
        ("Contact: Okafor Kemi", "Applicant: OKAFOR, Kemi", "Kemi Okafor signed."),
        ("Signed: K. Okafor", "Director: Kemi Okafor", "Kemi OKAFOR wrote."),
        ("Kemi Okafor signed.", "K. Okafor approved.", "Applicant: OKAFOR, Kemi"),
    ],
)
def test_a_persons_name_in_any_order_or_case_is_one_person(order):
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Tamm Holdings OU")
    out = str(case.redact("\n".join(order)))
    assert re.findall(r"\[PERSON-\d+\]", out) == ["[PERSON-1]"] * 3, out
    assert "Kemi" not in out and "kafor" not in out.lower() and "K." not in out


@pytest.mark.parametrize(
    "text, out",
    [
        (
            "Kemi Okafor signed.\nKofi Okafor paid.\nK. Okafor approved.",
            "[PERSON-1] signed.\n[PERSON-2] paid.\n[PERSON-3] approved.",
        ),
        (
            "Director: Kemi Okafor\nUBO: Kofi Okafor\nSigned: K. Okafor",
            "Director: [PERSON-1]\nUBO: [PERSON-2]\nSigned: [PERSON-3]",
        ),
        # a person known by an initial and a first name isn't a second person with that initial
        (
            "Signed: K. Okafor\nDirector: Kemi Okafor\nUBO: Kofi Okafor",
            "Signed: [PERSON-1]\nDirector: [PERSON-1]\nUBO: [PERSON-2]",
        ),
    ],
)
def test_an_initial_two_known_people_share_is_its_own_person(text, out):
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Tamm Holdings OU")
    assert str(case.redact(text)) == out


def test_a_label_mid_row_is_a_value_not_a_label():
    case = Redactor(name_model="off", vocabulary=common_words()).case(merchant="Tamm Holdings OU")
    out = str(case.redact("| Name | Role | Country |\n| Kwame Asante | Director | Ghana |"))
    assert out == "| Name | Role | Country |\n| [PERSON-1] | Director | Ghana |"
