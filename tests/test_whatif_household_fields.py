# SPDX-License-Identifier: AGPL-3.0-or-later
"""MFJ vs MFS what-if: household entries that separate returns cannot share.

The separate side is one return per spouse, each built from the household
input with only that spouse's record. An amount or count entered once for the
household would then stand on both returns. Pub. 501: a dependent can be
claimed on one return only. Pub. 550, Capital Losses: a carryover from a joint
return "can be deducted only on the return of the spouse who actually had the
loss". All people and amounts are made up.
"""

from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.engine.whatif import WhatIfEngine
from app.models.domain import (
    EducationExpenseData,
    Form1099NECData,
    ScenarioComparison,
    Taxpayer,
    TaxReturnInput,
    W2Data,
)
from main import app
from tests.test_historical_federal import PACKS, YEARS, make
from tests.test_posted_form_echo import _post, _posted

REFUSAL = "cannot safely allocate household-level"


def _couple(year: int = 2024, **fields: Any) -> TaxReturnInput:
    """Wages 60,000 and 50,000, with 6,000 and 5,000 withheld."""
    return make(
        year,
        "mfj",
        primary={"w2s": [W2Data(wages=Decimal(60000), federal_withheld=Decimal(6000))]},
        spouse={"w2s": [W2Data(wages=Decimal(50000), federal_withheld=Decimal(5000))]},
        community_income_allocated=True,
        **fields,
    )


def _compare(inputs: TaxReturnInput) -> ScenarioComparison:
    return WhatIfEngine(PACKS[inputs.tax_year]).compare_filing_status(inputs)


# 2024. Joint: 110,000 - 29,200 = 80,800, Tax Table row 80,800-80,850:
# 2,320 + 12% x (80,825 - 23,200) = 9,235; withheld 11,000, refund 1,765.
# Separate: 60,000 - 14,600 = 45,400 -> 1,160 + 12% x (45,425 - 11,600) =
# 5,219; 50,000 - 14,600 = 35,400 -> 1,160 + 12% x (35,425 - 11,600) = 4,019;
# together 9,238, refund 1,762. The joint return is better by 3 (each separate
# return rounds on its own).
def test_a_two_earner_couple_still_compares() -> None:
    result = _compare(_couple())
    assert result.scenario_a.total_tax == 9235
    assert result.scenario_a.refund_or_owed == 1765
    assert result.scenario_b.total_tax == 9238
    assert result.scenario_b.refund_or_owed == 1762
    assert result.recommendation == "mfj"
    assert result.savings == 3


# Each separate return took the $500 credit for both dependents (2,000 against
# 1,000 on the joint return), so separate returns were recommended "by 997";
# with each dependent on one return the joint return stays better by 3.
def test_other_dependents_are_not_claimed_on_both_separate_returns() -> None:
    with pytest.raises(ValueError, match=REFUSAL) as refusal:
        _compare(_couple(other_dependents=2))
    assert "Other Dependents" in str(refusal.value)


# Each separate return deducted 1,500 of a 2,000 carryover (3,000 in all), so
# separate returns were recommended "by 117".
@pytest.mark.parametrize(
    ("field", "label"),
    [
        ("short_term_loss_carryover", "Short-Term Loss Carryover"),
        ("long_term_loss_carryover", "Long-Term Loss Carryover"),
    ],
)
def test_a_loss_carryover_is_not_deducted_on_both_separate_returns(
    field: str, label: str
) -> None:
    carryover: dict[str, Any] = {field: Decimal(2000)}
    with pytest.raises(ValueError, match=REFUSAL) as refusal:
        _compare(_couple(**carryover))
    assert label in str(refusal.value)
    assert "Other Dependents" not in str(refusal.value)


# One box for the household; on separate returns it is each spouse's own answer
# and limits that spouse's standard deduction (Pub. 501, Standard Deduction for
# Dependents).
def test_the_dependent_filer_box_is_not_copied_to_both_separate_returns() -> None:
    with pytest.raises(ValueError, match=REFUSAL) as refusal:
        _compare(_couple(can_be_claimed_as_dependent=True))
    assert "Someone can claim me as a dependent" in str(refusal.value)
    with pytest.raises(ValueError, match=REFUSAL):
        _compare(_couple(can_be_claimed_as_dependent=True, dependency_not_claimed=True))


# The box zeroes the standard deduction of a separate return. Both separate
# returns here take the standard deduction (itemized amounts are refused), so
# copied to both it left each spouse with no deduction at all.
def test_spouse_itemizes_is_not_copied_to_both_separate_returns() -> None:
    with pytest.raises(ValueError, match=REFUSAL) as refusal:
        _compare(_couple(spouse_itemizes=True))
    assert "my spouse itemizes" in str(refusal.value)


# The separate return of a nonresident alien is a Form 1040-NR, which is not
# computed; the flag alone left that spouse figured as a resident.
@pytest.mark.parametrize(
    "fields",
    [
        {"nonresident_alien_spouse": True, "nonresident_spouse_election": True},
        {"nonresident_spouse_election": True},
    ],
)
def test_a_nonresident_alien_spouse_has_no_separate_return_here(fields: dict[str, bool]) -> None:
    with pytest.raises(ValueError, match=REFUSAL) as refusal:
        _compare(_couple(**fields))
    assert "nonresident alien" in str(refusal.value)
    assert "1040-NR" in str(refusal.value)


# The entries that were refused before are now named too.
@pytest.mark.parametrize(
    ("fields", "label"),
    [
        ({"other_income": Decimal(1000)}, "Other Income"),
        ({"estimated_tax_payments": Decimal(500)}, "Estimated Payments"),
        ({"qualifying_children": 1}, "Qualifying Children"),
        ({"eic_only_children": 1}, "EIC children"),
        ({"adjustments": {"ira_contributions": Decimal(1000)}}, "IRA Contributions"),
        ({"adjustments": {"spouse_ira_contributions": Decimal(1000)}}, "Spouse IRA Contributions"),
        ({"adjustments": {"student_loan_interest": Decimal(900)}}, "Student Loan Interest"),
        ({"adjustments": {"hsa_contributions": Decimal(900)}}, "HSA Contributions"),
        ({"adjustments": {"educator_expenses": Decimal(250)}}, "Educator Expenses"),
        ({"itemized_deductions": {"mortgage_interest": Decimal(9000)}}, "Itemized Deductions"),
    ],
)
def test_the_refusal_names_what_was_entered(fields: dict[str, Any], label: str) -> None:
    with pytest.raises(ValueError, match=REFUSAL) as refusal:
        _compare(_couple(**fields))
    message = str(refusal.value)
    assert label in message
    assert "Loss Carryover" not in message
    assert "Calculate page" in message


def test_the_refusal_names_the_2021_and_2025_entries() -> None:
    with pytest.raises(ValueError, match=REFUSAL) as refusal:
        _compare(_couple(2021, economic_impact_payment_3=Decimal(2800)))
    assert "Third Economic Impact Payment" in str(refusal.value)
    with pytest.raises(ValueError, match=REFUSAL) as refusal:
        _compare(_couple(2025, car_loan_interest=Decimal(1000)))
    assert "Car Loan Interest" in str(refusal.value)


def test_several_entries_are_all_named() -> None:
    with pytest.raises(ValueError, match=REFUSAL) as refusal:
        _compare(
            _couple(
                other_dependents=1,
                long_term_loss_carryover=Decimal(1),
                other_income=Decimal(-5),
            )
        )
    message = str(refusal.value)
    for label in ("Other Income", "Long-Term Loss Carryover", "Other Dependents"):
        assert label in message
    assert "Short-Term" not in message


# A joint return entered with one person has one separate return: nothing is
# shared out, so the household entries all belong on it.
def test_one_person_keeps_the_household_entries() -> None:
    alone = make(2024, "mfs", 60000, other_dependents=2, community_income_allocated=True)
    joint = alone.model_copy(update={"filing_status": "mfj", "taxpayers": alone.taxpayers[:1]})
    result = _compare(joint)
    # 5,219 less 2 x 500.
    assert result.scenario_b.total_tax == 4219


# ─── Entries that are repeated on both separate returns ──────


# No education credit and no dependent care credit on a separate return (IRC
# 25A(g)(6), 21(e)(2)), and the packs give a separate return no earned income
# credit, so its questions are never asked there. The spouse's workplace plan
# is read only for an IRA contribution, which is refused. So these entries
# leave both separate returns as they are and nothing is counted twice. A pack
# that starts to figure the separated-spouse exceptions must fail here: the
# entries then need a spouse to belong to.
INERT_ON_A_SEPARATE_RETURN: list[dict[str, Any]] = [
    {"education_students": [EducationExpenseData(qualified_expenses=Decimal(4000))]},
    {"llc_expenses": Decimal(8000)},
    {"dependent_care_expenses": Decimal(5000), "dependent_care_qualifying_persons": 2},
    {
        "dependent_care_expenses": Decimal(5000),
        "dependent_care_qualifying_persons": 2,
        "dependent_care_disabled_persons": 1,
        "dependent_care_custodial_children": 1,
    },
    {"us_main_home_over_half_year": False},
    {"qualifying_child_of_another": None},
    {"qualifying_child_of_another": True},
    {"earned_income_under_half_support": True, "parent_alive_at_year_end": True},
    {"spouse_covered_by_retirement_plan": True},
    {"lived_apart_last_6_months": True},
    {"nyc_full_year_resident": True},
    {"ca_renter": True},
]


@pytest.mark.parametrize("year", YEARS)
def test_entries_without_effect_on_a_separate_return_stay_allowed(year: int) -> None:
    plain = _compare(_couple(year)).scenario_b
    for fields in INERT_ON_A_SEPARATE_RETURN:
        assert _compare(_couple(year, **fields)).scenario_b == plain, fields


# A fact about the couple, true of both separate returns alike: with benefits,
# each spouse who lived apart all year has the 25,000 base amount instead of
# none (IRC 86(c)(1)).
def test_lived_apart_all_year_applies_to_both_separate_returns() -> None:
    benefits = {"form_1099_ssas": [{"total_benefits": Decimal(20000)}]}
    people: dict[str, Any] = {
        "primary": {"w2s": [W2Data(wages=Decimal(30000))], **benefits},
        "spouse": {"w2s": [W2Data(wages=Decimal(30000))], **benefits},
    }
    together = make(2024, "mfj", community_income_allocated=True, **people)
    apart = make(
        2024, "mfj", community_income_allocated=True, lived_apart_all_year=True, **people
    )
    one = make(2024, "mfs", lived_apart_all_year=True, primary=people["primary"])
    owed = WhatIfEngine(PACKS[2024]).compare_filing_status(one).scenario_b.refund_or_owed
    assert _compare(apart).scenario_b.refund_or_owed == 2 * owed
    assert _compare(apart).scenario_b.refund_or_owed > _compare(together).scenario_b.refund_or_owed


# ─── The spouse's separate return reads the spouse's own figures ──


def _swapped(inputs: TaxReturnInput) -> TaxReturnInput:
    first, second = inputs.taxpayers
    people: list[Taxpayer] = [
        second.model_copy(update={"role": first.role}),
        first.model_copy(update={"role": second.role}),
    ]
    return inputs.model_copy(update={"taxpayers": people})


# Schedule SE, the excess Social Security tax credit (Schedule 3 line 11), the
# saver's credit and the combat pay election are figured per person. Whoever is
# entered as the spouse must get the same separate return as when entered first.
@pytest.mark.parametrize("year", YEARS)
def test_swapping_the_spouses_changes_neither_side(year: int) -> None:
    two_jobs = [
        W2Data(
            wages=Decimal(150000),
            federal_withheld=Decimal(30000),
            social_security_wages=Decimal(150000),
            social_security_tax=Decimal(9300),
            medicare_wages=Decimal(150000),
            medicare_tax=Decimal(2175),
        ),
        W2Data(
            wages=Decimal(90000),
            federal_withheld=Decimal(15000),
            social_security_wages=Decimal(90000),
            social_security_tax=Decimal(5580),
            medicare_wages=Decimal(90000),
            medicare_tax=Decimal(1305),
        ),
    ]
    couple = make(
        year,
        "mfj",
        primary={"w2s": two_jobs, "is_blind": True, "is_active_duty_military": True},
        spouse={
            "w2s": [W2Data(wages=Decimal(9000), social_security_wages=Decimal(9000))],
            "form_1099_necs": [Form1099NECData(nonemployee_compensation=Decimal(12000))],
            "retirement_savings_contributions": Decimal(2000),
            "nontaxable_combat_pay": Decimal(4000),
            "age_at_year_end": 52,
            "covered_by_retirement_plan": True,
        },
        community_income_allocated=True,
    )
    result = _compare(couple)
    swapped = _compare(_swapped(couple))
    assert swapped.scenario_a == result.scenario_a
    assert swapped.scenario_b == result.scenario_b


# ─── The page ────────────────────────────────────────────────

COUPLE_FORM = {
    "tax_year": "2024",
    "scenario": "filing_status",
    "filing_status": "mfj",
    "community_allocated": "1",
    "p_first": "Pat",
    "p_last": "Sample",
    "p_age": "40",
    "p_student": "no",
    "p_w2_0_wages": "60000",
    "p_w2_0_federal_withheld": "6000",
    "s_first": "Lee",
    "s_last": "Sample",
    "s_age": "40",
    "s_student": "no",
    "s_w2_2_wages": "50000",
    "s_w2_2_federal_withheld": "5000",
}


@pytest.mark.parametrize(
    ("field", "label"),
    [
        ("other_dependents", "Other Dependents"),
        ("st_loss_carryover", "Short-Term Loss Carryover"),
        ("lt_loss_carryover", "Long-Term Loss Carryover"),
    ],
)
def test_the_page_refuses_and_keeps_the_form_filled(field: str, label: str) -> None:
    fields = {**COUPLE_FORM, field: "2"}
    response = _post("/whatif", fields)
    assert response.status_code == 400
    notice = response.text.split('class="notice notice-error"')[1].split("</div>")[0]
    assert "Cannot Compare This Scenario Yet" in notice
    assert REFUSAL in notice
    assert label in notice
    assert "Your entries are kept in the form below" in notice
    assert 'id="comparison-results"' not in response.text
    assert _posted(response.text) == fields


# The page collects W-2 boxes 15 to 17, but no state return is figured for
# either side: the cards and the sentence say whose money they count.
def test_the_result_says_it_is_federal_only() -> None:
    fields = {
        **COUPLE_FORM,
        "p_w2_0_state": "GA",
        "p_w2_0_state_wages": "60000",
        "p_w2_0_state_withheld": "2500",
        "s_w2_2_state": "GA",
        "s_w2_2_state_withheld": "300",
    }
    response = _post("/whatif", fields)
    assert response.status_code == 200
    results = " ".join(response.text.split('id="comparison-results"')[1].split())
    # The state boxes change nothing: the figures of the couple without them.
    assert 'MFJ — Federal Refund / Owed</div> <div class="value positive"> +$1,765' in results
    assert 'MFS — Federal Refund / Owed</div> <div class="value positive"> +$1,762' in results
    assert "MFJ — Federal Tax</div>" in results
    assert "— Refund / Owed" not in results
    sentence = results.split("Recommendation:")[1].split("</section>")[0]
    assert "improves the federal outcome by" in sentence
    assert "$3" in sentence
    assert (
        "Federal returns only: state income tax is not figured for either choice, and W-2 "
        "boxes 15 to 17 are not used here. A state return can change which choice is better."
    ) in sentence


def test_the_page_says_so_before_anything_is_compared() -> None:
    client = TestClient(app, base_url="http://localhost")
    header = " ".join(client.get("/whatif").text.split("</section>")[0].split())
    assert "Both sides of a comparison are federal returns: state income tax is not compared." in header


def test_the_combat_pay_comparison_is_labelled_federal_too() -> None:
    form = {
        "tax_year": "2024",
        "scenario": "combat_pay_election",
        "filing_status": "single",
        "qc_of_another": "no",
        "p_first": "Pat",
        "p_last": "Sample",
        "p_age": "30",
        "p_w2_0_wages": "5000",
        "p_combat_pay": "6000",
    }
    response = _post("/whatif", form)
    assert response.status_code == 200
    results = " ".join(response.text.split('id="comparison-results"')[1].split())
    assert "ELECT COMBAT PAY — Federal Refund / Owed</div>" in results
    assert "Federal returns only" in results
