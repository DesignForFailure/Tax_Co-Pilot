# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regressions for wrong answers found by an independent review of 2021-2025.

Expected figures are worked from the IRS worksheet or statute named in each
test. All household data is synthetic.
"""

from decimal import Decimal
from typing import Any

import pytest
from starlette.datastructures import FormData

from app.engine.scenario_checks import UnsupportedScenarioError
from app.models.domain import (
    AdjustmentsData,
    Form1099BData,
    ItemizedDeductionData,
    TaxpayerRole,
    TinType,
    W2Data,
)
from app.route_helpers.form_parsing import parse_tax_input_from_form
from tests.test_historical_federal import YEARS, make, values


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
    from pathlib import Path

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
    from pathlib import Path

    page = Path("app/templates/pages/calculate.html").read_text()
    assert "not counted in Qualifying Children" in page
    assert "Other Dependents" in page.split('name="eic_only_children"')[0][-600:]
    whatif = Path("app/templates/pages/whatif.html").read_text()
    assert 'name="p_age"' in whatif
    assert 'name="s_age"' in whatif
