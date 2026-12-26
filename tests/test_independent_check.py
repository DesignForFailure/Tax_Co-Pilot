# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regressions for wrong answers found by an independent review of 2021-2025.

Expected figures are worked from the IRS worksheet or statute named in each
test. All household data is synthetic.
"""

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from starlette.datastructures import FormData

from app.engine.calculator import CalculationEngine
from app.engine.scenario_checks import UnsupportedScenarioError
from app.engine.whatif import WhatIfEngine
from app.models.domain import (
    AdjustmentsData,
    EducationExpenseData,
    Form1099BData,
    Form1099SSAData,
    ItemizedDeductionData,
    StudentStatus,
    TaxpayerRole,
    TinType,
    W2Data,
)
from app.route_helpers.form_parsing import parse_tax_input_from_form
from app.services.form_mapper import map_return_run
from tests.test_historical_federal import PACKS, YEARS, make, values


def _pay(wages: int, **extra: Any) -> dict[str, Any]:
    return {"w2s": [W2Data(wages=Decimal(wages))], **extra}


# 1. 2025 State and Local Tax Deduction Worksheet (Schedule A instructions):
# reduce $40,000 by 30% of the excess, floor $10,000, then halve for MFS.
@pytest.mark.parametrize(
    ("status", "wages", "limit"),
    [
        ("mfs", 260000, 18500),
        ("mfs", 300000, 12500),
        ("mfs", 350000, 5000),
        ("mfs", 200000, 20000),
        ("single", 520000, 34000),
        ("mfj", 550000, 25000),
    ],
)
def test_salt_limit_in_the_phase_down(status: str, wages: int, limit: int) -> None:
    got = values(
        make(
            2025,
            status,
            wages,
            itemized_deductions=ItemizedDeductionData(state_local_taxes=Decimal("50000")),
            community_income_allocated=True,
        )
    )
    assert got["itemized.salt_total"] == limit


# 2. Schedule 8812 (2021) lines 14a-14i: the $500 credit counts only up to the
# tax available, so it cannot turn into refundable credit.
def _ctc_2021(advance: int) -> Any:
    return make(
        2021,
        "mfj",
        20000,
        qualifying_children=1,
        other_dependents=1,
        advance_child_tax_credit=Decimal(advance),
    )


@pytest.mark.parametrize(("advance", "refundable"), [(0, 3000), (1500, 1500), (3000, 0)])
def test_2021_refundable_credit_with_other_dependent(advance: int, refundable: int) -> None:
    got = values(_ctc_2021(advance))
    assert got["credits.actc.final"] == refundable
    assert got["credits.ctc.final"] == 0


def test_2021_advance_above_line_14e_is_refused() -> None:
    with pytest.raises(UnsupportedScenarioError, match="exceed"):
        values(_ctc_2021(3400))


# 3. IRC 32(d) and 21(e): the head of household rule for a nonresident spouse
# does not make the filer unmarried for these credits.
@pytest.mark.parametrize("year", YEARS)
def test_nonresident_spouse_head_of_household_gets_no_eic_or_care(year: int) -> None:
    fields: dict[str, Any] = {
        "nonresident_alien_spouse": True,
        "qualifying_children": 1,
        "dependent_care_expenses": Decimal("3000"),
        "dependent_care_qualifying_persons": 1,
        "state_of_residence": "GA",
    }
    married = values(make(year, "hoh", 20000, **fields))
    assert married["credits.eic.final"] == 0
    assert married["credits.care.final"] == 0
    # Separated-spouse exception: living apart all year with a qualifying person.
    apart = values(make(year, "hoh", 20000, lived_apart_all_year=True, **fields))
    assert apart["credits.eic.final"] > 0


# 4. Pub. 590-A: an MFS filer who lived apart all year uses the Single rules.
@pytest.mark.parametrize(
    ("year", "limit"), [(2021, 6000), (2022, 6000), (2023, 6500), (2024, 7000), (2025, 7000)]
)
@pytest.mark.parametrize("covered", ["filer", "spouse"])
def test_ira_when_living_apart(year: int, limit: int, covered: str) -> None:
    got = values(
        make(
            year,
            "mfs",
            60000,
            primary=_pay(60000, covered_by_retirement_plan=covered == "filer"),
            spouse_covered_by_retirement_plan=covered == "spouse",
            lived_apart_all_year=True,
            adjustments=AdjustmentsData(ira_contributions=Decimal("7000")),
            state_of_residence="GA",
        )
    )
    assert got["adjustments.ira"] == limit


# 5. IRC 32(c)(1)(A)(ii) and (c)(3)(C): no credit without a US home.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("children", [0, 1])
def test_no_us_home_no_eic(year: int, children: int) -> None:
    inputs = make(year, wages=8000, qualifying_children=0, us_main_home_over_half_year=False)
    if children:
        if year == 2021:
            return  # 2021 returns with children and no US home are refused
        inputs.qualifying_children = children
    assert values(inputs)["credits.eic.final"] == 0


# 6. Capital Loss Carryover Worksheet lines 1-4 start from taxable income even
# when it is negative.
@pytest.mark.parametrize("year", YEARS)
def test_carryover_keeps_loss_that_saved_no_tax(year: int) -> None:
    got = values(make(year, wages=5000, long_term_loss_carryover=Decimal("10000")))
    assert got["carryover.used"] == 0
    assert got["carryover.next_total"] == 10000


def test_carryover_partly_used() -> None:
    # 2024: AGI 13,000, less 14,600 is -1,600; plus the 3,000 loss is 1,400.
    got = values(make(2024, wages=16000, long_term_loss_carryover=Decimal("10000")))
    assert got["carryover.used"] == 1400
    assert got["carryover.next_total"] == 8600


# Smaller items.


def test_tips_count_only_for_a_spouse_with_a_social_security_number() -> None:
    """Schedule 1-A: whoever received the tips needs a valid SSN."""
    spouse = _pay(20000, tin_type=TinType.ITIN, qualified_tips=Decimal("10000"))
    got = values(make(2025, "mfj", 50000, spouse=spouse))
    assert got["taxable_income"] == 70000 - 31500


def test_joint_web_form_counts_a_blank_spouse() -> None:
    form = FormData(
        {
            "tax_year": "2021",
            "filing_status": "mfj",
            "p_first": "Test",
            "p_last": "Person",
            "p_w2_0_wages": "50000",
            "eip3": "0",
        }
    )
    inputs = parse_tax_input_from_form(form, YEARS)
    assert [tp.role for tp in inputs.taxpayers] == [TaxpayerRole.PRIMARY, TaxpayerRole.SPOUSE]
    assert values(inputs)["credits.rebate.final"] == 2800


def test_each_spouse_chooses_the_combat_pay_election() -> None:
    """Pub. 596: one spouse may include combat pay without the other.

    2024 joint, one child: wages 8,000 give 2,729; adding only the second
    spouse's 5,000 reaches the 4,213 maximum; adding all 45,000 gives nothing.
    """
    got = values(
        make(
            2024,
            "mfj",
            primary=_pay(8000, nontaxable_combat_pay=Decimal("40000")),
            spouse={"nontaxable_combat_pay": Decimal("5000")},
            qualifying_children=1,
        )
    )
    assert got["credits.eic.final"] == 4213


def test_eic_only_children_count() -> None:
    """A student aged 18-23 is an EIC child but not a child tax credit child."""
    got = values(make(2024, wages=15000, other_dependents=1, eic_only_children=1))
    assert got["credits.eic.final"] == 4213


# Community property question.


@pytest.mark.parametrize(
    ("status", "fields", "message"),
    [
        ("mfs", {"state_of_residence": ""}, "state is blank"),
        ("mfs", {"state_of_residence": "TX"}, "community property"),
        ("hoh", {"nonresident_alien_spouse": True, "state_of_residence": "TX"}, "879"),
        ("hoh", {"nonresident_alien_spouse": True}, "state is blank"),
    ],
)
def test_community_property_question(status: str, fields: dict[str, Any], message: str) -> None:
    with pytest.raises(UnsupportedScenarioError, match=message):
        values(make(2024, status, 50000, **fields))


def test_domicile_overrides_residence() -> None:
    elsewhere = _pay(50000, domicile_state="GA")
    values(make(2024, "mfs", primary=elsewhere, state_of_residence="TX"))
    with pytest.raises(UnsupportedScenarioError, match="community property"):
        values(make(2024, "mfs", primary=_pay(50000, domicile_state="TX"), state_of_residence="GA"))


def test_nonresident_spouse_message_keeps_earned_income_with_the_earner() -> None:
    with pytest.raises(UnsupportedScenarioError, match="earned income stays"):
        values(
            make(2024, "mfs", 50000, nonresident_alien_spouse=True, state_of_residence="TX")
        )


def test_calculate_page_lists_what_is_not_calculated() -> None:
    page = Path("app/templates/pages/calculate.html").read_text()
    for item in (
        "Capital gain distributions",
        "Foreign tax credit",
        "199A",
        "box 10",
        "Alternative minimum tax",
        "Kiddie tax",
        "28% rate gain",
        "Excess Social Security",
        "Premium tax credit",
        "Foreign earned income exclusion",
        "section 1250",
    ):
        assert item in page
    assert "199A" in Path("ROADMAP.md").read_text()




# Recheck. IRC 32(c)(1)(A)(ii)(II): without a child, the filer or the spouse must
# be 25-64 (2021: at least 19), so a blank age cannot stand in for one.
def _childless_joint(year: int, ages: tuple[int | None, int | None]) -> Any:
    return make(
        year,
        "mfj",
        9000,
        primary={"age_at_year_end": ages[0]},
        spouse={"age_at_year_end": ages[1]},
    )


@pytest.mark.parametrize(
    ("year", "ages"),
    [(2024, (70, None)), (2024, (22, None)), (2024, (None, None)), (2021, (18, None))],
)
def test_childless_joint_eic_asks_for_a_blank_age(
    year: int, ages: tuple[int | None, int | None]
) -> None:
    with pytest.raises(UnsupportedScenarioError, match="age at year end"):
        values(_childless_joint(year, ages))


@pytest.mark.parametrize(
    ("year", "ages", "credit"),
    [(2024, (70, 22), 0), (2024, (30, None), 632), (2024, (None, 40), 632)],
)
def test_childless_joint_eic_with_a_deciding_age(
    year: int, ages: tuple[int | None, int | None], credit: int
) -> None:
    assert values(_childless_joint(year, ages))["credits.eic.final"] == credit


def test_blank_age_is_not_asked_when_it_changes_nothing() -> None:
    got = values(make(2024, "mfj", 90000, primary={"age_at_year_end": 70}))
    assert got["credits.eic.final"] == 0


# Capital Loss Carryover Worksheet: line 1 is Form 1040 line 11 minus line 14 and
# stays negative, so line 4 (lines 1 + 2, not below zero) is zero and nothing of
# a 5,000 loss is used up.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize(
    ("status", "extra"),
    [
        ("mfs", {"spouse_itemizes": True, "community_income_allocated": True}),
        ("single", {"can_be_claimed_as_dependent": True}),
    ],
)
def test_carryover_with_negative_agi(year: int, status: str, extra: dict[str, Any]) -> None:
    loss = Form1099BData(proceeds=Decimal(0), cost_basis=Decimal(5000), is_long_term=True)
    got = values(make(year, status, 0, primary={"form_1099_bs": [loss]}, **extra))
    assert got["carryover.next_total"] == 5000


@pytest.mark.parametrize("domicile", ["TEXAS", "XT", "T X"])
def test_mistyped_domicile_does_not_skip_the_community_question(domicile: str) -> None:
    with pytest.raises(UnsupportedScenarioError, match="two-letter"):
        values(make(2024, "mfs", 50000, primary={"domicile_state": domicile}))


def test_mistyped_residence_does_not_skip_the_community_question() -> None:
    with pytest.raises(UnsupportedScenarioError, match="two-letter"):
        values(make(2024, "mfs", 50000, state_of_residence="Texs"))


def test_lowercase_domicile_with_spaces_is_still_recognized() -> None:
    with pytest.raises(UnsupportedScenarioError, match="TX"):
        values(make(2024, "mfs", 50000, primary={"domicile_state": " tx "}))


def test_student_eic_field_says_where_else_to_count_the_child() -> None:
    page = Path("app/templates/pages/calculate.html").read_text()
    assert "not counted in Qualifying Children" in page
    assert "Other Dependents" in page.split('name="eic_only_children"')[0][-600:]
    whatif = Path("app/templates/pages/whatif.html").read_text()
    assert 'name="p_age"' in whatif
    assert 'name="s_age"' in whatif


# 2025 Schedule 8812 instructions: without the taxpayer's SSN there is no CTC or
# ACTC, and the $500 credit for other dependents is never refundable.
@pytest.mark.parametrize("status", ["single", "hoh"])
def test_2025_other_dependent_credit_is_not_refunded_without_an_ssn(status: str) -> None:
    got = values(
        make(
            2025,
            status,
            10000,
            primary={"tin_type": TinType.ITIN},
            qualifying_children=1,
            other_dependents=1,
        )
    )
    assert got["credits.actc.final"] == 0


def test_2025_refundable_child_credit_with_an_ssn_is_unchanged() -> None:
    got = values(make(2025, "single", 10000, qualifying_children=1, other_dependents=1))
    assert got["credits.actc.final"] == 1125


# Pub. 915 Worksheet 1, lines 9 and 11: a qualifying surviving spouse uses
# $25,000 and $9,000, like a single filer.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize(
    ("benefits", "wages", "taxable"), [(24000, 30000, 11300), (40000, 45000, 30850)]
)
def test_qss_social_security_thresholds(
    year: int, benefits: int, wages: int, taxable: int
) -> None:
    ssa = Form1099SSAData(total_benefits=Decimal(benefits))
    got = values(make(year, "qss", primary=_pay(wages, form_1099_ssas=[ssa])))
    assert got["gross_income.social_security"] == taxable


def _packet(inputs: Any) -> Any:
    return map_return_run(CalculationEngine(PACKS[inputs.tax_year], inputs).run())


# 2021 Form 1040 lines 30 (recovery rebate) and 31 (Schedule 3, including the
# refundable dependent care credit) are part of the line 33 payments.
def test_2021_form_lines_30_and_31() -> None:
    packet = _packet(
        make(
            2021,
            "single",
            40000,
            qualifying_children=1,
            dependent_care_qualifying_persons=1,
            dependent_care_expenses=Decimal(4000),
        )
    )
    f = packet.form_1040
    assert f.line_30 == 2800
    assert f.line_31 == 2000
    assert f.line_12 == 12550
    assert packet.consistency_errors == []


def test_2025_form_line_13b() -> None:
    packet = _packet(make(2025, "single", 50000, primary=_pay(50000, qualified_tips=1000)))
    assert packet.form_1040.line_13b == 1000


def test_form_view_shows_lines_30_31_and_13b() -> None:
    page = Path("app/templates/pages/forms_view.html").read_text()
    for name in ("line_13b", "line_30", "line_31"):
        assert f"packet.form_1040.{name}" in page


# Form 8863 Credit Limit Worksheet (2024): line 7 is the smaller of the credit
# and the tax, and that amount goes to Schedule 3 line 3 and Form 1040 line 21.
# The pack applies the limit only in line 22, so the view says what line 21 is.
# Single, wages 30,000: 30,000 - 14,600 = 15,400; Tax Table row 15,400-15,450:
# 1,160 + 12% x (15,425 - 11,600) = 1,619. Credit 2,000 + 25% x 2,000 = 2,500,
# none of it refundable for this filer of 20, so line 22 and the refund are 0.
def test_form_view_says_line_21_is_before_the_tax_limit() -> None:
    page = Path("app/templates/pages/forms_view.html").read_text()
    assert "Line 21 is the total before each credit's limit worksheet" in page
    inputs = make(
        2024,
        "single",
        primary=_pay(30000, age_at_year_end=20, student_status=StudentStatus.FULL_TIME),
        education_students=[EducationExpenseData(qualified_expenses=Decimal(4000))],
        earned_income_under_half_support=True,
        parent_alive_at_year_end=True,
    )
    f = _packet(inputs).form_1040
    assert (f.line_16, f.line_22, f.line_29, f.line_34, f.line_37) == (1619, 0, 0, 0, 0)


# Every input a 2021 return needs must be on the what-if page too.
def test_what_if_page_has_the_2021_fields() -> None:
    page = Path("app/templates/pages/whatif.html").read_text()
    for name in ("eip3", "advance_ctc", "children_under_6", "no_us_home"):
        assert f'name="{name}"' in page


@pytest.mark.parametrize("page_name", ["calculate", "whatif"])
def test_pages_warn_about_the_two_2021_rules(page_name: str) -> None:
    page = Path(f"app/templates/pages/{page_name}.html").read_text()
    assert "2019 earned income" in page
    assert "at least age 24" in page


@pytest.mark.parametrize(
    "item",
    [
        "2019 earned income",
        "at least age 24",
        "4137",
        "Part II-B",
        "SSA-1099 and RRB-1099",
        "$250 a month",
        "combat pay cannot be elected",
        "Enter the net profit as a 1099-NEC row",
        "taxable scholarship or fellowship grant",
        "born on January 1",
        "33% and 38%",
        "Roth IRA contributions",
        "keeps the rules it was copied with",
        "no Medicare tax withheld",
        "Form 1040 line 21",
    ],
)
def test_every_known_gap_is_listed(item: str) -> None:
    calculate = Path("app/templates/pages/calculate.html").read_text()
    notice = calculate.split("Not Calculated")[1].split("</ul>")[0]
    assert item in notice
    assert item in Path("ROADMAP.md").read_text().split("### M41")[1].split("## Phase")[0]


def test_2021_what_if_runs_from_its_form_fields() -> None:
    form = FormData(
        {
            "tax_year": "2021",
            "filing_status": "mfj",
            "community_allocated": "1",
            "p_first": "A",
            "p_last": "B",
            "p_age": "30",
            "p_w2_0_wages": "40000",
            "s_age": "30",
            "eip3": "0",
        }
    )
    inputs = parse_tax_input_from_form(form, YEARS)
    assert WhatIfEngine(PACKS[2021]).compare_filing_status(inputs).scenario_a.total_tax > 0


# IRC 25A(g)(3) and 25B(c)(2)(A): education and saver's credits are barred only
# when the dependency is actually claimed (Form 8863 instructions, "Who can
# claim a credit").
def _student(year: int, *, unclaimed: bool, age: int = 20, **fields: Any) -> Any:
    return make(
        year,
        "single",
        20000,
        primary=_pay(20000, age_at_year_end=age, retirement_savings_contributions=1000),
        can_be_claimed_as_dependent=True,
        dependency_not_claimed=unclaimed,
        **fields,
    )


@pytest.mark.parametrize("year", YEARS)
def test_unclaimed_dependent_gets_lifetime_learning_and_savers_credit(year: int) -> None:
    got = values(_student(year, unclaimed=True, llc_expenses=Decimal(5000)))
    assert got["credits.edu.llc"] == 1000
    assert got["credits.saver.final"] > 0
    claimed = values(_student(year, unclaimed=False, llc_expenses=Decimal(5000)))
    assert claimed["credits.edu.llc"] == 0
    assert claimed["credits.saver.final"] == 0


# Form 8863 line 7: under 24 with the line 7 conditions met (here age 18, earned
# income under half of support, a parent alive, not a joint return) the American
# opportunity credit is not refundable, so the whole $2,500 stays nonrefundable.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize(("age", "refundable"), [(18, 0), (30, 1000)])
def test_unclaimed_dependent_american_opportunity_credit(
    year: int, age: int, refundable: int
) -> None:
    students = [EducationExpenseData(qualified_expenses=Decimal(4000))]
    got = values(
        _student(
            year,
            unclaimed=True,
            age=age,
            education_students=students,
            earned_income_under_half_support=True,
            parent_alive_at_year_end=True,
        )
    )
    assert got["credits.edu.aotc_refundable"] == refundable
    assert got["credits.edu.aotc_nonrefundable"] == 2500 - refundable


def test_unclaimed_dependent_box_is_read_from_the_form() -> None:
    form = FormData(
        {
            "tax_year": "2024",
            "filing_status": "single",
            "p_first": "A",
            "p_last": "B",
            "claimed_dependent": "1",
            "dependency_not_claimed": "1",
        }
    )
    assert parse_tax_input_from_form(form, YEARS).dependency_not_claimed
    page = Path("app/templates/pages/calculate.html").read_text()
    assert 'name="dependency_not_claimed"' in page


# Pub. 590-A: a spouse's IRA deduction is on the same return only when it is
# joint.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("status", ["single", "mfs", "hoh", "qss"])
def test_spouse_ira_contribution_needs_a_joint_return(year: int, status: str) -> None:
    adjustments = AdjustmentsData(spouse_ira_contributions=Decimal(6000))
    with pytest.raises(UnsupportedScenarioError, match="joint return"):
        values(
            make(year, status, 60000, adjustments=adjustments, community_income_allocated=True)
        )


def test_spouse_ira_contribution_on_a_joint_return() -> None:
    adjustments = AdjustmentsData(spouse_ira_contributions=Decimal(6000))
    got = values(make(2024, "mfj", 60000, adjustments=adjustments))
    assert got["adjustments.ira"] == 6000


# IRC 32(c)(1) and Pub. 596 Rules 10 and 12: with a qualifying child only a
# qualifying child of another taxpayer is barred; without one, any dependent is.
def _claimable_parent(year: int, answer: bool | None, **fields: Any) -> Any:
    return make(
        year,
        "single",
        4000,
        primary={"age_at_year_end": 30},
        can_be_claimed_as_dependent=True,
        qualifying_child_of_another=answer,
        **fields,
    )


@pytest.mark.parametrize("year", YEARS)
def test_claimable_qualifying_relative_with_a_child_gets_the_eic(year: int) -> None:
    fields = {"eic_only_children": 1}
    got = values(_claimable_parent(year, False, **fields))["credits.eic.final"]
    independent = make(
        year, "single", 4000, primary={"age_at_year_end": 30}, eic_only_children=1
    )
    assert got == values(independent)["credits.eic.final"] > 0
    assert values(_claimable_parent(year, True, **fields))["credits.eic.final"] == 0


def test_claimable_parent_is_asked_when_it_changes_the_eic() -> None:
    with pytest.raises(UnsupportedScenarioError, match="qualifying child of"):
        values(_claimable_parent(2025, None, eic_only_children=1))


@pytest.mark.parametrize("answer", [None, False])
def test_claimable_childless_filer_still_gets_no_eic(answer: bool | None) -> None:
    assert values(_claimable_parent(2025, answer))["credits.eic.final"] == 0


# IRC 221(c) and the Student Loan Interest worksheet: barred when claimed.
@pytest.mark.parametrize("year", YEARS)
def test_unclaimed_dependent_keeps_student_loan_interest(year: int) -> None:
    adjustments = AdjustmentsData(student_loan_interest=Decimal(1000))
    got = values(_student(year, unclaimed=True, adjustments=adjustments))
    assert got["adjustments.student_loan"] == 1000
    claimed = values(_student(year, unclaimed=False, adjustments=adjustments))
    assert claimed["adjustments.student_loan"] == 0


@pytest.mark.parametrize(("answer", "expected"), [("", None), ("yes", True), ("no", False)])
def test_qualifying_child_answer_is_read_from_the_form(
    answer: str, expected: bool | None
) -> None:
    form = FormData(
        {
            "tax_year": "2024",
            "filing_status": "single",
            "p_first": "A",
            "p_last": "B",
            "qc_of_another": answer,
        }
    )
    assert parse_tax_input_from_form(form, YEARS).qualifying_child_of_another is expected
    page = Path("app/templates/pages/calculate.html").read_text()
    assert 'name="qc_of_another"' in page


# IRC 224(f), 225(e), 151(d)(5)(C)(v), 221(e)(2) and 25A(g)(6): a married person
# gets these only on a joint return. Head of household through a nonresident
# spouse is still married unless IRC 7703(b) applies.
def _married_hoh(year: int, *, lived_apart: bool, **fields: Any) -> Any:
    fields.setdefault(
        "primary", _pay(50000, qualified_overtime=5000, age_at_year_end=40)
    )
    return make(
        year,
        "hoh",
        50000,
        nonresident_alien_spouse=True,
        lived_apart_all_year=lived_apart,
        state_of_residence="GA",
        **fields,
    )


def test_married_head_of_household_gets_no_tips_overtime_or_senior_deduction() -> None:
    primary = _pay(50000, qualified_overtime=5000, qualified_tips=1000, is_65_or_older=True)
    got = values(_married_hoh(2025, lived_apart=False, primary=primary))
    assert got["schedule1a.overtime"] == 0
    assert got["schedule1a.tips"] == 0
    assert got["schedule1a.senior"] == 0


def test_head_of_household_living_apart_with_a_child_keeps_overtime() -> None:
    got = values(_married_hoh(2025, lived_apart=True, qualifying_children=1))
    assert got["schedule1a.overtime"] == 5000


@pytest.mark.parametrize("year", YEARS)
def test_married_head_of_household_gets_no_student_loan_or_education_benefit(year: int) -> None:
    fields: dict[str, Any] = {
        "adjustments": AdjustmentsData(student_loan_interest=Decimal(1000)),
        "llc_expenses": Decimal(5000),
    }
    got = values(_married_hoh(year, lived_apart=False, **fields))
    assert got["adjustments.student_loan"] == 0
    assert got["credits.edu.llc"] == 0
    apart = values(_married_hoh(year, lived_apart=True, qualifying_children=1, **fields))
    assert apart["adjustments.student_loan"] == 1000
    assert apart["credits.edu.llc"] > 0
