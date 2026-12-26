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
    FilingStatus,
    Form1099NECData,
    ScenarioComparison,
    Taxpayer,
    TaxReturnInput,
    W2Data,
)
from main import app
from tests.test_historical_federal import PACKS, YEARS, make, values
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


# No education credit on a separate return (IRC 25A(g)(6)), no dependent care
# credit on the separate return of a spouse living with the other (IRC
# 21(e)(2)), and the packs give a separate return no earned income credit, so
# its questions are never asked there. The spouse's workplace plan is read only
# for an IRA contribution, which is refused. So these entries leave both
# separate returns as they are and nothing is counted twice. Each entry is
# alone here: care expenses together with a living-apart answer are refused
# below. A pack that starts to figure the separated-spouse exceptions must fail
# here: the entries then need a spouse to belong to.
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


# ─── Spouses living apart ────────────────────────────────────

LIVING_APART: list[dict[str, bool]] = [
    {"lived_apart_last_6_months": True},
    {"lived_apart_all_year": True},
]
CARE: dict[str, Any] = {
    "dependent_care_expenses": Decimal(8000),
    "dependent_care_qualifying_persons": 1,
}


def _care_couple(**fields: Any) -> TaxReturnInput:
    """2021: wages 86,000 and 75,000, with 12,000 and 9,000 withheld."""
    return make(
        2021,
        "mfj",
        primary={"w2s": [W2Data(wages=Decimal(86000), federal_withheld=Decimal(12000))]},
        spouse={"w2s": [W2Data(wages=Decimal(75000), federal_withheld=Decimal(9000))]},
        community_income_allocated=True,
        **fields,
    )


# Form 2441 instructions, "Married Persons Filing Separately": a separate filer
# who lived apart from the spouse for the last 6 months of the year, kept the
# qualifying person's home for more than half the year and paid more than half
# of its upkeep is treated as unmarried and can take the credit. With 8,000 of
# care for one person (2021) that spouse gets 50% x 8,000 = 4,000, refundable,
# so the separate returns come to 994 + 4,000 = 4,994 against 2,165 jointly:
# better by 2,829. The separate side had no credit and the page said "MFJ by
# 1,171". The page does not ask which spouse kept the home, so it is refused.
@pytest.mark.parametrize("apart", LIVING_APART)
def test_care_expenses_of_spouses_living_apart_are_refused(apart: dict[str, bool]) -> None:
    with pytest.raises(ValueError, match=REFUSAL) as refusal:
        _compare(_care_couple(**CARE, **apart))
    message = str(refusal.value)
    assert "Dependent Care Expenses Paid, with the spouses living apart" in message
    assert "Form 2441" in message
    assert "not computed" in message
    # The other way out the refusal offers does not figure the exception either.
    assert "The Calculate page gives a separate return no dependent care credit either" in message
    # The credit of a spouse figured as unmarried, which the separate side lacks.
    for wages in (86000, 75000):
        assert values(make(2021, "single", wages, **CARE))["credits.care.final"] == 4000


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("apart", LIVING_APART)
def test_care_expenses_of_spouses_living_apart_are_refused_in_every_year(
    year: int, apart: dict[str, bool]
) -> None:
    with pytest.raises(ValueError, match=REFUSAL) as refusal:
        _compare(_couple(year, **CARE, **apart))
    assert "Dependent Care Expenses Paid, with the spouses living apart" in str(refusal.value)
    # Nothing else is named, and the one-earner route is not offered for it:
    # that comparison refuses the same entry.
    assert "Entered for the household: Dependent Care Expenses Paid, with" in str(refusal.value)
    assert "Filing Status" not in str(refusal.value)


# Spouses living together: a separate return has no dependent care credit (IRC
# 21(e)(2)), so the comparison stands as it was. Joint: credit 32% x 8,000 =
# 2,560, refund 2,165. Separate: 994 with or without the expenses.
def test_care_expenses_of_spouses_living_together_compare_as_before() -> None:
    result = _compare(_care_couple(**CARE))
    assert result.scenario_a.refund_or_owed == 2165
    assert result.scenario_b.refund_or_owed == 994
    assert result.recommendation == "mfj"
    assert result.savings == 1171
    assert result.scenario_b == _compare(_care_couple()).scenario_b


# Living apart without care expenses changes neither side of this couple.
@pytest.mark.parametrize("apart", LIVING_APART)
def test_living_apart_alone_is_still_compared(apart: dict[str, bool]) -> None:
    plain = _compare(_care_couple())
    result = _compare(_care_couple(**apart))
    assert (result.scenario_a, result.scenario_b) == (plain.scenario_a, plain.scenario_b)
    assert result.recommendation == "mfs"
    assert result.savings == 1389


# Education credits have no exception of their own for a separate return (IRC
# 25A(g)(6)): a spouse living apart who counts as unmarried (IRC 7703(b)) files
# as head of household, which is not a separate return. So the expenses stay
# without effect on the separate side and stay allowed.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("apart", LIVING_APART)
def test_education_expenses_of_spouses_living_apart_stay_allowed(
    year: int, apart: dict[str, bool]
) -> None:
    plain = _compare(_couple(year)).scenario_b
    for fields in (
        {"education_students": [EducationExpenseData(qualified_expenses=Decimal(4000))]},
        {"llc_expenses": Decimal(8000)},
    ):
        assert _compare(_couple(year, **fields, **apart)).scenario_b == plain


def _one_earner(year: int, wages: int, **fields: Any) -> TaxReturnInput:
    """A joint return entered with one person, as the page sends it."""
    alone = make(year, "mfs", wages, community_income_allocated=True, **fields)
    return alone.model_copy(
        update={"filing_status": FilingStatus.MFJ, "taxpayers": alone.taxpayers[:1]}
    )


# One person keeps the children on the one separate return. From 2021 a
# separate filer who lived apart from the spouse for the last 6 months of the
# year with a qualifying child can take the earned income credit (IRC
# 32(d)(2)(B)); the packs give a separate return none. 2024, wages 20,000, one
# child: the credit as an unmarried person is 4,213 (EIC Table), which the
# separate side lacked.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("apart", LIVING_APART)
@pytest.mark.parametrize("children", [{"qualifying_children": 1}, {"eic_only_children": 1}])
def test_one_person_living_apart_with_a_child_is_refused(
    year: int, apart: dict[str, bool], children: dict[str, int]
) -> None:
    with pytest.raises(ValueError, match="separate return of a spouse living apart") as refusal:
        _compare(_one_earner(year, 20000, **children, **apart))
    message = str(refusal.value)
    assert "Qualifying Children or EIC children, with the spouses living apart" in message
    assert "IRC 32(d)(2)" in message
    assert "Dependent Care" not in message
    assert REFUSAL not in message


def test_what_the_separate_side_lacked_for_a_child() -> None:
    assert values(make(2024, "hoh", 20000, qualifying_children=1))["credits.eic.final"] == 4213
    assert values(make(2024, "mfs", 20000, qualifying_children=1))["credits.eic.final"] == 0


# Living together, the same person compares as before. Joint: no tax, earned
# income credit 4,213 and additional child tax credit 1,700, refund 5,913.
# Separate: 20,000 - 14,600 = 5,400, Tax Table 543, covered by the child tax
# credit; additional child tax credit 2,000 - 543 = 1,457 and no earned income
# credit.
def test_one_person_living_together_with_a_child_compares_as_before() -> None:
    result = _compare(_one_earner(2024, 20000, qualifying_children=1))
    assert result.scenario_a.refund_or_owed == 5913
    assert result.scenario_b.refund_or_owed == 1457


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("apart", LIVING_APART)
def test_one_person_living_apart_with_care_expenses_is_refused(
    year: int, apart: dict[str, bool]
) -> None:
    with pytest.raises(ValueError, match="separate return of a spouse living apart") as refusal:
        _compare(_one_earner(year, 20000, **CARE, **apart))
    message = str(refusal.value)
    assert "Dependent Care Expenses Paid, with the spouses living apart" in message
    assert "Qualifying Children" not in message
    # Without either entry one person living apart is compared.
    plain = _compare(_one_earner(year, 20000))
    assert _compare(_one_earner(year, 20000, **apart)).scenario_b == plain.scenario_b


# ─── What the refusal tells the user to do ───────────────────


def test_the_advice_for_entries_that_can_be_cleared() -> None:
    with pytest.raises(ValueError, match=REFUSAL) as refusal:
        _compare(_couple(other_dependents=2))
    message = str(refusal.value)
    assert (
        "Clear those entries to compare the rest, or figure each spouse's separate return "
        "on the Calculate page."
    ) in message
    assert "cannot be left out" not in message
    # Cleared, the rest compares.
    assert _compare(_couple()).savings == 3


# A 2021 return needs the third payment (blank is refused) and 0 is right only
# if none was received, so "clear it" cannot be followed for an amount that
# was received. The same goes for the advance child tax credit.
def test_a_2021_payment_is_not_called_clearable() -> None:
    with pytest.raises(ValueError, match=REFUSAL) as refusal:
        _compare(_couple(2021, economic_impact_payment_3=Decimal(2800)))
    message = str(refusal.value)
    assert "Clear" not in message
    assert "Third Economic Impact Payment cannot be left out to get a comparison" in message
    assert "2021 needs the amount received, and 0 is right only if none was received" in message
    assert "figure each spouse's separate return on the Calculate page" in message
    assert "that spouse's share" in message
    # What clearing the field does on a 2021 return.
    with pytest.raises(ValueError, match="2021 needs the third economic impact payment"):
        _compare(_couple(2021, economic_impact_payment_3=None))


def test_a_2021_payment_beside_entries_that_can_be_cleared() -> None:
    with pytest.raises(ValueError, match=REFUSAL) as refusal:
        _compare(
            _couple(
                2021,
                qualifying_children=1,
                advance_child_tax_credit=Decimal(1500),
                economic_impact_payment_3=Decimal(4200),
            )
        )
    message = str(refusal.value)
    assert "Clear those entries" not in message
    assert "Clear the other entries to compare the rest" in message
    assert (
        "Advance Child Tax Credit Received and Third Economic Impact Payment cannot be "
        "left out that way"
    ) in message
    assert "0 is right only if none was received" in message


# The advice points a one-earner couple to the note on the page; the entries
# that the one-person comparison takes are the ones named.
def test_the_refusal_points_to_the_one_earner_note() -> None:
    with pytest.raises(ValueError, match=REFUSAL) as refusal:
        _compare(_couple(other_dependents=2))
    assert (
        "If only one spouse has anything to enter, the note under Filing Status on this "
        "page says how to compare with the Spouse section left blank."
    ) in str(refusal.value)


# ─── The figures the CHANGELOG gives for the two refused entries ──


def _separate_refund(wages: int, withheld: int, **fields: Any) -> Decimal:
    alone = make(
        2024,
        "mfs",
        primary={"w2s": [W2Data(wages=Decimal(wages), federal_withheld=Decimal(withheld))]},
        community_income_allocated=True,
        **fields,
    )
    return values(alone)["refund_or_owed"]


# A 2,000 carryover on the joint return: refund 2,005. A separate return deducts
# at most 1,500 (Schedule D line 21), so with the whole loss on one spouse's
# return the two get 1,942 and the joint return is better by 63; only when
# neither spouse has more than 1,500 of it is it better by 3.
@pytest.mark.parametrize(
    ("first", "second", "joint_is_better_by"),
    [(2000, 0, 63), (0, 2000, 63), (1600, 400, 15), (1500, 500, 3), (1000, 1000, 3)],
)
def test_the_carryover_figures(first: int, second: int, joint_is_better_by: int) -> None:
    joint = values(_couple(short_term_loss_carryover=Decimal(2000)))["refund_or_owed"]
    assert joint == 2005
    separate = _separate_refund(
        60000, 6000, short_term_loss_carryover=Decimal(first)
    ) + _separate_refund(50000, 5000, short_term_loss_carryover=Decimal(second))
    assert joint - separate == joint_is_better_by


# Two other dependents: better by 3 however they are claimed.
@pytest.mark.parametrize(("first", "second"), [(2, 0), (1, 1), (0, 2)])
def test_the_other_dependents_figures(first: int, second: int) -> None:
    joint = values(_couple(other_dependents=2))["refund_or_owed"]
    separate = _separate_refund(60000, 6000, other_dependents=first) + _separate_refund(
        50000, 5000, other_dependents=second
    )
    assert joint - separate == 3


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


# ─── A tie ───────────────────────────────────────────────────

TIE_FORM = {
    **COUPLE_FORM,
    "p_age": "70",
    "p_w2_0_wages": "12000",
    "p_w2_0_federal_withheld": "0",
    "s_age": "70",
    "s_w2_2_wages": "11000",
    "s_w2_2_federal_withheld": "0",
}


def _result_notice(html: str) -> str:
    results = html.split('id="comparison-results"')[1]
    return " ".join(results.split('class="notice notice-info')[1].split("</section>")[0].split())


# 2024, both 70: 23,000 of wages against a joint standard deduction of 32,300,
# and 12,000 and 11,000 against 16,150 each. Nobody owes or gets anything, and
# the page said "Choosing MFJ improves the federal outcome by $0".
def test_a_tie_is_not_a_recommendation() -> None:
    response = _post("/whatif", TIE_FORM)
    assert response.status_code == 200
    results = " ".join(response.text.split('id="comparison-results"')[1].split())
    assert 'MFJ — Federal Refund / Owed</div> <div class="value positive"> +$0' in results
    assert 'MFS — Federal Refund / Owed</div> <div class="value positive"> +$0' in results
    notice = _result_notice(response.text)
    assert "The federal outcome is the same either way" in notice
    assert "<strong>MFJ</strong> and <strong>MFS</strong>" in notice
    assert "Recommendation" not in notice
    assert "improves" not in notice
    assert "$0" not in notice
    assert "Federal returns only" in notice


# Wages of 100,000 are past the earned income credit with or without the combat
# pay, so the election changes nothing; the page said "Choosing NO ELECTION
# improves the federal outcome by $0".
def test_a_combat_pay_tie_is_not_a_recommendation() -> None:
    form = {
        "tax_year": "2024",
        "scenario": "combat_pay_election",
        "filing_status": "single",
        "qc_of_another": "no",
        "p_first": "Pat",
        "p_last": "Sample",
        "p_age": "30",
        "p_w2_0_wages": "100000",
        "p_combat_pay": "6000",
    }
    response = _post("/whatif", form)
    assert response.status_code == 200
    notice = _result_notice(response.text)
    assert "The federal outcome is the same either way" in notice
    assert "<strong>ELECT COMBAT PAY</strong> and <strong>NO ELECTION</strong>" in notice
    assert "Recommendation" not in notice
    assert "improves" not in notice
    assert "$0" not in notice


def test_a_difference_is_still_a_recommendation() -> None:
    response = _post("/whatif", COUPLE_FORM)
    notice = _result_notice(response.text)
    assert 'Recommendation: <span class="text-accent">MFJ</span>' in notice
    assert "Choosing <strong>MFJ</strong> improves the federal outcome by" in notice
    assert "the same either way" not in notice


# ─── The Filing Status select ────────────────────────────────

ONE_EARNER_FORM = {
    "tax_year": "2024",
    "scenario": "filing_status",
    "community_allocated": "1",
    "p_first": "Pat",
    "p_last": "Sample",
    "p_age": "40",
    "p_student": "no",
    "p_w2_0_wages": "60000",
    "p_w2_0_federal_withheld": "6000",
    "other_dependents": "2",
}


def _filing_status_hint() -> str:
    client = TestClient(app, base_url="http://localhost")
    page = client.get("/whatif").text
    field = page.split('<select name="filing_status">')[0].rsplit("<label>", 1)[1]
    hint = page.split('<select name="filing_status">')[1].split("</p>")[0]
    return " ".join((field + hint).split())


# The select is not ignored by the MFJ vs MFS comparison: it decides whether a
# spouse is sent, blank or not, and with two people the household entries are
# refused.
def test_the_filing_status_hint_says_what_the_select_does() -> None:
    hint = _filing_status_hint()
    assert hint.startswith("Filing Status</label>")
    assert "combat pay scenario" not in hint
    assert "Ignored" not in hint
    assert "both statuses are always run" in hint
    assert "Married Filing Jointly compares two spouses, also when the Spouse section is blank" in hint
    assert "leave the whole Spouse section blank, names included, and choose any other status" in hint
    assert "which gets every household entry" in hint
    assert "For 2021" in hint


# What the hint says, done on the page. Default select: two people, so Other
# Dependents is refused and the refusal points to the note. Any other status
# with a blank Spouse section: one person. Joint: 60,000 - 29,200 = 30,800,
# Tax Table 3,235 less 2 x 500 = 2,235, refund 3,765. Separate: 45,400 -> 5,219
# less 1,000 = 4,219, refund 1,781.
@pytest.mark.parametrize("status", ["single", "hoh", "qss"])
def test_a_one_earner_couple_can_follow_the_hint(status: str) -> None:
    refused = _post("/whatif", {**ONE_EARNER_FORM, "filing_status": "mfj"})
    assert refused.status_code == 400
    notice = refused.text.split('class="notice notice-error"')[1].split("</div>")[0]
    assert "Other Dependents" in notice
    assert "the note under Filing Status on this page" in notice

    response = _post("/whatif", {**ONE_EARNER_FORM, "filing_status": status})
    assert response.status_code == 200
    results = " ".join(response.text.split('id="comparison-results"')[1].split())
    assert 'MFJ — Federal Refund / Owed</div> <div class="value positive"> +$3,765' in results
    assert 'MFS — Federal Refund / Owed</div> <div class="value positive"> +$1,781' in results


# "Nothing about the other spouse can be entered this way."
@pytest.mark.parametrize("field", [{"s_65": "1"}, {"s_first": "Lee"}, {"s_tin": "itin"}])
def test_another_status_takes_no_spouse_entries(field: dict[str, str]) -> None:
    response = _post("/whatif", {**ONE_EARNER_FORM, "filing_status": "single", **field})
    assert response.status_code == 400
    assert "Spouse information was submitted but filing status is single" in response.text


# The hint's 2021 warning: a joint return entered with one person counts one
# person for the recovery rebate credit on both sides (1,400, not 2,800), and
# the one separate return is charged the whole payment: with two children and
# 5,600 received its credit is 3 x 1,400 - 5,600 = none, where half of the
# payment would leave 1,400.
def test_the_2021_warning_of_the_hint_is_what_the_engine_does() -> None:
    joint = values(_one_earner(2021, 60000))
    assert joint["input.rebate.persons"] == 1
    assert joint["credits.rebate.final"] == 1400
    paid: dict[str, Any] = {
        "qualifying_children": 2,
        "advance_child_tax_credit": Decimal(3000),
        "economic_impact_payment_3": Decimal(5600),
    }
    separate = values(make(2021, "mfs", 60000, community_income_allocated=True, **paid))
    assert separate["input.rebate.persons"] == 3
    assert separate["input.rebate.received"] == 5600
    assert separate["credits.rebate.final"] == 0


# 2021 on the page: the refusal of a payment that was received no longer says
# to clear it, which the next submit would refuse.
def test_the_page_does_not_say_to_clear_a_2021_payment() -> None:
    fields = {
        **COUPLE_FORM,
        "tax_year": "2021",
        "p_w2_0_wages": "86000",
        "p_w2_0_federal_withheld": "12000",
        "s_w2_2_wages": "75000",
        "s_w2_2_federal_withheld": "9000",
        "eip3": "2800",
    }
    response = _post("/whatif", fields)
    assert response.status_code == 400
    notice = response.text.split('class="notice notice-error"')[1].split("</div>")[0]
    assert "Third Economic Impact Payment" in notice
    assert "Clear" not in notice
    assert "0 is right only if none was received" in notice
    cleared = _post("/whatif", {**fields, "eip3": ""})
    assert cleared.status_code == 400
    assert "2021 needs the third economic impact payment received" in cleared.text
