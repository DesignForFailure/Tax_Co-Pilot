# SPDX-License-Identifier: AGPL-3.0-or-later
"""Social Security Benefits Worksheet, line 6: every Schedule 1 line it names.

Form 1040 instructions (2021-2025), Social Security Benefits Worksheet—Lines 6a
and 6b, line 6: "Enter the total of the amounts from Schedule 1, lines 11
through 20, and 23 and 25". Lines 12 (reservists) and 14 (Armed Forces moving
expenses) are in that range; line 21 (student loan interest) is not. Each
expected figure is worked through the worksheet in the comment above its test.
All people and amounts are made up.
"""

import re
from decimal import Decimal
from pathlib import Path

import pytest
from starlette.datastructures import FormData

from app.engine.calculator import CalculationEngine
from app.engine.rule_loader import RulePack
from app.models.domain import (
    AdjustmentsData,
    Form1099INTData,
    Form1099SSAData,
    TaxReturnInput,
    W2Data,
)
from app.route_helpers.form_parsing import parse_tax_input_from_form
from tests.test_historical_federal import PACKS, YEARS, make, values

PAGES = Path("app/templates/pages")


def _person(wages: int, benefits: int, **extra: object) -> dict[str, object]:
    person: dict[str, object] = {"w2s": [W2Data(wages=Decimal(wages))] if wages else [], **extra}
    if benefits:
        person["form_1099_ssas"] = [Form1099SSAData(total_benefits=Decimal(benefits))]
    return person


def _ss(inputs: TaxReturnInput) -> Decimal:
    return values(inputs)["gross_income.social_security"]


# The example in issue #102. Line 2: 10,000. Line 3: 30,000. Line 5: 40,000.
# Line 6: 3,000 (Schedule 1 line 14). Line 7: 37,000. Line 8: 25,000. Line 9:
# 12,000. Line 10: 9,000. Line 11: 3,000. Line 12: 9,000. Line 13: 4,500.
# Line 14: 4,500. Line 15: 2,550. Line 16: 7,050. Line 17: 17,000. Line 18: 7,050.
# AGI: 30,000 + 7,050 - 3,000 = 34,050, less the year's standard deduction.
# Tax is the Tax Table row midpoint: e.g. 2024, 19,450 to 19,500, 19,475:
# 1,160 + 12% of 7,875 = 2,105.
@pytest.mark.parametrize(
    ("year", "taxable_income", "tax"),
    [
        (2021, 21500, 2384),
        (2022, 21100, 2330),
        (2023, 20200, 2207),
        (2024, 19450, 2105),
        (2025, 18300, 1961),
    ],
)
def test_moving_expenses_reduce_taxable_benefits(year: int, taxable_income: int, tax: int) -> None:
    person = _person(30000, 20000, active_duty_moving_expenses=Decimal("3000"))
    got = values(make(year, "single", primary=person))
    assert got["gross_income.ss_provisional"] == 37000
    assert got["gross_income.social_security"] == 7050
    assert got["agi.total"] == 34050
    assert got["taxable_income"] == taxable_income
    assert got["tax.brackets"] == tax


# Same figures with the $3,000 on Schedule 1 line 12 instead of line 14.
@pytest.mark.parametrize("year", YEARS)
def test_reservist_travel_reduces_taxable_benefits(year: int) -> None:
    person = _person(30000, 20000, reservist_travel_expenses=Decimal("3000"))
    assert _ss(make(year, "single", primary=person)) == 7050


# Line 6: 2,000 + 1,500 = 3,500. Line 7: 36,500. Line 9: 11,500. Line 11: 2,500.
# Line 14: 4,500. Line 15: 2,125. Line 16: 6,625.
@pytest.mark.parametrize("year", YEARS)
def test_both_lines_are_added(year: int) -> None:
    person = _person(
        30000,
        20000,
        active_duty_moving_expenses=Decimal("2000"),
        reservist_travel_expenses=Decimal("1500"),
    )
    assert _ss(make(year, "single", primary=person)) == 6625


# Line 5: 8,000 + 20,000 = 28,000. Line 6: 4,000. Line 7: 24,000, not more than
# the 25,000 on line 8, so no benefits are taxable.
@pytest.mark.parametrize("year", YEARS)
def test_expenses_can_bring_income_under_the_base_amount(year: int) -> None:
    person = _person(20000, 16000, active_duty_moving_expenses=Decimal("4000"))
    got = values(make(year, "single", primary=person))
    assert got["gross_income.social_security"] == 0
    assert got["agi.total"] == 16000


# Line 5: 2,000 + 2,000 = 4,000. Line 6: 5,000 is not less than line 5: none taxable.
@pytest.mark.parametrize("year", YEARS)
def test_line_6_at_least_line_5_means_nothing_is_taxable(year: int) -> None:
    person = _person(2000, 4000, active_duty_moving_expenses=Decimal("5000"))
    assert _ss(make(year, "single", primary=person)) == 0


# Joint return, one spouse's move and the other's reserve travel. Line 2: 15,000.
# Line 5: 55,000. Line 6: 5,000. Line 7: 50,000. Line 8: 32,000. Line 9: 18,000.
# Line 10: 12,000. Line 11: 6,000. Line 13: 6,000. Line 14: 6,000. Line 15: 5,100.
# Line 16: 11,100. Line 17: 25,500.
@pytest.mark.parametrize("year", YEARS)
def test_joint_return_adds_both_spouses_expenses(year: int) -> None:
    inputs = make(
        year,
        "mfj",
        primary=_person(40000, 30000, active_duty_moving_expenses=Decimal("3000")),
        spouse={"reservist_travel_expenses": Decimal("2000")},
    )
    assert _ss(inputs) == 11100


# Married filing separately, lived with the spouse: line 16 is 85% of line 7.
# Line 5: 6,000 + 5,000 = 11,000. Line 6: 2,000. Line 7: 9,000. Line 16: 7,650.
# Line 17: 10,200. Living apart all year uses the single amounts: 7,050 as above.
@pytest.mark.parametrize("year", YEARS)
def test_married_filing_separately(year: int) -> None:
    together = _person(5000, 12000, active_duty_moving_expenses=Decimal("2000"))
    assert _ss(make(year, "mfs", primary=together)) == 7650
    apart = _person(30000, 20000, active_duty_moving_expenses=Decimal("3000"))
    assert _ss(make(year, "mfs", primary=apart, lived_apart_all_year=True)) == 7050


# Line 21 is not on line 6: $2,500 of student loan interest leaves the taxable
# benefits at 7,050. Its own worksheet starts from line 9 of the return
# (37,050) less the same Schedule 1 lines (3,000): 34,050, under every year's
# phaseout, so all $2,500 is deducted. AGI: 37,050 - 3,000 - 2,500 = 31,550.
@pytest.mark.parametrize("year", YEARS)
def test_student_loan_interest_is_not_on_line_6(year: int) -> None:
    person = _person(30000, 20000, active_duty_moving_expenses=Decimal("3000"))
    adjustments = AdjustmentsData(student_loan_interest=Decimal("2500"))
    got = values(make(year, "single", primary=person, adjustments=adjustments))
    assert got["gross_income.ss_provisional"] == 37000
    assert got["gross_income.social_security"] == 7050
    assert got["adjustments.student_loan"] == 2500
    assert got["agi.total"] == 31550


# Fewer taxable benefits lower the student loan worksheet's income too.
# Line 2: 30,000. Line 5: 80,000. Line 6: 3,000. Line 7: 77,000. Line 9: 52,000.
# Line 11: 43,000. Line 14: 4,500. Line 15: 36,550. Line 16: 41,050 (line 17:
# 51,000). Student loan worksheet line 4: 50,000 + 41,050 - 3,000 = 88,050.
# 2023: (88,050 - 75,000) / 15,000 = 0.870; 2,500 x 0.130 = 325.
# 2024: (88,050 - 80,000) / 15,000 = 0.537; 2,500 x 0.463 = 1,157.50.
# 2025: (88,050 - 85,000) / 15,000 = 0.203; 2,500 x 0.797 = 1,992.50.
# 2021 and 2022: 88,050 is over the 85,000 ceiling.
@pytest.mark.parametrize(
    ("year", "deduction"), [(2021, 0), (2022, 0), (2023, 325), (2024, 1158), (2025, 1993)]
)
def test_student_loan_phaseout_uses_the_lower_benefits(year: int, deduction: int) -> None:
    person = _person(50000, 60000, active_duty_moving_expenses=Decimal("3000"))
    adjustments = AdjustmentsData(student_loan_interest=Decimal("2500"))
    got = values(make(year, "single", primary=person, adjustments=adjustments))
    assert got["gross_income.social_security"] == 41050
    assert got["adjustments.sli_magi"] == 88050
    assert got["adjustments.student_loan"] == deduction


# Line 20 with line 14. Line 6: 2,000 + 3,000 = 5,000. Line 7: 35,000. Line 9:
# 10,000. Line 11: 1,000. Line 14: 4,500. Line 15: 850. Line 16: 5,350.
# Nobody here is covered by a workplace plan (the active-duty box is not
# ticked), so the whole $2,000 is deductible and this worksheet may be used;
# with a plan the return goes through Pub. 590-A Appendix B.
@pytest.mark.parametrize("year", YEARS)
def test_ira_deduction_and_moving_expenses(year: int) -> None:
    person = _person(30000, 20000, active_duty_moving_expenses=Decimal("3000"))
    adjustments = AdjustmentsData(ira_contributions=Decimal("2000"))
    assert _ss(make(year, "single", primary=person, adjustments=adjustments)) == 5350


# Lines 11, 12 and 13 together. Educator expenses are limited to $250 for 2021
# and $300 from 2022 (Schedule 1 line 11 instructions).
# 2021: line 6: 250 + 700 + 1,000 = 1,950. Line 7: 9,000 + 31,000 - 1,950 =
# 38,050. Line 9: 13,050. Line 11: 4,050. Line 15: 3,442.50. Line 16: 7,942.50.
# 2022 on: line 6: 2,000. Line 7: 38,000. Line 11: 4,000. Line 15: 3,400. Line 16: 7,900.
@pytest.mark.parametrize(
    ("year", "taxable"),
    [(2021, "7942.50"), (2022, "7900"), (2023, "7900"), (2024, "7900"), (2025, "7900")],
)
def test_educator_reservist_and_hsa_lines(year: int, taxable: str) -> None:
    person = _person(31000, 18000, reservist_travel_expenses=Decimal("700"))
    adjustments = AdjustmentsData(
        educator_expenses=Decimal("300"), hsa_contributions=Decimal("1000")
    )
    inputs = make(year, "single", primary=person, adjustments=adjustments)
    assert _ss(inputs) == Decimal(taxable)


# Tax-exempt interest (line 4) still counts. Line 5: 10,000 + 26,000 + 4,000 =
# 40,000. Line 6: 1,000. Line 7: 39,000. Line 9: 14,000. Line 11: 5,000.
# Line 14: 4,500. Line 15: 4,250. Line 16: 8,750.
@pytest.mark.parametrize("year", YEARS)
def test_tax_exempt_interest_with_reservist_travel(year: int) -> None:
    person = _person(
        26000,
        20000,
        reservist_travel_expenses=Decimal("1000"),
        form_1099_ints=[
            Form1099INTData(interest_income=Decimal("0"), tax_exempt_interest=Decimal("4000"))
        ],
    )
    assert _ss(make(year, "single", primary=person)) == 8750


# Unchanged results. Without either expense: line 7 is 40,000, line 9 is 15,000,
# line 11 is 6,000, line 16 is 4,500 + 5,100 = 9,600. With the 85% limit
# binding: line 5 is 90,000, line 7 is 87,000, line 16 is 49,550, line 17 is
# 17,000, as it was before the correction. Without benefits the expenses only
# reduce AGI: 50,000 - 3,500 = 46,500.
@pytest.mark.parametrize("year", YEARS)
def test_returns_the_correction_does_not_touch(year: int) -> None:
    assert _ss(make(year, "single", primary=_person(30000, 20000))) == 9600
    capped = _person(80000, 20000, active_duty_moving_expenses=Decimal("3000"))
    got = values(make(year, "single", primary=capped))
    assert got["gross_income.social_security"] == 17000
    assert got["agi.total"] == 94000
    no_benefits = _person(
        50000,
        0,
        active_duty_moving_expenses=Decimal("2000"),
        reservist_travel_expenses=Decimal("1500"),
    )
    got = values(make(year, "single", primary=no_benefits))
    assert got["gross_income.social_security"] == 0
    assert got["agi.total"] == 46500


# Illinois subtracts the federally taxed benefits from federal AGI, so the
# correction leaves its base at wages less the moving expenses: 27,000.
def test_illinois_base_income_is_unchanged() -> None:
    person = _person(30000, 20000, active_duty_moving_expenses=Decimal("3000"))
    inputs = make(2024, "single", primary=person, state_of_residence="IL")
    illinois = RulePack.load(Path("rule_packs/state/IL/2024"))
    federal = RulePack.load(Path("rule_packs/federal/2024"))
    engine = CalculationEngine(federal, inputs, state_packs={"IL": illinois})
    engine.run()
    assert engine.resolved["fed.2024.gross_income.social_security"] == 7050
    assert engine.resolved["il.2024.agi"] == 27000


# The pages and the CSV import have no field for benefits (SSA-1099, RRB-1099),
# so a posted amount goes nowhere and the return is figured without it. Until a
# field exists the page, the roadmap and the README say so. The issue's return
# without its benefits, 2024, single: AGI 30,000 - 3,000 = 27,000; taxable
# income 27,000 - 14,600 = 12,400; Tax Table row 12,400-12,450:
# 1,160 + 12% x (12,425 - 11,600) = 1,259.
def test_benefits_cannot_be_entered_on_the_form() -> None:
    form = {
        "tax_year": "2024",
        "filing_status": "single",
        "p_first": "A",
        "p_last": "B",
        "p_age": "40",
        "p_w2_0_wages": "30000",
        "p_active": "1",
        "p_moving_expenses": "3000",
        "p_1099ssa_0_total_benefits": "20000",
    }
    inputs = parse_tax_input_from_form(FormData(form), YEARS)
    assert inputs.total_social_security_benefits() == 0
    got = values(inputs)
    assert got["gross_income.social_security"] == 0
    assert got["agi.total"] == 27000
    assert got["taxable_income"] == 12400
    assert got["tax.total_before_credits"] == 1259
    sources = [PAGES / "calculate.html", PAGES / "whatif.html", Path("app/static/js/forms.js")]
    for source in sources:
        names = re.findall(r'name="([^"]+)"', source.read_text())
        assert not [name for name in names if "ssa" in name or "benefit" in name]


def test_the_missing_benefits_field_is_disclosed() -> None:
    notice = (PAGES / "calculate.html").read_text().split("Not Calculated")[1].split("</ul>")[0]
    roadmap = Path("ROADMAP.md").read_text().split("### M41")[1].split("## Phase")[0]
    for text in (notice, roadmap):
        assert "benefits (SSA-1099 and RRB-1099) have no field" in text
        assert "figured without them" in text
    readme = Path("README.md").read_text()
    assert "SSA-1099 income support" not in readme
    assert "have no field for benefits" in readme


def test_the_limit_is_no_longer_listed() -> None:
    notice = (PAGES / "calculate.html").read_text().split("Not Calculated")[1].split("</ul>")[0]
    roadmap = Path("ROADMAP.md").read_text().split("### M41")[1].split("## Phase")[0]
    for text in (notice, roadmap):
        assert "military moving" not in text
        assert "reservist travel" not in text


# What went wrong: lines 12 and 14 were added to the Schedule 1 total and to
# the student loan worksheet but not to this one. Worksheet line 6 is every
# line of Schedule 1 Part II except line 21, so the rule must subtract every
# adjustment in the total except the student loan interest deduction.
@pytest.mark.parametrize("year", YEARS)
def test_line_6_has_every_modeled_adjustment_except_student_loan_interest(year: int) -> None:
    rules = PACKS[year].rules
    prefix = f"fed.{year}.adjustments."
    in_total = {item["ref"] for item in rules[prefix + "total"]["inputs"]["items"]}
    rule = rules[f"fed.{year}.gross_income.ss_provisional"]
    minus = set(re.findall(r"- (\w+)", rule["expression"]))
    subtracted = {spec["ref"] for name, spec in rule["inputs"].items() if name in minus}
    assert subtracted == in_total - {prefix + "student_loan"}
    assert prefix + "military_moving" in subtracted
    assert prefix + "reservist_travel" in subtracted


def _with_benefits(inputs: TaxReturnInput, amount: int) -> TaxReturnInput:
    # The calculate form has no SSA-1099 field, so benefits are added afterwards.
    primary, *others = inputs.taxpayers
    benefits = [Form1099SSAData(total_benefits=Decimal(amount))]
    primary = primary.model_copy(update={"form_1099_ssas": benefits})
    return inputs.model_copy(update={"taxpayers": [primary, *others]})


# The two amounts as the calculate form sends them: an active-duty member's
# move (the issue's example, 7,050) and, on a joint return, one spouse's move
# and the other's reserve travel (11,100, worked above).
@pytest.mark.parametrize("year", YEARS)
def test_calculate_form_fields_reach_the_worksheet(year: int) -> None:
    common = {"tax_year": str(year), "p_first": "A", "p_last": "B", "p_age": "40"}
    if year == 2021:
        common |= {"eip3": "0", "advance_ctc": "0"}
    single = {
        **common,
        "filing_status": "single",
        "p_w2_0_wages": "30000",
        "p_active": "1",
        "p_moving_expenses": "3000",
    }
    inputs = parse_tax_input_from_form(FormData(single), YEARS)
    assert inputs.taxpayers[0].is_active_duty_military
    assert _ss(_with_benefits(inputs, 20000)) == 7050
    joint = {
        **common,
        "filing_status": "mfj",
        "community_allocated": "1",
        "p_w2_0_wages": "40000",
        "p_moving_expenses": "3000",
        "s_age": "40",
        "s_reservist_travel": "2000",
    }
    inputs = parse_tax_input_from_form(FormData(joint), YEARS)
    assert _ss(_with_benefits(inputs, 30000)) == 11100
